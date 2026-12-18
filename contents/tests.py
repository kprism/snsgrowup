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
