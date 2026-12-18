from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from contents.models import ContentItem
from .models import PressProfile, RSSCollectionJob


class RSSCollectionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="press", email="press@example.com", password="test-pass",
            account_type="press", display_name="Press",
        )
        self.profile = PressProfile.objects.create(
            user=self.user, press_name="Press", homepage_url="https://example.com",
            rss_url="https://example.com/rss.xml",
        )
        self.client.force_login(self.user)
        self.start = reverse("press_accounts:rss_collect")
        self.entries = [
            {"title": f"Article {i}", "source_url": f"https://example.com/{i}",
             "guid": str(i), "body": "body", "published_at": None, "image_url": ""}
            for i in range(7)
        ]

    def begin(self):
        data = self.client.post(self.start).json()
        return reverse("press_accounts:rss_collect_status", args=[data["task_id"]])

    @patch("press_accounts.views.read_entries")
    def test_progress_resume_and_duplicate_prevention(self, read):
        read.return_value = (self.entries, "Press")
        url = self.begin()
        self.assertEqual(self.client.get(url).json()["state"], "PENDING")
        read.assert_not_called()
        self.assertEqual(self.client.post(url).json()["total"], 7)
        first = self.client.post(url).json()
        self.assertEqual(first["current"], 3)
        self.assertEqual(first["percent"], 43)
        self.assertEqual(first["article_count"], 3)
        self.assertEqual(self.begin(), url)
        self.assertEqual(self.client.get(reverse("press_accounts:rss_dashboard")).context["active_task_id"], first["task_id"])
        self.assertEqual(self.client.post(url).json()["current"], 6)
        done = self.client.post(url).json()
        self.assertEqual((done["state"], done["created"], done["percent"]), ("SUCCESS", 7, 100))
        self.assertEqual(self.client.post(url).json()["created"], 7)
        self.assertEqual(ContentItem.objects.filter(owner=self.user).count(), 7)
        new_url = self.begin()
        self.assertNotEqual(new_url, url)
        for _ in range(4):
            done = self.client.post(new_url).json()
        self.assertEqual((done["created"], done["skipped"]), (0, 7))

    @patch("press_accounts.views.read_entries", side_effect=ValueError("연결 실패"))
    def test_feed_failure_and_retry(self, read):
        url = self.begin()
        response = self.client.post(url).json()
        self.assertEqual(response["state"], "FAILURE")
        self.assertEqual(response["message"], "연결 실패")
        self.assertNotEqual(self.begin(), url)

    @patch("press_accounts.views.read_entries", return_value=([], "Empty"))
    def test_empty_feed(self, read):
        result = self.client.post(self.begin()).json()
        self.assertEqual((result["state"], result["percent"]), ("SUCCESS", 100))

    def test_other_member_cannot_read_or_advance(self):
        url = self.begin()
        other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="test-pass",
            account_type="press", display_name="Other",
        )
        PressProfile.objects.create(user=other, press_name="Other",
            homepage_url="https://example.org", rss_url="https://example.org/rss")
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(RSSCollectionJob.objects.get(profile=self.profile).state, "PENDING")

    @patch("press_accounts.services._download_webp", return_value=None)
    @patch("press_accounts.views.read_entries")
    def test_image_failure_does_not_lose_article(self, read, download):
        read.return_value = ([dict(self.entries[0], image_url="https://example.com/image.jpg")], "Press")
        url = self.begin()
        self.client.post(url)
        done = self.client.post(url).json()
        self.assertEqual((done["created"], done["image_failed"], done["state"]), (1, 1, "SUCCESS"))
