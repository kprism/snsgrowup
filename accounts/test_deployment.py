from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class DeploymentSmokeTests(TestCase):
    def test_home(self):
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

    def test_critical_routes(self):
        for name in ("growth:action_center", "growth:generate_actions",
                     "publishing:batch_list", "publishing:automation_settings",
                     "contents:content_list"):
            with self.subTest(name=name):
                self.assertTrue(reverse(name).startswith("/"))

    def test_user_database(self):
        user = get_user_model().objects.create_user(
            username="smoke", email="smoke@example.com",
            password="test-only-password", display_name="Smoke",
            account_type="general")
        self.assertTrue(user.check_password("test-only-password"))
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())
