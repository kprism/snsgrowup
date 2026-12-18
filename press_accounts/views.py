import logging
import uuid

from django.db import transaction, OperationalError
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render

from contents.models import ContentItem
from .models import RSSCollectionJob
from .services import inspect_feed, read_entries, collect_entries


logger = logging.getLogger(__name__)
ACTIVE_STATES = ("PENDING", "PROGRESS")
BATCH_SIZE = 3


def _press_profile_or_forbidden(request):
    if request.user.account_type != "press":
        return None, HttpResponseForbidden("신문사 사용자만 이용할 수 있습니다.")
    return getattr(request.user, "press_profile", None), None


@login_required
def rss_dashboard(request):
    profile, forbidden = _press_profile_or_forbidden(request)
    if forbidden:
        return forbidden

    article_count = ContentItem.objects.filter(
        owner=request.user,
        source_type=ContentItem.SourceType.RSS,
    ).count()
    return render(
        request,
        "press_accounts/rss_dashboard.html",
        {
            "profile": profile,
            "article_count": article_count,
            "active_task_id": str(RSSCollectionJob.objects.filter(profile=profile, state__in=ACTIVE_STATES).values_list("token", flat=True).first() or "") if profile else "",
        },
    )


@login_required
def rss_check(request):
    if request.method != "POST":
        return redirect("press_accounts:rss_dashboard")
    profile, forbidden = _press_profile_or_forbidden(request)
    if forbidden:
        return forbidden
    if profile is None:
        messages.error(request, "신문사 프로필이 없습니다.")
        return redirect("press_accounts:rss_dashboard")

    try:
        info = inspect_feed(profile)
        profile.rss_verified = True
        profile.collection_status = "verified"
        profile.save(update_fields=["rss_verified", "collection_status"])
        messages.success(
            request,
            f"RSS 연결 확인 완료: {info['title'] or profile.press_name}, 현재 {info['entry_count']}건",
        )
    except ValueError as exc:
        profile.rss_verified = False
        profile.collection_status = "failed"
        profile.save(update_fields=["rss_verified", "collection_status"])
        messages.error(request, str(exc))
    return redirect("press_accounts:rss_dashboard")


def _article_count(user):
    return ContentItem.objects.filter(owner=user, source_type=ContentItem.SourceType.RSS).count()


def _job_payload(job, user):
    percent = round(job.current * 100 / job.total) if job.total else 0
    return {
        "ok": True, "task_id": str(job.token), "state": job.state,
        "current": job.current, "total": job.total,
        "percent": 100 if job.state == "SUCCESS" else min(percent, 99),
        "message": job.message, "created": job.created, "skipped": job.skipped,
        "failed": job.failed, "image_failed": job.image_failed,
        "article_count": _article_count(user),
    }


@login_required
@require_POST
def rss_collect(request):
    profile, forbidden = _press_profile_or_forbidden(request)
    if forbidden:
        return forbidden
    if profile is None:
        return JsonResponse({"ok": False, "message": "신문사 프로필이 없습니다."}, status=400)

    with transaction.atomic():
        job, _ = RSSCollectionJob.objects.get_or_create(profile=profile)
        job = RSSCollectionJob.objects.select_for_update().get(pk=job.pk)
        if job.state not in ACTIVE_STATES:
            job.token = uuid.uuid4()
            job.state = "PENDING"
            job.entries = []
            job.current = job.total = job.created = job.skipped = job.failed = job.image_failed = 0
        if job.state == "PENDING":
            job.message = "RSS 기사 목록을 불러오고 있습니다."
        job.save()
    return JsonResponse(_job_payload(job, request.user))


@login_required
def rss_collect_status(request, task_id):
    profile, forbidden = _press_profile_or_forbidden(request)
    if forbidden:
        return forbidden
    try:
        token = uuid.UUID(task_id)
    except ValueError:
        return JsonResponse({"ok": False, "message": "조회할 수 없는 작업입니다."}, status=404)
    query = RSSCollectionJob.objects.filter(profile=profile, token=token)
    if request.method == "GET":
        job = query.first()
        if not job:
            return JsonResponse({"ok": False, "message": "조회할 수 없는 작업입니다."}, status=404)
        return JsonResponse(_job_payload(job, request.user))
    if request.method != "POST":
        return JsonResponse({"ok": False, "message": "사용할 수 없는 요청입니다."}, status=405)
    try:
        with transaction.atomic():
            job = query.select_for_update(nowait=True).first()
            if not job:
                return JsonResponse({"ok": False, "message": "조회할 수 없는 작업입니다."}, status=404)
            if job.state in ACTIVE_STATES:
                try:
                    if job.state == "PENDING":
                        job.entries, _ = read_entries(profile)
                        job.total = len(job.entries)
                        job.state = "PROGRESS"
                    else:
                        batch = collect_entries(profile, job.entries[job.current:job.current + BATCH_SIZE])
                        job.current = min(job.current + BATCH_SIZE, job.total)
                        for field in ("created", "skipped", "failed", "image_failed"):
                            setattr(job, field, getattr(job, field) + getattr(batch, field))
                    if job.current >= job.total:
                        job.state = "SUCCESS"
                        job.message = "RSS 수집이 완료되었습니다."
                        job.entries = []
                        profile.rss_verified = True
                        profile.collection_status = "success"
                        profile.last_collected_at = timezone.now()
                        profile.save(update_fields=["rss_verified", "collection_status", "last_collected_at"])
                    else:
                        job.message = f"기사와 이미지를 수집하고 있습니다. {job.current}/{job.total}"
                except ValueError as exc:
                    logger.warning("RSS feed unavailable for profile %s", profile.pk)
                    job.state = "FAILURE"
                    job.message = str(exc)[:255]
                    job.entries = []
                    profile.collection_status = "failed"
                    profile.save(update_fields=["collection_status"])
                job.save()
            return JsonResponse(_job_payload(job, request.user))
    except OperationalError as exc:
        # Concurrent tabs may request the next batch together. Let the winning
        # request finish and return its last committed progress without replay.
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        job = query.first()
        if not job:
            return JsonResponse({"ok": False, "message": "조회할 수 없는 작업입니다."}, status=404)
        return JsonResponse(_job_payload(job, request.user))
