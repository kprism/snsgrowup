from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from io import BytesIO
from typing import Any, Callable
from urllib.request import Request, urlopen

import feedparser
from PIL import Image
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import strip_tags

from contents.models import ContentItem
from .models import PressProfile


ProgressCallback = Callable[[int, int, str], None]


@dataclass
class RSSCollectResult:
    created: int = 0
    skipped: int = 0
    failed: int = 0
    feed_title: str = ""
    image_failed: int = 0


def _entry_value(entry: Any, key: str, default: str = "") -> str:
    value = entry.get(key, default)
    return str(value or default).strip()


def _published_at(entry: Any):
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            try:
                return datetime(*value[:6], tzinfo=UTC)
            except (TypeError, ValueError, OverflowError):
                continue

    for key in ("published", "updated"):
        raw = _entry_value(entry, key)
        if not raw:
            continue
        try:
            parsed = parsedate_to_datetime(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _body(entry: Any) -> str:
    candidates = []
    for item in entry.get("content", []) or []:
        candidates.append(item.get("value", ""))
    candidates.extend([entry.get("summary", ""), entry.get("description", "")])
    for raw in candidates:
        text = strip_tags(unescape(str(raw or ""))).strip()
        if text:
            return text
    return ""


def _image_url(entry: Any) -> str:
    for media in entry.get("media_content", []) or []:
        url = str(media.get("url", "")).strip()
        if url:
            return url

    for media in entry.get("media_thumbnail", []) or []:
        url = str(media.get("url", "")).strip()
        if url:
            return url

    for enclosure in entry.get("enclosures", []) or []:
        url = str(enclosure.get("href") or enclosure.get("url") or "").strip()
        media_type = str(enclosure.get("type", ""))
        if url and (not media_type or media_type.startswith("image/")):
            return url
    return ""


def _download_webp(image_url: str) -> bytes | None:
    if not image_url:
        return None
    try:
        request = Request(image_url, headers={"User-Agent": "SNSGROWUP/1.0"})
        with urlopen(request, timeout=8) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if not raw or len(raw) > 8 * 1024 * 1024:
            return None
        with Image.open(BytesIO(raw)) as source:
            image = source.convert("RGB")
            image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, format="WEBP", quality=82, method=3)
        return output.getvalue()
    except Exception:
        return None


def _read_feed(profile: PressProfile):
    try:
        request = Request(profile.rss_url, headers={"User-Agent": "SNSGROWUP/1.0"})
        with urlopen(request, timeout=10) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
            base_url = response.geturl()
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("RSS 파일이 너무 큽니다.")
        feed = feedparser.parse(raw, response_headers={"content-location": base_url})
    except Exception as exc:
        raise ValueError("RSS를 가져오지 못했습니다. 주소와 연결 상태를 확인해 주세요.") from exc
    if (not getattr(feed, "version", "") or getattr(feed, "bozo", False)) and not feed.entries:
        raise ValueError("RSS를 읽을 수 없습니다. 형식을 확인해 주세요.")
    return feed


def inspect_feed(profile: PressProfile) -> dict[str, Any]:
    feed = _read_feed(profile)
    return {
        "title": str(feed.feed.get("title", "")).strip(),
        "entry_count": len(feed.entries),
        "version": getattr(feed, "version", "") or "unknown",
    }


def read_entries(profile: PressProfile, limit: int = 100):
    feed = _read_feed(profile)
    entries = []
    for entry in feed.entries[:limit]:
        source_url = _entry_value(entry, "link")
        published_at = _published_at(entry)
        entries.append({
            "title": _entry_value(entry, "title")[:300],
            "source_url": source_url,
            "guid": (_entry_value(entry, "id") or source_url)[:500],
            "body": _body(entry)[:100000],
            "published_at": published_at.isoformat() if published_at else None,
            "image_url": _image_url(entry),
        })
    return entries, str(feed.feed.get("title", "")).strip()


def collect_entries(profile: PressProfile, entries: list[dict]) -> RSSCollectResult:
    result = RSSCollectResult()
    images = []
    for entry in entries:
        if not entry["title"] or not entry["guid"]:
            result.failed += 1
            continue
        try:
            with transaction.atomic():
                item, created = ContentItem.objects.get_or_create(
                    owner=profile.user,
                    external_guid=entry["guid"],
                    defaults={
                        "source_type": ContentItem.SourceType.RSS,
                        "title": entry["title"],
                        "body": entry["body"],
                        "source_url": entry["source_url"],
                        "published_at": parse_datetime(entry["published_at"]) if entry["published_at"] else None,
                    },
                )
            if created:
                result.created += 1
            else:
                result.skipped += 1
            if entry["image_url"] and (not item.representative_image or not item.representative_image.storage.persistent_exists(item.representative_image.name)):
                images.append((item, entry["image_url"]))
        except Exception:
            result.failed += 1
    if images:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for (item, _), raw in zip(images, pool.map(_download_webp, (url for _, url in images))):
                if not raw:
                    result.image_failed += 1
                    continue
                try:
                    with transaction.atomic():
                        item.representative_image.save(f"rss-{item.pk}.webp", ContentFile(raw), save=True)
                except Exception:
                    result.image_failed += 1
    return result


def collect_feed(profile: PressProfile, *, limit: int = 100,
                 progress_callback: ProgressCallback | None = None) -> RSSCollectResult:
    try:
        entries, title = read_entries(profile, limit)
    except ValueError:
        profile.rss_verified = False
        profile.collection_status = "failed"
        profile.save(update_fields=["rss_verified", "collection_status"])
        raise
    result = RSSCollectResult(feed_title=title)
    total = len(entries)
    if progress_callback:
        progress_callback(0, total, "RSS 목록을 확인하고 있습니다.")
    for offset in range(0, total, 3):
        batch = collect_entries(profile, entries[offset:offset + 3])
        for key in ("created", "skipped", "failed", "image_failed"):
            setattr(result, key, getattr(result, key) + getattr(batch, key))
        if progress_callback:
            current = min(offset + 3, total)
            progress_callback(current, total, f"기사와 이미지를 처리하고 있습니다. {current}/{total}")
    profile.rss_verified = True
    profile.collection_status = "success"
    profile.last_collected_at = timezone.now()
    profile.save(update_fields=["rss_verified", "collection_status", "last_collected_at"])
    return result
