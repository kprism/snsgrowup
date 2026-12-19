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


@override_settings(WEB_SNS_PUBLISH=True, PUBLIC_BASE_URL="https://sns.example.com")
class WebSocialQueueTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="social", email="social@example.com", password="pass", display_name="Social", account_type="general")
        self.platform, _ = SocialPlatform.objects.get_or_create(code="instagram", defaults={"name":"Instagram"})
        self.channel = SocialAccount.objects.create(user=self.user, platform=self.platform, profile_name="weeklycg", profile_url="https://instagram.com/weeklycg", connection_status="connected", access_token="test-token", external_account_id="123", granted_scopes=["instagram_content_publish"])
        self.item = ContentItem.objects.create(owner=self.user, title="Article", source_type="direct", body="body")
        raw = BytesIO()
        Image.new("RGB", (100, 100), "red").save(raw, format="PNG")
        self.item.representative_image.save("social.png", ContentFile(raw.getvalue()))
        self.client.force_login(self.user)

    def make_batch(self, items=None):
        items = items or [self.item]
        batch = create_publishing_batch(owner=self.user, contents=items, channels=[self.channel], action="upload", task_payloads={(item.pk,self.channel.pk):{"message":"body","image":"https://expired.example.com/old.jpg"} for item in items})
        enqueue_batch_tasks(batch=batch)
        return batch, reverse("publishing:publish_step", args=[batch.pk]), reverse("publishing:publish_status", args=[batch.pk])

    @patch("publishing.tasks.requests.get")
    @patch("publishing.tasks.requests.post")
    @patch("publishing.tasks._instagram_image_preflight", return_value=(True, ""))
    def test_instagram_immediate_fresh_image_and_no_duplicate(self, preflight, post, get):
        import requests
        from django.core import signing
        from urllib.parse import urlparse
        batch, step, status = self.make_batch()
        self.assertTrue(self.client.get(status).json()["can_advance"])
        post.side_effect = [Mock(ok=True, json=lambda: {"id":"container"}), Mock(ok=True, json=lambda: {"id":"posted"})]
        get.side_effect = [Mock(ok=True, json=lambda: {"status_code":"FINISHED"}), requests.Timeout()]
        self.assertTrue(self.client.post(step).json()["executed"])
        payload = post.call_args_list[0].kwargs["data"]
        self.assertTrue(payload["image_url"].startswith("https://sns.example.com/"))
        self.assertNotIn("expired.example.com", payload["image_url"])
        self.assertEqual(preflight.call_args.args[0], payload["image_url"])
        token = urlparse(payload["image_url"]).path.rsplit("/",1)[-1].removesuffix(".jpg")
        self.assertEqual(signing.TimestampSigner(salt="instagram-media").unsign(token, max_age=3600), str(self.item.pk))
        self.assertTrue(self.client.get(status).json()["done"])
        self.assertEqual(batch.tasks.get().external_post_id, "posted")
        self.assertFalse(self.client.post(step).json()["executed"])
        self.assertEqual(post.call_count, 2)

    @patch("publishing.tasks.publish_instagram_task.run")
    def test_overdue_queue_preserves_spacing_and_claims_once(self, run):
        from datetime import timedelta
        from django.utils import timezone
        from publishing.tasks import _finish_task
        other = ContentItem.objects.create(owner=self.user, title="Second", source_type="direct", body="body")
        batch, step, status = self.make_batch([self.item, other])
        queues = PublishQueue.objects.filter(task__batch=batch).order_by("scheduled_at","pk")
        first, second = list(queues)
        queues.update(scheduled_at=timezone.now()-timedelta(minutes=5))
        def complete(task_id, queue_id, **kwargs):
            self.assertEqual(PublishQueue.objects.get(pk=queue_id).status, "processing")
            self.assertFalse(self.client.post(step).json()["executed"])
            return _finish_task(PublishingTask.objects.get(pk=task_id), queue_id, "posted")
        run.side_effect = complete
        self.assertContains(self.client.get(reverse("publishing:batch_detail", args=[batch.pk])), "게시 계속하기")
        self.assertTrue(self.client.post(step).json()["executed"])
        second.refresh_from_db()
        self.assertGreater(second.scheduled_at, timezone.now())
        self.assertFalse(self.client.post(step).json()["executed"])
        self.assertEqual(run.call_count, 1)

    @patch("publishing.tasks.requests.post")
    @patch("publishing.tasks._instagram_image_preflight", return_value=(True, ""))
    def test_instagram_denied_is_terminal(self, preflight, post):
        batch, step, status = self.make_batch()
        post.return_value = Mock(ok=False, status_code=400, json=lambda: {"error":{"message":"Denied"}})
        self.client.post(step)
        self.assertTrue(self.client.get(status).json()["done"])
        self.assertEqual(batch.tasks.get().publish_queue.status,"failed")
        self.assertFalse(self.client.post(step).json()["executed"])

    @patch("publishing.tasks.publish_youtube_short_task.run")
    def test_youtube_uses_web_without_broker(self, run):
        from publishing.tasks import _finish_task
        platform, _ = SocialPlatform.objects.get_or_create(code="youtube", defaults={"name":"YouTube"})
        self.channel.platform = platform
        self.channel.save(update_fields=["platform"])
        batch, step, status = self.make_batch()
        run.side_effect = lambda task_id, queue_id: _finish_task(PublishingTask.objects.get(pk=task_id), queue_id, "video")
        self.assertTrue(self.client.post(step).json()["executed"])
        self.assertTrue(self.client.get(status).json()["done"])
        run.assert_called_once()

    def test_other_member_cannot_run_overdue_job(self):
        batch, step, status = self.make_batch()
        other = get_user_model().objects.create_user(username="social-other", email="social-other@example.com", password="pass", display_name="Other", account_type="general")
        self.client.force_login(other)
        self.assertEqual(self.client.post(step).status_code, 404)
        self.assertEqual(batch.tasks.get().publish_queue.status, "scheduled")

    @patch("publishing.tasks._youtube_upload")
    @patch("publishing.tasks._youtube_access_token", return_value="token")
    @patch("publishing.tasks.generate_news_short")
    def test_youtube_reports_real_steps_and_completes(self, generate, access, upload):
        from pathlib import Path
        from django.conf import settings
        platform, _ = SocialPlatform.objects.get_or_create(code="youtube", defaults={"name":"YouTube"})
        self.channel.platform = platform
        self.channel.granted_scopes = ["https://www.googleapis.com/auth/youtube.upload"]
        self.channel.save(update_fields=["platform", "granted_scopes"])
        batch, step, status = self.make_batch()

        def check_stage(expected, percent):
            state = self.client.get(status).json()
            self.assertFalse(state["done"])
            self.assertEqual(state["percent"], 0)
            self.assertEqual(state["tasks"][0]["stage_percent"], percent)
            self.assertEqual(batch.tasks.get().payload["youtube_stage"], expected)

        def video(**kwargs):
            for name, percent in [("prepare",5), ("script",15), ("speech",30), ("anchor",45), ("render",65)]:
                kwargs["progress"](name)
                check_stage(name, percent)
            return Path(settings.MEDIA_ROOT) / "shorts" / "test.mp4", "News briefing"

        def send(**kwargs):
            check_stage("upload", 85)
            return {"id":"video123", "status":{"privacyStatus":"public"}}

        generate.side_effect = video
        upload.side_effect = send
        self.assertTrue(self.client.post(step).json()["executed"])
        state = self.client.get(status).json()
        self.assertEqual((state["success"], state["percent"], state["done"]), (1,100,True))
        self.assertEqual(batch.tasks.get().external_post_id, "video123")
        self.assertFalse(self.client.post(step).json()["executed"])
        upload.assert_called_once()
