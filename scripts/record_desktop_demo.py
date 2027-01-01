#!/usr/bin/env python3
"""Record a real full-desktop E2E screencast of prompt4me floating above 4 separate OS windows.

Runs on Xvfb :99 + openbox + xcompmgr, captures with `ffmpeg -f x11grab`, and demonstrates:
  1. Antigravity App window (Chrome --app) + live transcript.jsonl watcher (Prompt #2 -> #3 -> #4)
  2. Real Google Chrome on a plain ChatGPT-like page (ZERO browser extension, ZERO prompt4me JS)
     via OS clipboard watcher + physical Ctrl+V injection
  3. Real xterm terminal running tmux + bash (prompt4me.bash) -> dark obsidian floating pill
     + physical command-line typing (never auto-executes)
  4. Real native GUI desktop app (Tkinter "Slack — #engineering") -> persona shift to Maya
     + physical injection into the native reply box
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ARTIFACT_DIR = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "fb226239-8085-476b-9167-4a903ce45930"
)
REPO_ROOT = Path(__file__).resolve().parent.parent
DISPLAY = ":98"
PORT = 47871
LLAMA_PORT = 47872
BASE_URL = f"http://127.0.0.1:{PORT}"
MP4_OUT = ARTIFACT_DIR / "prompt4me_desktop_e2e_demo.mp4"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["DISPLAY"] = DISPLAY
    return env


def _wait_for_window(title_substr: str, timeout: float = 12.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        proc = subprocess.run(
            ["xdotool", "search", "--name", title_substr],
            env=_env(),
            capture_output=True,
            text=True,
        )
        ids = [x.strip() for x in (proc.stdout or "").splitlines() if x.strip().isdigit()]
        if ids:
            return ids[-1]
        time.sleep(0.2)
    raise RuntimeError(f"Window matching '{title_substr}' did not appear")


def _focus_window(wid: str) -> None:
    subprocess.run(["xdotool", "windowactivate", "--sync", wid], env=_env(), capture_output=True)
    time.sleep(0.25)


def _screenshot(name: str) -> None:
    out = ARTIFACT_DIR / name
    subprocess.run(["scrot", "-o", str(out)], env=_env(), check=False)


def _wait_for_new_prediction(prev_ts: float, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()
        if st["last_prediction_at"] > prev_ts and st["last_prediction"]:
            return st
        time.sleep(0.25)
    raise RuntimeError("Timed out waiting for new desktop prediction")


def _set_clipboard(text: str) -> None:
    subprocess.run(["xclip", "-i", "-selection", "clipboard"], input=text, text=True, env=_env(), check=True)


def _kill_proc(proc: subprocess.Popen | None, name: str = "", sig=signal.SIGTERM) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.send_signal(sig)
        proc.wait(timeout=6)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _make_html_pages(tmp: Path) -> tuple[Path, Path]:
    ag_html = tmp / "antigravity.html"
    ag_html.write_text(
        """<!DOCTYPE html><html><head><meta charset="utf-8"><title>prompt4me - Antigravity</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family: "Instrument Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#fafaf7; color:#141413; display:flex; flex-direction:column; height:100vh; -webkit-font-smoothing: antialiased; }
  header { padding:13px 26px; background:#f5f4ef; border-bottom:1px solid rgba(20,20,19,0.08); display:flex; justify-content:space-between; align-items:center; }
  .h-left { display:flex; align-items:center; gap:10px; }
  .badge { font-size:11px; font-weight:600; color:#4c4b45; background:#fff; border:1px solid rgba(20,20,19,0.10); padding:3px 9px; border-radius:6px; box-shadow:0 1px 2px rgba(20,20,19,0.04); }
  .title { font-size:13.5px; font-weight:600; letter-spacing:-0.015em; }
  .sub { font-size:11px; color:#7c7a72; font-family: ui-monospace, monospace; }
  main { flex:1; padding:30px 76px; overflow:hidden; display:flex; flex-direction:column; gap:18px; }
  .u { align-self:flex-end; background:#efeee8; border:1px solid rgba(20,20,19,0.07); padding:10px 15px; border-radius:16px 16px 4px 16px; max-width:74%; font-size:13.5px; line-height:1.45; }
  .a { font-size:14px; line-height:1.62; max-width:86%; color:#1f1f1d; }
  .role { font-size:11px; font-weight:600; color:#7c7a72; margin-bottom:5px; letter-spacing:0.01em; }
  .dock { padding:12px 76px 26px; }
  .composer { display:flex; align-items:flex-end; gap:10px; background:#ffffff; border:1px solid rgba(20,20,19,0.14); border-radius:16px; padding:11px 12px 11px 15px; box-shadow:0 8px 24px -10px rgba(20,20,19,0.12), 0 2px 6px -2px rgba(20,20,19,0.04); }
  textarea { flex:1; border:none; outline:none; background:transparent; font-size:14px; font-family:inherit; resize:none; color:#141413; line-height:1.45; padding:0; }
  textarea::placeholder { color:#8f8d85; }
  .send { width:28px; height:28px; border-radius:999px; border:none; background:#141413; color:#fafaf7; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0; font-size:13px; font-weight:600; }
</style></head><body>
<header><div class="h-left"><span class="badge">Antigravity</span><span class="title">Daemon Resilience Thread</span></div><span class="sub">transcript.jsonl · live tail</span></header>
<main>
  <div class="u">Make the local prediction daemon resilient if llama-server restarts.</div>
  <div class="a"><div class="role">Gemini Neon · Antigravity</div>I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for the local daemon. All settings can live in config.yaml. Ready for the next step.</div>
</main>
<div class="dock"><div class="composer"><textarea id="box" rows="2" placeholder="Reply to agent…"></textarea><button class="send" aria-label="Send">↑</button></div></div>
<script>document.getElementById('box').focus();</script>
</body></html>""",
        encoding="utf-8",
    )

    # Zero prompt4me JS, zero browser extension! Pure plain HTML mimicking ChatGPT web.
    gpt_html = tmp / "chatgpt.html"
    gpt_html.write_text(
        """<!DOCTYPE html><html><head><meta charset="utf-8"><title>ChatGPT — Mobile LLM Comparison</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family: "Instrument Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#ffffff; color:#141413; display:flex; flex-direction:column; height:100vh; -webkit-font-smoothing: antialiased; }
  header { padding:13px 26px; border-bottom:1px solid rgba(20,20,19,0.08); display:flex; justify-content:space-between; align-items:center; }
  header strong { font-size:14px; font-weight:600; letter-spacing:-0.015em; }
  .tag { font-size:11px; font-weight:500; color:#575650; background:#f4f3ee; border:1px solid rgba(20,20,19,0.09); padding:3px 10px; border-radius:999px; }
  main { flex:1; padding:30px 92px; display:flex; flex-direction:column; gap:18px; }
  .u { align-self:flex-end; background:#f3f2ec; padding:10px 16px; border-radius:18px; font-size:14px; color:#141413; }
  .a { font-size:14px; line-height:1.64; color:#232321; background:#fafaf7; border:1px solid rgba(20,20,19,0.07); padding:15px 18px; border-radius:14px; }
  .role { font-size:11px; font-weight:600; color:#7c7a72; margin-bottom:5px; }
  .dock { padding:12px 92px 26px; }
  .composer { display:flex; align-items:flex-end; gap:10px; background:#fff; border:1px solid rgba(20,20,19,0.14); border-radius:20px; padding:11px 12px 11px 16px; box-shadow:0 8px 24px -10px rgba(20,20,19,0.12), 0 2px 6px -2px rgba(20,20,19,0.04); }
  textarea { flex:1; border:none; outline:none; background:transparent; font-size:14px; font-family:inherit; resize:none; color:#141413; line-height:1.45; padding:0; }
  textarea::placeholder { color:#8f8d85; }
  .send { width:28px; height:28px; border-radius:999px; border:none; background:#141413; color:#fafaf7; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0; font-size:13px; font-weight:600; }
</style></head><body>
<header><strong>ChatGPT</strong><span class="tag">Zero extension · plain Chrome</span></header>
<main>
  <div class="u">Which tiny local LLM should I ship for mobile follow-up prediction?</div>
  <div class="a"><div class="role">ChatGPT</div>Qwen3.5 0.8B (507 MB) gives the sharpest persona fidelity at ~41 tok/s on CPU, while SmolLM2 360M (258 MB) fits in ~420 MB RAM for older phones. Want me to draft a 4-page architecture RFC comparing both models before we run a local benchmark?</div>
</main>
<div class="dock"><div class="composer"><textarea id="gptbox" rows="2" placeholder="Message ChatGPT…"></textarea><button class="send" aria-label="Send">↑</button></div></div>
<script>document.getElementById('gptbox').focus();</script>
</body></html>""",
        encoding="utf-8",
    )
    return ag_html, gpt_html


def _spawn_chrome_app(html_path: Path, profile_dir: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [
            "google-chrome",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--no-sandbox",
            "--test-type",
            "--window-position=80,56",
            "--window-size=1120,660",
            f"--app=file://{html_path}",
        ],
        env=_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _raise_pill() -> None:
    try:
        proc = subprocess.run(
            ["xdotool", "search", "--name", "prompt4me-overlay"],
            env=_env(),
            capture_output=True,
            text=True,
        )
        for wid in (proc.stdout or "").splitlines():
            wid = wid.strip()
            if wid.isdigit():
                subprocess.run(["xdotool", "windowraise", wid], env=_env(), capture_output=True)
    except Exception:
        pass


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    procs: list[tuple[str, subprocess.Popen, int]] = []

    with tempfile.TemporaryDirectory(prefix="p4m_desk_demo_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "demo_desktop.db"
        transcript_path = tmp_path / "transcript.jsonl"
        transcript_path.write_text("", encoding="utf-8")
        ag_html, gpt_html = _make_html_pages(tmp_path)

        try:
            # 1. Start real virtual X11 desktop: Xvfb + openbox + xcompmgr -n (no black shadow boxes)
            print("[desk-demo] Starting Xvfb :98 + openbox + xcompmgr -n…", flush=True)
            xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", "1280x800x24", "-ac"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(("xvfb", xvfb, signal.SIGTERM))
            time.sleep(0.8)
            subprocess.run(["xsetroot", "-solid", "#ECEBE6"], env=_env(), check=False)

            ob = subprocess.Popen(["openbox"], env=_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(("openbox", ob, signal.SIGTERM))
            time.sleep(0.5)

            comp = subprocess.Popen(["xcompmgr", "-n"], env=_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(("xcompmgr", comp, signal.SIGTERM))
            time.sleep(0.5)

            # 2. Start live prompt4me daemon (Qwen3 0.6B + real OS watchers)
            print("[desk-demo] Starting prompt4me daemon (Qwen3 0.6B + OS watchers)…", flush=True)
            daemon_code = f"""
from pathlib import Path
import uvicorn
from prompt4me.config import Settings
from prompt4me.server import create_app

class DemoDeskSettings(Settings):
    @property
    def db_path(self) -> Path:
        return Path({str(db_path)!r})

cfg = DemoDeskSettings(
    home_dir=Path.home() / ".prompt4me",
    daemon_host="127.0.0.1",
    daemon_port={PORT},
    llama_host="127.0.0.1",
    llama_port={LLAMA_PORT},
    default_model_id="qwen3-0.6b",
    threads=4,
    context_size=2048,
)
app = create_app(cfg, start_engine=True)
uvicorn.run(app, host="127.0.0.1", port={PORT}, log_level="warning")
"""
            d_env = _env()
            d_env["PROMPT4ME_DESKTOP_WATCHERS"] = "1"
            d_env["PROMPT4ME_ANTIGRAVITY_TRANSCRIPT"] = str(transcript_path)
            daemon = subprocess.Popen([sys.executable, "-c", daemon_code], env=d_env)
            procs.append(("daemon", daemon, signal.SIGTERM))

            ready = False
            for _ in range(90):
                try:
                    r = httpx.get(f"{BASE_URL}/api/v1/health", timeout=1.0)
                    if r.status_code == 200 and r.json()["engine"]["status"] == "ok":
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            if not ready:
                raise RuntimeError("Daemon failed to become ready")

            # 3. Launch REAL Electron always-on-top floating pill with software GL + clean ARGB visuals
            print("[desk-demo] Launching REAL Electron always-on-top floating pill…", flush=True)
            e_env = _env()
            e_env["PROMPT4ME_DAEMON_URL"] = BASE_URL
            e_env["PROMPT4ME_SOFTWARE_GL"] = "1"
            electron_bin = REPO_ROOT / "desktop" / "node_modules" / "electron" / "dist" / "electron"
            electron = subprocess.Popen(
                [
                    str(electron_bin),
                    "--no-sandbox",
                    "--disable-gpu",
                    "--enable-transparent-visuals",
                    str(REPO_ROOT / "desktop"),
                ],
                env=e_env,
                stdout=subprocess.DEVNULL,
                stderr=open(tmp_path / "electron_demo.log", "w"),
            )
            procs.append(("electron", electron, signal.SIGTERM))
            time.sleep(3.0)

            # 4. Start full-desktop ffmpeg x11grab screencast
            print("[desk-demo] Starting ffmpeg x11grab recording…", flush=True)
            ff = subprocess.Popen(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "x11grab", "-video_size", "1280x800", "-framerate", "25", "-i", DISPLAY,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "22",
                    "-movflags", "+faststart", str(MP4_OUT),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            procs.append(("ffmpeg", ff, signal.SIGINT))
            time.sleep(1.0)

            # === SCENE 1: Antigravity Desktop (invisible idle -> bar pops above prompt -> real Tab autofill -> dissolve) ===
            print("[desk-demo] Scene 1: Antigravity Desktop + transcript.jsonl watcher", flush=True)
            c1 = _spawn_chrome_app(ag_html, tmp_path / "chrome_ag")
            procs.append(("chrome_ag", c1, signal.SIGTERM))
            wid_ag = _wait_for_window("Antigravity")
            _focus_window(wid_ag)
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            # 1.0s calm view with NO idle dock before the prediction is ready!
            time.sleep(1.0)

            prev_ts = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]
            with transcript_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"role": "user", "content": "Make the local prediction daemon resilient if llama-server restarts."}) + "\n")
                fh.write(json.dumps({"role": "assistant", "content": "I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for the local daemon. All settings can live in config.yaml. Ready for the next step."}) + "\n")
            st1 = _wait_for_new_prediction(prev_ts)
            print("  [AG T2]", st1["last_prediction"]["primary"], flush=True)
            time.sleep(1.4)
            _raise_pill()
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(0.35)
            _screenshot("desktop_01_antigravity.png")
            # Real OS Tab key triggers Electron globalShortcut.register("Tab") -> autofills Antigravity textarea!
            _focus_window(wid_ag)
            subprocess.run(["xdotool", "mousemove", "400", "645", "click", "1"], env=_env(), capture_output=True)
            time.sleep(0.15)
            subprocess.run(["xdotool", "key", "Tab"], env=_env(), capture_output=True)
            time.sleep(0.35)
            _raise_pill()
            # Hold 2.3s so video captures "✓ Filled · edit freely [Undo]" micro-capsule AND dissolve back to calm!
            time.sleep(2.3)
            _kill_proc(c1)

            # === SCENE 2: Real Google Chrome ChatGPT (ZERO extension -> 1-click autofill) ===
            print("[desk-demo] Scene 2: Real Chrome ChatGPT (ZERO browser extension)", flush=True)
            c2 = _spawn_chrome_app(gpt_html, tmp_path / "chrome_gpt")
            procs.append(("chrome_gpt", c2, signal.SIGTERM))
            wid_gpt = _wait_for_window("ChatGPT")
            _focus_window(wid_gpt)
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(0.8)

            prev_ts = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]
            _set_clipboard("Qwen3.5 0.8B (507 MB) gives the sharpest persona fidelity at ~41 tok/s on CPU, while SmolLM2 360M (258 MB) fits in ~420 MB RAM for older phones. Want me to draft a 4-page architecture RFC comparing both models before we run a local benchmark?")
            st2 = _wait_for_new_prediction(prev_ts)
            print("  [Chrome ChatGPT]", st2["last_prediction"]["primary"], flush=True)
            time.sleep(1.4)
            _raise_pill()
            time.sleep(0.25)
            # Perform real 1-click autofill directly on Row 1 primary text above ChatGPT's textarea!
            anchor2 = st2.get("anchor") or {"x": 300, "y": 580, "width": 680}
            cx2 = int(anchor2["x"] + anchor2["width"] // 2 - 90)
            cy2 = int(anchor2["y"] - 62)
            subprocess.run(["xdotool", "mousemove", str(cx2), str(cy2)], env=_env(), capture_output=True)
            time.sleep(0.35)
            subprocess.run(["xdotool", "click", "1"], env=_env(), capture_output=True)
            time.sleep(0.55)
            _raise_pill()
            _screenshot("desktop_02_chrome_no_ext.png")
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(2.0)
            _kill_proc(c2)

            # === SCENE 3: Real xterm Terminal (tmux + bash + dark smoked obsidian strip, Ctrl⇧Space) ===
            print("[desk-demo] Scene 3: Real xterm Terminal + tmux watcher + live typing", flush=True)
            tmux_sess = "p4m_demo_term"
            subprocess.run(["tmux", "kill-session", "-t", tmux_sess], capture_output=True)
            xt = subprocess.Popen(
                [
                    "xterm",
                    "-title", "antigravity@devbox — xterm",
                    "-fa", "DejaVu Sans Mono",
                    "-fs", "12",
                    "-bg", "#141517",
                    "-fg", "#e4e4e7",
                    "-geometry", "100x26+140+56",
                    "-e", f"bash -lc 'tmux new-session -A -s {tmux_sess}'",
                ],
                env=_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(("xterm", xt, signal.SIGTERM))
            wid_xt = _wait_for_window("antigravity@devbox")
            _focus_window(wid_xt)
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(1.0)

            prev_ts = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "20", f"source {REPO_ROOT}/scripts/shell/prompt4me.bash && clear && pytest -v tests/test_context.py"], env=_env())
            subprocess.run(["xdotool", "key", "Return"], env=_env())
            time.sleep(1.6)
            # Wait strictly for a fresh terminal-surface prediction (not the prior ChatGPT one)
            deadline = time.monotonic() + 18.0
            st3 = None
            while time.monotonic() < deadline:
                cur = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()
                lp = cur.get("last_prediction")
                if cur["last_prediction_at"] > prev_ts and lp and lp.get("surface") == "terminal":
                    st3 = cur
                    break
                time.sleep(0.25)
            if st3 is None:
                httpx.post(f"{BASE_URL}/api/v1/desktop/capture", timeout=20.0)
                st3 = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()
            print("  [Terminal xterm predicted]", st3["last_prediction"]["primary"], flush=True)
            time.sleep(1.2)
            _raise_pill()
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(0.35)
            _screenshot("desktop_03_xterm_terminal.png")
            acc3 = httpx.post(f"{BASE_URL}/api/v1/desktop/accept", json={"choice": "primary"}, timeout=10.0).json()
            print("  [Terminal xterm injected ]", acc3.get("text", ""), flush=True)
            time.sleep(0.25)
            _raise_pill()
            time.sleep(2.0)
            subprocess.run(["tmux", "kill-session", "-t", tmux_sess], capture_output=True)
            _kill_proc(xt)

            # === SCENE 4: Real Native GUI App (Tkinter "Slack — #engineering") + Maya Persona ===
            print("[desk-demo] Scene 4: Native Tkinter Slack GUI + Maya persona shift", flush=True)
            tk_code = """
import tkinter as tk
root = tk.Tk()
root.title("Slack — #engineering")
root.geometry("980x560+150+90")
root.configure(bg="#ffffff")

hdr = tk.Frame(root, bg="#f5f4ef", height=48)
hdr.pack(fill="x")
tk.Label(hdr, text="#engineering  ·  Native Desktop GUI App (Tkinter)", bg="#f5f4ef", fg="#141413", font=("Inter", 13, "bold")).pack(side="left", padx=24, pady=13)

body = tk.Frame(root, bg="#ffffff")
body.pack(fill="both", expand=True, padx=32, pady=22)
tk.Label(body, text="Alex  17:38", bg="#ffffff", fg="#7c7a72", font=("Inter", 10, "bold"), anchor="w").pack(fill="x")
msg = "I merged the new local daemon retry loop with a 3s timeout, SQLite WAL journaling, and a background watcher thread. Let me know if anything looks risky before we cut a release."
tk.Label(body, text=msg, bg="#f6f5f1", fg="#1f1f1d", font=("Inter", 12), wraplength=860, justify="left", anchor="w", padx=18, pady=15).pack(fill="x", pady=(6, 16))

dock = tk.Frame(body, bg="#ffffff")
dock.pack(side="bottom", fill="x", pady=(0, 14))
tk.Label(dock, text="Reply to #engineering", bg="#ffffff", fg="#7c7a72", font=("Inter", 10), anchor="w").pack(fill="x", pady=(0, 6))
txt = tk.Text(dock, height=2, font=("Inter", 12), bd=0, relief="flat", bg="#fafaf7", fg="#141413", insertbackground="#141413", highlightthickness=1, highlightbackground="#d9d8d1", highlightcolor="#9c9a92", padx=12, pady=10)
txt.pack(fill="x")
txt.focus_force()
root.mainloop()
"""
            tk_proc = subprocess.Popen([sys.executable, "-c", tk_code], env=_env())
            procs.append(("tk_slack", tk_proc, signal.SIGTERM))
            wid_tk = _wait_for_window("Slack")
            _focus_window(wid_tk)
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(0.9)

            httpx.post(f"{BASE_URL}/api/v1/profile/select", json={"profile_id": "maya-reviewer"}, timeout=5.0)
            prev_ts = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()["last_prediction_at"]
            _set_clipboard("I merged the new local daemon retry loop with a 3s timeout, SQLite WAL journaling, and a background watcher thread. Let me know if anything looks risky before we cut a release.")
            deadline = time.monotonic() + 18.0
            st4 = None
            while time.monotonic() < deadline:
                cur = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json()
                lp = cur.get("last_prediction")
                if cur["last_prediction_at"] > prev_ts and lp and lp.get("profile_id") == "maya-reviewer":
                    st4 = cur
                    break
                time.sleep(0.25)
            if st4 is None:
                st4 = _wait_for_new_prediction(prev_ts)
            print("  [Slack Native / Maya]", st4["last_prediction"]["primary"], flush=True)
            time.sleep(1.4)
            _raise_pill()
            subprocess.run(["xdotool", "mousemove", "20", "20"], env=_env(), capture_output=True)
            time.sleep(0.45)
            _screenshot("desktop_04_native_slack_gui.png")
            # Demonstrate Alt+Down / Alt+Up keyboard cycling across alternates, then real Tab autofill!
            _focus_window(wid_tk)
            subprocess.run(["xdotool", "mousemove", "400", "606", "click", "1"], env=_env(), capture_output=True)
            time.sleep(0.15)
            subprocess.run(["xdotool", "key", "--clearmodifiers", "Alt_L+Down"], env=_env(), capture_output=True)
            time.sleep(0.85)
            subprocess.run(["xdotool", "key", "--clearmodifiers", "Alt_L+Up"], env=_env(), capture_output=True)
            subprocess.run(["xdotool", "keyup", "Alt_L", "Alt_R"], env=_env(), capture_output=True)
            time.sleep(0.45)
            pre_inj = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json().get("last_injection")
            subprocess.run(["xdotool", "key", "--clearmodifiers", "Tab"], env=_env(), capture_output=True)
            time.sleep(0.55)
            post_inj = httpx.get(f"{BASE_URL}/api/v1/desktop/status", timeout=2.0).json().get("last_injection")
            if not post_inj or post_inj == pre_inj:
                print("  [Slack Native] Tab hotkey did not fire after Alt cycle; triggering debug check", flush=True)
                elog = (tmp_path / "electron_demo.log").read_text(encoding="utf-8", errors="replace").strip()
                if elog:
                    print("  [electron.log]", elog[-500:], flush=True)
            else:
                print(
                    "  [Slack Native injected]",
                    f"{post_inj.get('target_label', '')} via {post_inj.get('method', '')} ({post_inj.get('inject_ms', 0)}ms)",
                    flush=True,
                )
            _raise_pill()
            time.sleep(1.8)
            _kill_proc(tk_proc)

            # Stop ffmpeg cleanly with SIGINT to finalize MP4 moov atom
            print("[desk-demo] Finalizing MP4 recording…", flush=True)
            _kill_proc(ff, "ffmpeg", sig=signal.SIGINT)
            size_mb = MP4_OUT.stat().st_size / (1024 * 1024) if MP4_OUT.exists() else 0.0
            print(f"[desk-demo] Saved {MP4_OUT} ({size_mb:.2f} MB)", flush=True)
            return 0 if size_mb > 0.1 else 1
        finally:
            for name, proc, sig in reversed(procs):
                _kill_proc(proc, name, sig=sig)


if __name__ == "__main__":
    raise SystemExit(main())
