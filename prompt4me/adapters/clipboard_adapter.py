"""Universal clipboard bridge adapter for native desktop AI apps (ChatGPT Desktop, Claude Desktop)."""

from __future__ import annotations

from ..schemas import ChatMessage
from .base import ContextAdapter

CLIPBOARD_ADAPTER_INFO = ContextAdapter(
    id="clipboard-bridge",
    name="Clipboard Bridge",
    surface="chatgpt-desktop / claude-desktop / any",
    mode="ready",
    description="Zero-permission fallback: copy any AI reply from ChatGPT Desktop, Claude Desktop, or Slack to predict your next turn.",
    capabilities=["clipboard_snapshot", "zero_accessibility_perms", "ws_push"],
    endpoint="/api/v1/adapters/clipboard/ingest",
)


def clipboard_text_to_messages(text: str) -> list[ChatMessage]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    return [ChatMessage(role="assistant", content=cleaned[:1800])]
