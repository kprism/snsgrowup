from __future__ import annotations

import json
import re
import logging
from dataclasses import dataclass

from django.conf import settings
from openai import OpenAI, APIConnectionError, APITimeoutError, APIStatusError

logger = logging.getLogger(__name__)


class AIGenerationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class AIPostDraft:
    message: str
    tags: list[str]

    @property
    def hashtag_text(self) -> str:
        return " ".join(f"#{tag.lstrip('#').strip()}" for tag in self.tags if tag.strip())


def _normalize_tags(values) -> list[str]:
    tags: list[str] = []
    for value in values or []:
        tag = re.sub(r"[^0-9A-Za-z가-힣_]", "", str(value).lstrip("#").strip())
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= 8:
            break
    return tags


def generate_facebook_post(*, title: str, body: str, source_url: str = "") -> AIPostDraft:
    if not settings.OPENAI_API_KEY.strip():
        raise AIGenerationError("not_configured", "AI 서비스가 아직 설정되지 않았습니다. 관리자에게 문의해 주세요.")

    client = OpenAI(api_key=settings.OPENAI_API_KEY.strip(), timeout=30.0, max_retries=0)
    model = settings.OPENAI_POST_MODEL
    prompt = f"""
다음 한국어 뉴스 기사를 Facebook 페이지용 게시문으로 바꿔라.

규칙:
- 사실관계를 추가하거나 과장하지 않는다.
- 핵심 내용을 자연스럽고 읽기 쉽게 3~6문장으로 작성한다.
- 제목을 그대로 반복하지 않는다.
- 불필요한 인사말과 광고성 표현을 쓰지 않는다.
- 마지막 문장은 독자의 관심을 유도하되 억지 질문은 피한다.
- 기사와 직접 관련된 한국어 태그를 5~8개 추천한다.
- 태그에는 # 문자를 넣지 않는다.
- 반드시 JSON 객체 하나만 반환한다.

반환 형식:
{{"message":"게시문","tags":["태그1","태그2"]}}

제목: {title}
본문: {body[:6000]}
원문 URL: {source_url}
""".strip()

    schema = {
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["message", "tags"],
        "additionalProperties": False,
    }
    options = {}
    if model in {"gpt-6-luna", "gpt-6.1-terra"}:
        options["reasoning"] = {"effort": "none"}
    try:
        response = client.responses.create(
            model=model,
            input=prompt,
            max_output_tokens=1200,
            text={"format": {"type": "json_schema", "name": "news_post",
                             "strict": True, "schema": schema}},
            **options,
        )
    except APITimeoutError as exc:
        logger.warning("AI post generation timed out")
        raise AIGenerationError("timeout", "AI 응답이 지연되었습니다. 다시 생성해 주세요.") from exc
    except APIConnectionError as exc:
        logger.warning("AI post connection failed")
        raise AIGenerationError("connection", "AI 서비스에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.") from exc
    except APIStatusError as exc:
        status = exc.status_code
        code = getattr(exc, "code", None)
        logger.warning("AI post API status=%s", status)
        if status == 401:
            error = ("authentication", "AI 서비스 인증에 실패했습니다. 관리자에게 문의해 주세요.")
        elif status == 403:
            error = ("permission", "AI 모델 접근 권한이 없습니다. 관리자에게 문의해 주세요.")
        elif status == 404 or code == "model_not_found":
            error = ("model_unavailable", "AI 모델을 사용할 수 없습니다. 관리자에게 문의해 주세요.")
        elif status == 429 and code in {"insufficient_quota", "credit_balance_exhausted",
              "billing_hard_limit_reached", "organization_spend_limit_exceeded",
              "project_spend_limit_exceeded", "api_key_spend_limit_exceeded", "organization_usage_limit_exceeded"}:
            error = ("quota", "AI API 이용 한도 또는 잔액을 확인해 주세요. 관리자에게 문의해 주세요.")
        elif status == 429:
            error = ("rate_limit", "AI 요청이 많습니다. 잠시 후 다시 시도해 주세요.")
        elif status == 400:
            error = ("invalid_request", "AI 요청 설정을 확인해야 합니다. 관리자에게 문의해 주세요.")
        else:
            error = ("upstream", "AI 서비스 응답 오류입니다. 잠시 후 다시 시도해 주세요.")
        logger.warning("AI post failure category=%s", error[0])
        raise AIGenerationError(*error) from exc

    if getattr(response, "status", "completed") != "completed":
        raise AIGenerationError("incomplete", "AI 답변이 완료되지 않았습니다. 다시 생성해 주세요.")
    try:
        data = json.loads((response.output_text or "").strip())
        if not isinstance(data, dict) or not isinstance(data.get("message"), str) or not isinstance(data.get("tags"), list):
            raise ValueError("invalid draft")
        message = data["message"].strip()
        tags = _normalize_tags(data["tags"])
        if not message or not tags:
            raise ValueError("empty draft")
    except (ValueError, TypeError) as exc:
        raise AIGenerationError("invalid_output", "AI 게시문 또는 추천 태그를 생성하지 못했습니다. 다시 시도해 주세요.") from exc
    return AIPostDraft(message=message, tags=tags)
