"""Real X11 desktop end-to-end tests for prompt4me OS adapters, watchers, and injection."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest
import websockets

from prompt4me.adapters import classify_surface, get_active_window, inject_text_into_window


@pytest.fixture(scope="module")
def x11_display():
    """Always spin up an isolated Xvfb :97 + openbox desktop for deterministic X11 E2E tests."""
    disp = ":97"
    xvfb = subprocess.Popen(
        ["Xvfb", disp, "-screen", "0", "1280x800x24", "-ac"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.6)
    env = os.environ.copy()
    env["DISPLAY"] = disp
    ob = subprocess.Popen(["openbox"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.4)
    old_display = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = disp
    try:
        yield disp
    finally:
        if old_display is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = old_display
        ob.terminate()
        xvfb.terminate()
        for proc in (ob, xvfb):
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture(scope="module")
def desktop_daemon(x11_display):
    with tempfile.TemporaryDirectory(prefix="p4m_desk_test_") as tmp:
        db_path = Path(tmp) / "desk.db"
        transcript_path = Path(tmp) / "transcript.jsonl"
        transcript_path.write_text("", encoding="utf-8")
        port = 47861
        llama_port = 47862
        code = f"""
from pathlib import Path
import uvicorn
from prompt4me.config import Settings
from prompt4me.server import create_app

class DeskSettings(Settings):
    @property
    def db_path(self) -> Path:
        return Path({str(db_path)!r})

cfg = DeskSettings(
    home_dir=Path.home() / ".prompt4me",
    daemon_host="127.0.0.1",
    daemon_port={port},
    llama_host="127.0.0.1",
    llama_port={llama_port},
    default_model_id="qwen3.5-0.8b",
    threads=4,
    context_size=2048,
)
app = create_app(cfg, start_engine=True)
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""
        env = os.environ.copy()
        env["DISPLAY"] = x11_display
        env["PROMPT4ME_DESKTOP_WATCHERS"] = "1"
        env["PROMPT4ME_ANTIGRAVITY_TRANSCRIPT"] = str(transcript_path)
        proc = subprocess.Popen([sys.executable, "-c", code], env=env)
        base_url = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(90):
                try:
                    r = httpx.get(f"{base_url}/api/v1/health", timeout=1.0)
                    if r.status_code == 200 and r.json()["engine"]["status"] == "ok":
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            assert ready, "Desktop daemon failed to start"
            yield base_url, transcript_path
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_surface_classifier_any_window():
    assert classify_surface("prompt4me - Antigravity", "Antigravity") == ("antigravity", False, False)
    assert classify_surface("ChatGPT — Mobile LLM Eval - Google Chrome", "Google-chrome") == ("chatgpt", False, False)
    assert classify_surface("Claude - Google Chrome", "Google-chrome") == ("claude", False, False)
    assert classify_surface("antigravity@devbox", "XTerm") == ("terminal", True, False)
    assert classify_surface("zsh", "Alacritty") == ("terminal", True, False)
    assert classify_surface("Slack — #engineering", "Tk") == ("generic", False, False)
    assert classify_surface("prompt4me-overlay", "Electron") == ("generic", False, True)


def test_real_x11_window_detect_and_inject(x11_display):
    with tempfile.TemporaryDirectory() as tmp:
        out_file = Path(tmp) / "tk_result.txt"
        tk_script = f"""
import tkinter as tk
from pathlib import Path

root = tk.Tk()
root.title("Slack — #engineering")
root.geometry("500x260+100+100")
txt = tk.Text(root, width=50, height=5)
txt.pack(padx=12, pady=12)
txt.focus_force()

def dump():
    Path({str(out_file)!r}).write_text(txt.get("1.0", "end-1c"), encoding="utf-8")
    root.destroy()

root.after(2600, dump)
root.mainloop()
"""
        env = os.environ.copy()
        env["DISPLAY"] = x11_display
        tk_proc = subprocess.Popen([sys.executable, "-c", tk_script], env=env)
        try:
            win = None
            for _ in range(30):
                w = get_active_window()
                if w and "Slack" in w.title:
                    win = w
                    break
                time.sleep(0.1)
            assert win is not None, "Failed to detect live Tkinter Slack window on X11"
            assert win.surface == "generic"
            assert win.is_terminal is False

            res = inject_text_into_window("too heavy, keep it flat", win)
            assert res.ok is True, f"Injection failed: {res.error}"
            tk_proc.wait(timeout=6)
            content = out_file.read_text(encoding="utf-8")
            assert content == "too heavy, keep it flat"
            assert "\n" not in content
        finally:
            if tk_proc.poll() is None:
                tk_proc.terminate()


