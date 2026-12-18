"""Shared account connection helpers. New connections are saved only after consent."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect

from .models import SocialAccount, SocialPlatform


def connection_account(request, platform_code, pk):
    if pk == 0:
        platform = get_object_or_404(SocialPlatform, code=platform_code, is_active=True)
        return SocialAccount(pk=0, user=request.user, platform=platform, profile_name=platform.name)
    return get_object_or_404(SocialAccount.objects.select_related("platform"),
                             pk=pk, user=request.user, platform__code=platform_code)


def connection_failed(request, account, detail, message):
    if account.pk and not account.is_connected:
        account.connection_status = SocialAccount.ConnectionStatus.ERROR
        account.last_connection_error = detail
        account.save(update_fields=["connection_status", "last_connection_error", "updated_at"])
    messages.error(request, message)
    return redirect("social_channels:account_list")


def save_connection(request, account, external_id, profile_url, **fields):
    """Never attach another channel's credentials to existing publishing records."""
    if account.pk and account.external_account_id and account.external_account_id != external_id:
        messages.error(request, "기존 계정과 다른 계정입니다. SNS 계정 추가에서 연결해 주세요.")
        return None
    try:
        with transaction.atomic():
            # Serialize concurrent connections for the same member.
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            matches = SocialAccount.objects.filter(user=request.user, platform=account.platform).filter(
                Q(external_account_id=external_id) | Q(profile_url=profile_url)
            )
            if account.pk:
                if matches.exclude(pk=account.pk).exists():
                    messages.error(request, "이미 등록된 계정입니다. 목록에서 해당 계정을 연결해 주세요.")
                    return None
            else:
                existing = matches.order_by("pk").first()
                account = existing or SocialAccount(user=request.user, platform=account.platform)
                if account.external_account_id and account.external_account_id != external_id:
                    messages.error(request, "이미 등록된 다른 계정과 주소가 겹칩니다.")
                    return None
            account.external_account_id = external_id
            account.profile_url = profile_url
            for name, value in fields.items():
                if name == "refresh_token" and not value:
                    continue
                setattr(account, name, value)
            account.save()
            return account
    except IntegrityError:
        messages.error(request, "이미 등록된 계정입니다. 목록을 확인해 주세요.")
        return None
