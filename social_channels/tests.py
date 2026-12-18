from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import SocialAccount, SocialPlatform


class MemberConnectionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="member", email="member@example.com", password="test-password",
            display_name="Member", account_type="general")
        self.client.force_login(self.user)
        self.platform, _ = SocialPlatform.objects.get_or_create(code="facebook", defaults={"name": "Facebook"})

    def url(self, name, *args):
        return reverse("social_channels:" + name, args=args)

    def test_add_screen_requires_no_manual_profile(self):
        response = self.client.get(self.url("account_create"))
        self.assertContains(response, self.url("facebook_connect", 0))
        self.assertNotContains(response, 'name="profile_url"')
        self.assertFalse(SocialAccount.objects.filter(user=self.user).exists())

    @override_settings(FACEBOOK_APP_ID="", FACEBOOK_APP_SECRET="", FACEBOOK_LOGIN_CONFIG_ID="")
    def test_member_does_not_see_admin_configuration(self):
        response = self.client.get(self.url("facebook_connect", 0))
        self.assertContains(response, "지금은 연결할 수 없습니다")
        self.assertNotContains(response, "META_APP_SECRET")
        self.assertFalse(SocialAccount.objects.filter(user=self.user).exists())

    @override_settings(FACEBOOK_APP_ID="test-app", FACEBOOK_APP_SECRET="fake", FACEBOOK_LOGIN_CONFIG_ID="test-config")
    def test_cancel_leaves_no_account(self):
        response = self.client.get(self.url("facebook_connect", 0))
        self.assertEqual(response.status_code, 302)
        state = self.client.session["facebook_oauth_state"]
        self.client.get(self.url("facebook_callback"), {"state": state, "error": "access_denied"})
        self.assertFalse(SocialAccount.objects.filter(user=self.user).exists())

    @override_settings(FACEBOOK_APP_ID="test-app", FACEBOOK_APP_SECRET="fake", FACEBOOK_LOGIN_CONFIG_ID="test-config")
    def test_page_selected_after_login_and_duplicate_reuses_account(self):
        for _ in range(2):
            self.client.get(self.url("facebook_connect", 0))
            state = self.client.session["facebook_oauth_state"]
            with patch("social_channels.facebook_oauth.exchange_code", return_value={"access_token": "user-token"}), \
                 patch("social_channels.facebook_oauth.fetch_profile", return_value={"id": "user1", "name": "Member"}), \
                 patch("social_channels.facebook_oauth.fetch_permissions", return_value=["pages_show_list"]), \
                 patch("social_channels.facebook_oauth.fetch_managed_pages", return_value=[
                     {"id": "123", "name": "My Page", "link": "https://www.facebook.com/123", "access_token": "page-token"}]):
                response = self.client.get(self.url("facebook_callback"), {"state": state, "code": "test"})
            self.assertRedirects(response, self.url("facebook_page_select", 0), fetch_redirect_response=False)
            response = self.client.post(self.url("facebook_page_select", 0), {"page_id": "123"})
            self.assertRedirects(response, self.url("account_list"), fetch_redirect_response=False)
        account = SocialAccount.objects.get(user=self.user)
        self.assertTrue(account.is_connected)
        self.assertEqual(account.profile_name, "My Page")
        self.assertEqual(account.access_token, "page-token")
        self.assertNotIn("facebook_pages_0", self.client.session)

    def test_member_cannot_connect_other_members_account(self):
        other = get_user_model().objects.create_user(username="other", email="other@example.com",
            display_name="Other", account_type="general")
        account = SocialAccount.objects.create(user=other, platform=self.platform,
            profile_name="Other Page", profile_url="https://www.facebook.com/other")
        self.assertEqual(self.client.get(self.url("facebook_connect", account.pk)).status_code, 404)

    def test_account_list_hides_raw_errors(self):
        SocialAccount.objects.create(user=self.user, platform=self.platform,
            profile_name="My Page", profile_url="https://www.facebook.com/123",
            last_connection_error="technical-marker", connection_status=SocialAccount.ConnectionStatus.ERROR)
        response = self.client.get(self.url("account_list"))
        self.assertContains(response, "연결 필요")
        self.assertNotContains(response, "technical-marker")
