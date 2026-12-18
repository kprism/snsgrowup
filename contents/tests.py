from io import BytesIO
from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import reverse
from django.core import signing
from .models import ContentItem, ArticleImageBlob


class DurableArticleImageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="media", email="media@example.com", password="pass", display_name="Media", account_type="general")
        self.item = ContentItem.objects.create(owner=self.user, title="Article", source_type="direct")
        raw = BytesIO()
        Image.new("RGB", (1400, 600), "blue").save(raw, format="PNG")
        self.item.representative_image.save("photo.png", ContentFile(raw.getvalue()))

    def test_webp_storage_and_member_image(self):
        self.item.refresh_from_db()
        name = self.item.representative_image.name
        self.assertTrue(name.endswith(".webp"))
        self.assertTrue(ArticleImageBlob.objects.filter(name=name).exists())
        url = self.item.representative_image.url
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        with Image.open(BytesIO(response.content)) as photo:
            self.assertEqual(photo.format, "WEBP")
            self.assertLessEqual(max(photo.size), 1280)
        other = get_user_model().objects.create_user(username="other", email="other@example.com", password="pass", display_name="Other", account_type="general")
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_signed_instagram_jpeg(self):
        token = signing.TimestampSigner(salt="instagram-media").sign(str(self.item.pk))
        url = reverse("contents:instagram_media", kwargs={"pk": self.item.pk, "token": token})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(Image.open(BytesIO(response.content)).format, "JPEG")
        self.assertEqual(self.client.get(reverse("contents:instagram_media", kwargs={"pk": self.item.pk, "token": "invalid"})).status_code, 404)


from unittest.mock import Mock, patch
import httpx
from django.test import override_settings
from openai import APIStatusError
from .ai_service import AIGenerationError, AIPostDraft, generate_facebook_post
from publishing.models import AutomationSetting, PublishingBatch, PublishingTask
from social_channels.models import SocialPlatform, SocialAccount


@override_settings(OPENAI_API_KEY="test-key", OPENAI_POST_MODEL="gpt-6-luna")
class AIArticleTests(TestCase):
    @patch("contents.ai_service.OpenAI")
    def test_supported_model_json_and_tags(self, client):
        create = client.return_value.responses.create
        create.return_value = Mock(status="completed", output_text='{"message":"기사 요약입니다.","tags":["경남", "창원"]}')
        draft = generate_facebook_post(title="제목", body="내용")
        self.assertEqual(draft.hashtag_text, "#경남 #창원")
        self.assertEqual(create.call_args.kwargs["model"], "gpt-6-luna")
        self.assertEqual(create.call_args.kwargs["reasoning"]["effort"], "none")
        self.assertTrue(create.call_args.kwargs["text"]["format"]["strict"])

    @patch("contents.ai_service.OpenAI")
    def test_quota_error_does_not_leak_provider_message(self, client):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
        client.return_value.responses.create.side_effect = APIStatusError(
            "sensitive-error-string", response=response, body={"code": "insufficient_quota"})
        with self.assertRaises(AIGenerationError) as caught:
            generate_facebook_post(title="제목", body="내용")
        self.assertEqual(caught.exception.code, "quota")
        self.assertNotIn("sensitive-error-string", str(caught.exception))

    @patch("contents.ai_service.OpenAI")
    def test_invalid_output_does_not_return_original(self, client):
        client.return_value.responses.create.return_value = Mock(status="completed", output_text='{"message":"","tags":[]}')
        with self.assertRaises(AIGenerationError):
            generate_facebook_post(title="제목", body="내용")


class AIQuickPublishTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="aiuser", email="aiuser@example.com", password="pass", display_name="AI", account_type="general")
        platform, _ = SocialPlatform.objects.get_or_create(code="facebook", defaults={"name":"Facebook"})
        self.channel = SocialAccount.objects.create(user=self.user, platform=platform, profile_name="Page", profile_url="https://facebook.com/ai", connection_status="connected")
        self.item = ContentItem.objects.create(owner=self.user, title="기사 제목", source_type="direct", body="원문")
        self.client.force_login(self.user)
        self.data = {"command": "quick_publish", "content_ids":[self.item.pk], "channel_ids":[self.channel.pk]}

    @patch("contents.views.generate_facebook_post", side_effect=AIGenerationError("quota", "AI API 이용 한도 확인"))
    def test_failed_ai_does_not_enqueue(self, generate):
        response = self.client.post(reverse("contents:content_list"), self.data, follow=True)
        self.assertContains(response, "원문은 게시하지 않았습니다")
        self.assertFalse(PublishingBatch.objects.filter(owner=self.user).exists())

    @patch("contents.views.generate_facebook_post", return_value=AIPostDraft("AI로 작성한 기사", ["창원", "경남"]))
    def test_explicit_ai_button_applies_ai_even_if_automation_off(self, generate):
        AutomationSetting.objects.create(owner=self.user, use_ai=False, auto_tags=True)
        response = self.client.post(reverse("contents:content_list"), self.data)
        self.assertEqual(response.status_code, 302)
        task = PublishingTask.objects.get(batch__owner=self.user)
        self.assertEqual(task.payload["message"], "AI로 작성한 기사")
        self.assertEqual(task.payload["hashtags"], "#창원 #경남")
