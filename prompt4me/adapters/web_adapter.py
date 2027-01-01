"""Web overlay SDK context normalizer (Antigravity Web, ChatGPT, Claude, Mobile PWA)."""

from __future__ import annotations

from ..schemas import ChatMessage, SurfaceType
from .base import ContextAdapter

WEB_ADAPTER_INFO = ContextAdapter(
    id="web-overlay",
    name="Web Overlay SDK",
    surface="antigravity / chatgpt / claude / mobile",
    mode="active",
    description="Zero-extension JS overlay attaching floating Wispr Flow pill + inline ghost text to any composer.",
    capabilities=["floating_pill", "inline_ghost", "tab_prefill", "mobile_space_tap"],
    endpoint="/api/v1/predict",
)


def normalize_web_messages(messages: list[ChatMessage], surface: SurfaceType) -> list[ChatMessage]:
    cleaned: list[ChatMessage] = []
    for msg in messages:
        content = (msg.content or "").strip()
        if not content:
            continue
        cleaned.append(ChatMessage(role=msg.role, content=content[:1800]))
    if len(cleaned) > 40:
        return [cleaned[0], *cleaned[-39:]]
    return cleaned
