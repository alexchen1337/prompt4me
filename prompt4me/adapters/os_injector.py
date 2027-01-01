"""Cross-platform non-destructive OS text injector (NEVER presses Enter)."""

from __future__ import annotations

import platform
import subprocess
import time
from dataclasses import dataclass
from typing import Callable

from .os_window import ActiveWindow


@dataclass(frozen=True)
class InjectionResult:
    ok: bool
    method: str
    target_window_id: str
    target_label: str
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "method": self.method,
            "target_window_id": self.target_window_id,
            "target_label": self.target_label,
            "error": self.error,
        }


def _xclip_read() -> str:
    try:
        proc = subprocess.run(
            ["xclip", "-o", "-selection", "clipboard"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _xclip_write(text: str) -> bool:
    try:
        proc = subprocess.run(
            ["xclip", "-i", "-selection", "clipboard"],
            input=text,
            text=True,
            timeout=1.5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def inject_text_into_window(
    text: str,
    target: ActiveWindow | None,
    *,
    mark_self_write: Callable[[str], None] | None = None,
    restore_clipboard: bool = True,
) -> InjectionResult:
    """Inject editable draft text into the target OS window. NEVER sends Enter."""
    clean_text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if not clean_text:
        return InjectionResult(False, "none", "", "", "Empty prediction text.")
    if target is None or not target.window_id:
        return InjectionResult(False, "none", "", "", "No target OS window captured yet.")

    sys_name = platform.system().lower()
    if sys_name == "linux":
        try:
            subprocess.run(
                ["xdotool", "windowactivate", "--sync", str(target.window_id)],
                timeout=2.0,
                check=False,
                capture_output=True,
            )
            time.sleep(0.08)

            if target.is_terminal:
                proc = subprocess.run(
                    ["xdotool", "type", "--clearmodifiers", "--delay", "3", "--", clean_text],
                    timeout=8.0,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return InjectionResult(
                        False, "xdotool_type", target.window_id, target.display_label(), proc.stderr.strip()
                    )
                return InjectionResult(True, "xdotool_type", target.window_id, target.display_label())

            prev_clip = _xclip_read() if restore_clipboard else ""
            if mark_self_write:
                mark_self_write(clean_text)
            if not _xclip_write(clean_text):
                return InjectionResult(
                    False, "xclip_ctrl_v", target.window_id, target.display_label(), "xclip write failed"
                )
            time.sleep(0.06)
            proc = subprocess.run(
                ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                timeout=2.0,
                check=False,
                capture_output=True,
                text=True,
            )
            time.sleep(0.18)
            if restore_clipboard:
                if mark_self_write and prev_clip:
                    mark_self_write(prev_clip)
                _xclip_write(prev_clip)
            if proc.returncode != 0:
                return InjectionResult(
                    False, "xclip_ctrl_v", target.window_id, target.display_label(), proc.stderr.strip()
                )
            return InjectionResult(True, "xclip_ctrl_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "linux_x11", target.window_id, target.display_label(), str(exc))

    if sys_name == "darwin":
        try:
            if mark_self_write:
                mark_self_write(clean_text)
            subprocess.run(["pbcopy"], input=clean_text, text=True, timeout=2.0, check=True)
            app_name = (target.app_class or target.window_id).replace('"', '\\"')
            script = (
                f'tell application "{app_name}" to activate\n'
                'delay 0.12\n'
                'tell application "System Events" to keystroke "v" using command down'
            )
            subprocess.run(["osascript", "-e", script], timeout=3.0, check=True)
            return InjectionResult(True, "pbcopy_cmd_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "macos", target.window_id, target.display_label(), str(exc))

    if sys_name == "windows":
        try:
            if mark_self_write:
                mark_self_write(clean_text)
            safe = clean_text.replace("'", "''")
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Set-Clipboard -Value '{safe}'"],
                timeout=2.0,
                check=True,
            )
            subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "$ws=New-Object -ComObject WScript.Shell; Start-Sleep -Milliseconds 100; $ws.SendKeys('^v')",
                ],
                timeout=3.0,
                check=True,
            )
            return InjectionResult(True, "win_ctrl_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "windows", target.window_id, target.display_label(), str(exc))

    return InjectionResult(False, "unsupported", target.window_id, target.display_label(), f"Unsupported OS: {sys_name}")
