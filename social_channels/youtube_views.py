import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from publishing.models import PublishingTask

from . import youtube_oauth
from .models import SocialAccount
from .connection_helpers import connection_account, connection_failed, save_connection


def _youtube_callback_uri(request):
    configured = getattr(settings, "YOUTUBE_REDIRECT_URI", "").strip()
    if configured:
        return configured
    return request.build_absolute_uri(reverse("social_channels:youtube_callback"))


@login_required
def youtube_connect(request, pk):
    account = connection_account(request, "youtube", pk)
    redirect_uri = _youtube_callback_uri(request)
    if not youtube_oauth.is_configured():
        return render(request, "social_channels/connection_unavailable.html", {
            "brand": "YouTube", "redirect_uri": redirect_uri,
            "configuration_names": "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET",
        })

    state = secrets.token_urlsafe(32)
    request.session["youtube_oauth_state"] = state
    request.session["youtube_oauth_account_id"] = account.pk
    request.session.modified = True

    # Keep a working connection intact until authorization succeeds.
    if account.pk and not account.is_connected:
        account.connection_status = SocialAccount.ConnectionStatus.PENDING
        account.last_connection_error = ""
        account.save(update_fields=["connection_status", "last_connection_error", "updated_at"])

    return redirect(youtube_oauth.authorization_url(redirect_uri=redirect_uri, state=state))


@login_required
def youtube_callback(request):
    account_id = request.session.pop("youtube_oauth_account_id", None)
    expected_state = request.session.pop("youtube_oauth_state", None)
    request.session.modified = True

    if account_id is None:
        messages.error(request, "YouTube 연결 세션이 만료되었습니다. 채널 화면에서 다시 시작해 주세요.")
        return redirect("social_channels:account_list")

    account = connection_account(request, "youtube", account_id)
    if not expected_state or request.GET.get("state") != expected_state:
        return connection_failed(request, account, "Invalid OAuth state", "연결 시간이 만료되었습니다. 다시 연결해 주세요.")
    if request.GET.get("error"):
        return connection_failed(request, account, "Authorization declined", "연결이 취소되었습니다. 다시 연결해 주세요.")

    code = request.GET.get("code")
    if not code:
        return connection_failed(request, account, "Missing authorization code", "연결이 완료되지 않았습니다. 다시 시도해 주세요.")

    redirect_uri = _youtube_callback_uri(request)
    try:
        token_data = youtube_oauth.exchange_code(code=code, redirect_uri=redirect_uri)
        channel = youtube_oauth.fetch_my_channel(access_token=token_data["access_token"])
    except (youtube_oauth.YouTubeOAuthError, KeyError) as exc:
        return connection_failed(request, account, type(exc).__name__, "YouTube 연결에 실패했습니다. 다시 시도해 주세요.")

    snippet = channel.get("snippet") or {}
    channel_id = str(channel.get("id") or "")
    if not channel_id:
        return connection_failed(request, account, "Missing channel ID", "YouTube 채널을 찾을 수 없습니다.")

    account = save_connection(request, account, channel_id, f"https://www.youtube.com/channel/{channel_id}",
        profile_name=snippet.get("title") or account.profile_name,
        access_token=token_data["access_token"], refresh_token=token_data.get("refresh_token"),
        token_expires_at=youtube_oauth.expiry_datetime(token_data), connected_at=timezone.now(),
        connection_status=SocialAccount.ConnectionStatus.CONNECTED, last_connection_error="",
        granted_scopes=youtube_oauth.granted_scopes(token_data))
    if account is None:
        return redirect("social_channels:account_list")

    PublishingTask.objects.filter(
        channel=account,
        status=PublishingTask.Status.CONNECTION_REQUIRED,
    ).update(status=PublishingTask.Status.PENDING, error_message="")

    messages.success(request, f"YouTube 채널 ‘{account.profile_name}’ 연결이 완료되었습니다.")
    return redirect("social_channels:account_list")


@login_required
@require_POST
def youtube_disconnect(request, pk):
    account = get_object_or_404(
        SocialAccount.objects.select_related("platform"),
        pk=pk,
        user=request.user,
    )
    if account.platform.code != "youtube":
        return HttpResponseBadRequest("YouTube 계정만 연결 해제할 수 있습니다.")

    account.external_account_id = ""
    account.access_token = ""
    account.refresh_token = ""
    account.token_expires_at = None
    account.connected_at = None
    account.connection_status = SocialAccount.ConnectionStatus.URL_ONLY
    account.last_connection_error = ""
    account.granted_scopes = []
    account.save()

    PublishingTask.objects.filter(
        channel=account,
        status=PublishingTask.Status.PENDING,
    ).update(
        status=PublishingTask.Status.CONNECTION_REQUIRED,
        error_message="공식 API 연결이 필요합니다.",
    )
    messages.success(request, "YouTube 연결을 해제했습니다.")
    return redirect("social_channels:account_list")
