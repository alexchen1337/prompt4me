"""Desktop floating overlay bridge registry."""

from __future__ import annotations

from .antigravity_adapter import ANTIGRAVITY_ADAPTER_INFO
from .base import ContextAdapter
from .clipboard_adapter import CLIPBOARD_ADAPTER_INFO
from .terminal_adapter import TERMINAL_ADAPTER_INFO
from .web_adapter import WEB_ADAPTER_INFO


def list_adapters(*, desktop_active: bool = False) -> list[dict]:
    desktop_bridge = ContextAdapter(
        id="native-desktop-pill",
        name="Native Desktop Pill",
        surface="macos / linux / windows",
        mode="active" if desktop_active else "ready",
        description=(
            "Electron always-on-top floating pill hooked to active OS windows, global hotkeys, "
            "clipboard/tmux/Antigravity watchers, and non-destructive text injection."
        ),
        capabilities=["always_on_top_pill", "os_window_detect", "global_hotkeys", "non_destructive_inject", "ws_overlay"],
        endpoint="ws://127.0.0.1:47821/ws/overlay",
    )
    clip = ContextAdapter(
        id=CLIPBOARD_ADAPTER_INFO.id,
        name=CLIPBOARD_ADAPTER_INFO.name,
        surface=CLIPBOARD_ADAPTER_INFO.surface,
        mode="active" if desktop_active else CLIPBOARD_ADAPTER_INFO.mode,
        description=CLIPBOARD_ADAPTER_INFO.description,
        capabilities=CLIPBOARD_ADAPTER_INFO.capabilities,
        endpoint=CLIPBOARD_ADAPTER_INFO.endpoint,
    )
    return [
        WEB_ADAPTER_INFO.to_info().model_dump(),
        desktop_bridge.to_info().model_dump(),
        ANTIGRAVITY_ADAPTER_INFO.to_info().model_dump(),
        clip.to_info().model_dump(),
        TERMINAL_ADAPTER_INFO.to_info().model_dump(),
    ]
