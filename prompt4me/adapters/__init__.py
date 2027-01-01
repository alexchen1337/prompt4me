"""Surface-agnostic context adapters and desktop OS integration for prompt4me."""

from .agent_watcher import AgentSessionWatcher
from .antigravity_adapter import parse_antigravity_transcript_messages, watch_transcript_file
from .antigravity_watcher import AntigravityTranscriptWatcher, discover_latest_transcript
from .clipboard_adapter import clipboard_text_to_messages
from .desktop_bridge import list_adapters
from .desktop_controller import DesktopController
from .os_caret import AnchorRect, get_prompt_anchor
from .os_clipboard import ClipboardWatcher, read_clipboard
from .os_injector import InjectionResult, inject_text_into_window
from .os_window import ActiveWindow, classify_surface, get_active_window
from .terminal_adapter import terminal_output_to_messages
from .tmux_watcher import TmuxPaneWatcher, capture_tmux_pane
from .web_adapter import normalize_web_messages

__all__ = [
    "ActiveWindow",
    "AgentSessionWatcher",
    "AnchorRect",
    "AntigravityTranscriptWatcher",
    "ClipboardWatcher",
    "DesktopController",
    "InjectionResult",
    "TmuxPaneWatcher",
    "capture_tmux_pane",
    "classify_surface",
    "clipboard_text_to_messages",
    "discover_latest_transcript",
    "get_active_window",
    "get_prompt_anchor",
    "inject_text_into_window",
    "list_adapters",
    "normalize_web_messages",
    "parse_antigravity_transcript_messages",
    "read_clipboard",
    "terminal_output_to_messages",
    "watch_transcript_file",
]