def test_real_clipboard_watcher_and_echo_suppression(desktop_daemon, x11_display):
    base_url, _ = desktop_daemon
    env = os.environ.copy()
    env["DISPLAY"] = x11_display

    # Spawn a real Tkinter target window so accept() injects into a real OS window
    out_file = Path(tempfile.mkdtemp()) / "clip_tk.txt"
    tk_script = f"""
import tkinter as tk
from pathlib import Path
root = tk.Tk()
root.title("ChatGPT — Notes")
root.geometry("500x240+120+120")
txt = tk.Text(root, width=50, height=5)
txt.pack(padx=12, pady=12)
txt.focus_force()
def check_dump():
    Path({str(out_file)!r}).write_text(txt.get("1.0", "end-1c"), encoding="utf-8")
    root.after(200, check_dump)
root.after(300, check_dump)
root.mainloop()
"""
    tk_proc = subprocess.Popen([sys.executable, "-c", tk_script], env=env)
    try:
        time.sleep(0.8)
        # Copy a realistic AI reply to the REAL X11 clipboard via xclip
        ai_reply = "I implemented a Redis caching layer, connection pool wrapper, and YAML loader for the prediction daemon."
        subprocess.run(
            ["xclip", "-i", "-selection", "clipboard"],
            input=ai_reply,
            text=True,
            env=env,
            check=True,
        )
        # Wait for clipboard watcher -> real llama-server -> last_prediction
        pred = None
        for _ in range(50):
            st = httpx.get(f"{base_url}/api/v1/desktop/status", timeout=2.0).json()
            if st.get("last_prediction"):
                pred = st["last_prediction"]
                break
            time.sleep(0.25)
        assert pred is not None, "Clipboard watcher did not trigger prediction"
        first_pred_at = httpx.get(f"{base_url}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]

        # Inject via /api/v1/desktop/accept -> real xclip + xdotool ctrl+v
        acc = httpx.post(f"{base_url}/api/v1/desktop/accept", json={"choice": "primary"}, timeout=10.0).json()
        assert acc["ok"] is True
        time.sleep(0.8)
        injected = out_file.read_text(encoding="utf-8")
        assert injected == pred["primary"]

        # Verify clipboard echo suppression: self-write must NOT trigger a new prediction
        time.sleep(1.0)
        st_after = httpx.get(f"{base_url}/api/v1/desktop/status", timeout=2.0).json()
        assert st_after["last_prediction_at"] == first_pred_at
    finally:
        tk_proc.terminate()
        try:
            tk_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            tk_proc.kill()


def test_real_antigravity_transcript_watcher(desktop_daemon):
    base_url, transcript_path = desktop_daemon
    before = httpx.get(f"{base_url}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]

    # Append a real conversation turn to the watched transcript.jsonl
    with transcript_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"role": "user", "content": "Add retry logic for daemon restarts"}) + "\n")
        fh.write(json.dumps({"role": "assistant", "content": "Added retry backoff and 5 unit tests in tests/test_retry.py, not run yet. Want me to run pytest?"}) + "\n")

    updated = None
    for _ in range(50):
        st = httpx.get(f"{base_url}/api/v1/desktop/status", timeout=2.0).json()
        if st["last_prediction_at"] > before and st["last_prediction"]["surface"] == "antigravity":
            updated = st["last_prediction"]
            break
        time.sleep(0.25)
    assert updated is not None, "AntigravityTranscriptWatcher did not fire on appended transcript turn"
    assert updated["primary"]


