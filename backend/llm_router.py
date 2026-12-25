from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

ProviderName = Literal["groq", "gemini"]


@dataclass(frozen=True)
class RouteDecision:
    provider: ProviderName
    model: str
    reason: str


def choose_llm_route(
    *,
    has_user_attachments: bool,
    groq_exhausted: bool,
) -> RouteDecision:
    if has_user_attachments:
        return RouteDecision(
            provider="gemini",
            model=os.getenv("GEMINI_VISION_MODEL", "gemini-2.5-flash"),
            reason="user_supplied_image_or_pdf",
        )
    if groq_exhausted:
        return RouteDecision(
            provider="gemini",
            model=os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash-lite"),
            reason="groq_quota_or_rate_limit_fallback",
        )
    return RouteDecision(
        provider="groq",
        model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
        reason="primary_text_sql_llm",
    )