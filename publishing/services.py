import random
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import AutomationSetting, PublishQueue, PublishingBatch, PublishingTask


def _task_defaults(channel):
    if channel.connection_status == "connected":
        return PublishingTask.Status.PENDING, ""
    return (
        PublishingTask.Status.CONNECTION_REQUIRED,
        "공식 API 연결이 필요합니다. 채널 연결을 완료한 뒤 재시도해 주세요.",
    )


@transaction.atomic
def ensure_batch_tasks(*, batch: PublishingBatch, task_payloads=None):
    """기존 배치에도 콘텐츠×채널 조합의 개별 작업이 빠짐없이 존재하도록 보정한다."""
    contents = list(batch.contents.all())
    channels = list(batch.channels.select_related("platform").all())
    existing = set(batch.tasks.values_list("content_id", "channel_id"))
    task_payloads = task_payloads or {}

    tasks = []
    for content in contents:
        for channel in channels:
            key = (content.pk, channel.pk)
            if key in existing:
                continue
            status, error_message = _task_defaults(channel)
            tasks.append(
                PublishingTask(
                    batch=batch,
                    content=content,
                    channel=channel,
                    status=status,
                    error_message=error_message,
                    payload=task_payloads.get(key, {}),
                )
            )

    if tasks:
        PublishingTask.objects.bulk_create(tasks, ignore_conflicts=True)
    batch.refresh_status()
    return len(tasks)


@transaction.atomic
def create_publishing_batch(*, owner, contents, channels, action, task_payloads=None):
    selected_contents = list(contents)
    selected_channels = list(channels)

    batch = PublishingBatch.objects.create(owner=owner, action=action)
    batch.contents.set(selected_contents)
    batch.channels.set(selected_channels)
    ensure_batch_tasks(batch=batch, task_payloads=task_payloads)
    return batch


@transaction.atomic
def enqueue_batch_tasks(*, batch: PublishingBatch):
    """게시 가능한 작업을 사용자 간격 설정에 맞춰 순차 Queue로 등록한다."""
    setting, _ = AutomationSetting.objects.get_or_create(owner=batch.owner)
    minimum = max(1, setting.min_interval_seconds)
    maximum = max(minimum, setting.max_interval_seconds)
    cursor = timezone.now()
    created = 0

    tasks = batch.tasks.select_related("channel__platform").filter(status=PublishingTask.Status.PENDING)
    for task in tasks:
        if task.channel.platform.code not in {"facebook", "instagram", "youtube"}:
            continue
        immediate = (created == 0 and batch.action == PublishingBatch.Action.UPLOAD and
                     channel_is_web_publish(task))
        delay = 0 if immediate else (random.randint(minimum, maximum) if setting.use_random_delay else minimum)
        cursor += timedelta(seconds=delay)
        _, was_created = PublishQueue.objects.get_or_create(
            task=task,
            defaults={
                "scheduled_at": cursor,
                "random_delay": delay,
                "status": PublishQueue.Status.SCHEDULED,
            },
        )
        created += int(was_created)

    if created and not batch.scheduled_at:
        first_queue = PublishQueue.objects.filter(task__batch=batch).order_by("scheduled_at").first()
        if first_queue:
            batch.scheduled_at = first_queue.scheduled_at
            batch.save(update_fields=["scheduled_at", "updated_at"])
    return created


@transaction.atomic
def retry_task(*, task: PublishingTask):
    task = PublishingTask.objects.select_for_update().get(pk=task.pk)
    if task.status in (PublishingTask.Status.SUCCESS, PublishingTask.Status.PROCESSING):
        return task
    status, error_message = _task_defaults(task.channel)
    task.status = status
    task.error_message = error_message
    task.save(update_fields=["status", "error_message", "updated_at"])
    queue = PublishQueue.objects.filter(task=task).first()
    if queue:
        queue.status = PublishQueue.Status.SCHEDULED
        queue.scheduled_at = timezone.now()
        queue.next_retry_at = None
        queue.last_error = ""
        queue.save(update_fields=["status", "scheduled_at", "next_retry_at", "last_error", "updated_at"])
    task.batch.refresh_status()
    return task


WEB_PLATFORMS = ("facebook", "instagram", "youtube")


def channel_is_web_publish(task):
    return (
        task.batch.action == PublishingBatch.Action.UPLOAD
        and (
            (getattr(settings, "WEB_SNS_PUBLISH", False) and task.channel.platform.code in WEB_PLATFORMS)
            or (getattr(settings, "WEB_FACEBOOK_PUBLISH", False) and task.channel.platform.code == "facebook")
        )
    )


def execute_web_publish(batch, *, public_base_url=""):
    """Claim one due manual upload per batch; never execute completed/claimed tasks."""
    from .tasks import publish_facebook_task, publish_instagram_task, publish_youtube_short_task

    if batch.action != PublishingBatch.Action.UPLOAD:
        return False
    platforms = WEB_PLATFORMS if getattr(settings, "WEB_SNS_PUBLISH", False) else (
        ("facebook",) if getattr(settings, "WEB_FACEBOOK_PUBLISH", False) else ()
    )
    if not platforms:
        return False
    now = timezone.now()
    with transaction.atomic():
        PublishingBatch.objects.select_for_update().get(pk=batch.pk)
        if PublishQueue.objects.filter(task__batch=batch, status=PublishQueue.Status.PROCESSING).exists():
            return False
        queue = PublishQueue.objects.select_for_update(skip_locked=True).filter(
            task__batch=batch, task__channel__platform__code__in=platforms,
            task__status=PublishingTask.Status.PENDING,
            status=PublishQueue.Status.SCHEDULED, scheduled_at__lte=now,
        ).select_related("task__channel__platform").order_by("scheduled_at", "pk").first()
        if queue is None:
            return False
        previous = PublishingTask.objects.filter(batch=batch, finished_at__isnull=False).order_by("-finished_at").first()
        if previous and queue.random_delay:
            earliest = previous.finished_at + timedelta(seconds=queue.random_delay)
            if earliest > now:
                if queue.scheduled_at < earliest:
                    queue.scheduled_at = earliest
                    queue.save(update_fields=["scheduled_at", "updated_at"])
                return False
        queue.status = PublishQueue.Status.PROCESSING
        queue.save(update_fields=["status", "updated_at"])
        platform = queue.task.channel.platform.code

    try:
        if platform == "facebook":
            publish_facebook_task.run(queue.task_id, queue.pk)
        elif platform == "instagram":
            publish_instagram_task.run(queue.task_id, queue.pk, public_base_url=public_base_url)
        else:
            publish_youtube_short_task.run(queue.task_id, queue.pk)
    finally:
        # Retain spacing after an overdue batch is resumed rather than bursting all posts.
        with transaction.atomic():
            PublishingBatch.objects.select_for_update().get(pk=batch.pk)
            cursor = timezone.now()
            for pending in PublishQueue.objects.select_for_update().filter(
                task__batch=batch, status=PublishQueue.Status.SCHEDULED,
                task__status=PublishingTask.Status.PENDING,
            ).order_by("scheduled_at", "pk"):
                earliest = cursor + timedelta(seconds=pending.random_delay)
                if pending.scheduled_at < earliest:
                    pending.scheduled_at = earliest
                    pending.save(update_fields=["scheduled_at", "updated_at"])
                cursor = pending.scheduled_at
    return True