def test_real_terminal_ingest_and_bash_hook(desktop_daemon):
    base_url, _ = desktop_daemon
    # Check bash hook syntax cleanly
    res = subprocess.run(["bash", "-n", "scripts/shell/prompt4me.bash"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    r = httpx.post(
        f"{base_url}/api/v1/adapters/terminal/ingest",
        json={"command": "pytest -q tests/test_context.py", "output": "4 passed in 0.12s. 2 files modified.", "cwd": "/repo"},
        timeout=30.0,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["surface"] == "terminal"
    assert data["primary"]
    assert data["telemetry"]["model_id"] == "qwen3.5-0.8b"


def test_tmux_watcher_debounce_and_self_injection_suppression(monkeypatch):
    import asyncio
    from prompt4me.adapters import tmux_watcher as tw

    snapshots = [
        "",
        "source prompt4me.bash",
        "source prompt4me.bash && pytest",
        "tests/test_context.py .... 4 passed in 0.24s",
        "tests/test_context.py .... 4 passed in 0.24s",
        "tests/test_context.py .... 4 passed in 0.24s\nuser@host$ show git diff",
        "tests/test_context.py .... 4 passed in 0.24s\nuser@host$ show git diff",
        "tests/test_context.py .... 4 passed in 0.24s\nuser@host$ show git diff",
    ]
    idx = {"i": 0}

    def fake_capture(lines: int = 35) -> str:
        val = snapshots[min(idx["i"], len(snapshots) - 1)]
        idx["i"] += 1
        return val

    monkeypatch.setattr(tw, "capture_tmux_pane", fake_capture)

    async def _run() -> list[str]:
        watcher = tw.TmuxPaneWatcher(poll_interval=0.02, settle_polls=2)
        emitted: list[str] = []

        async def on_out(snap: str) -> None:
            emitted.append(snap)
            watcher.mark_self_injection("show git diff", duration=2.0)

        await watcher.start(on_out)
        await asyncio.sleep(0.28)
        await watcher.stop()
        return emitted

    emitted = asyncio.run(_run())
    assert emitted == ["tests/test_context.py .... 4 passed in 0.24s"]


def test_electron_command_and_windows_surface_classification(tmp_path, monkeypatch):
    from prompt4me import cli

    # Direct Electron binary path wins when present
    desk = tmp_path / "desktop"
    bin_path = (
        desk / "node_modules" / "electron" / "dist" / ("electron.exe" if os.name == "nt" else "electron")
    )
    bin_path.parent.mkdir(parents=True)
    bin_path.write_text("", encoding="utf-8")
    assert cli._resolve_electron_command(desk) == [str(bin_path), str(desk)]

    # Missing node_modules/electron fails fast with an actionable install error
    empty_desk = tmp_path / "desktop_empty"
    empty_desk.mkdir()
    monkeypatch.setattr("shutil.which", lambda name: r"C:\Program Files\nodejs\npm.cmd" if name in ("npm.cmd", "npm") else None)
    with pytest.raises(FileNotFoundError, match="npm install"):
        cli._resolve_electron_command(empty_desk)

    # Fallback resolves npm.cmd / npm via shutil.which when electron package exists without dist binary
    (empty_desk / "node_modules" / "electron").mkdir(parents=True)
    assert cli._resolve_electron_command(empty_desk) == [r"C:\Program Files\nodejs\npm.cmd", "start"]

    # Windows executable stem classification
    assert classify_surface("PowerShell", "WindowsTerminal") == ("terminal", True, False)
    assert classify_surface("Administrator: PowerShell", "pwsh") == ("terminal", True, False)
    assert classify_surface("Windows PowerShell", "powershell") == ("terminal", True, False)
    assert classify_surface("Command Prompt", "cmd") == ("terminal", True, False)
    assert classify_surface("ChatGPT - Google Chrome", "chrome") == ("chatgpt", False, False)
    assert classify_surface("prompt4me - Antigravity", "Antigravity") == ("antigravity", False, False)
