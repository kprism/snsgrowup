from io import BytesIO
from unittest.mock import patch, Mock
from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from contents.models import ContentItem
from social_channels.models import SocialAccount, SocialPlatform
from .models import PublishingBatch, PublishingTask, PublishQueue
from .services import create_publishing_batch, enqueue_batch_tasks


@override_settings(WEB_FACEBOOK_PUBLISH=True)
class WebFacebookPublishTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="publisher", email="pub@example.com", password="pass", display_name="Publisher", account_type="general")
        platform, _ = SocialPlatform.objects.get_or_create(code="facebook", defaults={"name":"Facebook"})
        self.channel = SocialAccount.objects.create(user=self.user, platform=platform, profile_name="Page", profile_url="https://facebook.com/page", connection_status="connected", access_token="test-token", external_account_id="123")
        self.item = ContentItem.objects.create(owner=self.user, title="Article", source_type="direct", body="body")
        raw = BytesIO()
        Image.new("RGB", (50, 50), "red").save(raw, format="PNG")
        self.item.representative_image.save("image.png", ContentFile(raw.getvalue()))
        self.batch = create_publishing_batch(owner=self.user, contents=[self.item], channels=[self.channel], action="upload", task_payloads={(self.item.pk,self.channel.pk):{"message":"body","include_image":True,"include_link":True,"link":"https://example.com/article"}})
        enqueue_batch_tasks(batch=self.batch)
        self.step = reverse("publishing:publish_step", args=[self.batch.pk])
        self.status = reverse("publishing:publish_status", args=[self.batch.pk])
        self.client.force_login(self.user)

    @patch("publishing.tasks.requests.post")
    def test_immediate_publish_jpeg_and_no_duplicate(self, post):
        def respond(url, **kwargs):
            self.assertTrue(url.endswith("/photos"))
            self.assertIn("https://example.com/article", kwargs["data"]["caption"])
            self.assertEqual(kwargs["files"]["source"][2], "image/jpeg")
            self.assertEqual(Image.open(kwargs["files"]["source"][1]).format, "JPEG")
            return Mock(ok=True, json=lambda: {"post_id":"123_456"})
        post.side_effect = respond
        status = self.client.get(self.status).json()
        self.assertTrue(status["can_advance"])
        self.assertEqual(status["percent"], 0)
        self.assertTrue(self.client.post(self.step).json()["executed"])
        status = self.client.get(self.status).json()
        self.assertEqual((status["success"], status["percent"], status["done"]), (1,100,True))
        self.assertFalse(self.client.post(self.step).json()["executed"])
        self.assertEqual(post.call_count, 1)

    @patch("publishing.tasks.requests.post")
    def test_api_error_is_terminal(self, post):
        post.return_value = Mock(ok=False, json=lambda: {"error":{"message":"Permission denied"}})
        self.client.post(self.step)
        status = self.client.get(self.status).json()
        self.assertEqual((status["failed"], status["percent"], status["done"]), (1,100,True))
        self.assertEqual(PublishQueue.objects.get(task__batch=self.batch).status, "failed")
        self.assertFalse(self.client.post(self.step).json()["executed"])

    def test_other_member_cannot_publish(self):
        other = get_user_model().objects.create_user(username="other", email="other@example.com", password="pass", display_name="Other", account_type="general")
        self.client.force_login(other)
        self.assertEqual(self.client.post(self.step).status_code, 404)
