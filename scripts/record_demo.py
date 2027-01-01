#!/usr/bin/env python3
"""Record a verified HD demo video of prompt4me running real local llama.cpp inference."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import av
import httpx
from playwright.sync_api import sync_playwright

ARTIFACT_DIR = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "fb226239-8085-476b-9167-4a903ce45930"
)
PORT = 47831
LLAMA_PORT = 47832
BASE_URL = f"http://127.0.0.1:{PORT}"


def start_daemon(db_path: Path) -> subprocess.Popen:
    code = f"""
from pathlib import Path
import uvicorn
from prompt4me.config import Settings
from prompt4me.server import create_app

class DemoSettings(Settings):
    @property
    def db_path(self) -> Path:
        return Path({str(db_path)!r})

cfg = DemoSettings(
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
    env = os.environ.copy()
    proc = subprocess.Popen([sys.executable, "-c", code], env=env)
    for _ in range(90):
        try:
            r = httpx.get(f"{BASE_URL}/api/v1/health", timeout=1.0)
            if r.status_code == 200 and r.json()["engine"]["status"] == "ok":
                return proc
        except Exception:
            pass
        time.sleep(0.25)
    proc.terminate()
    raise RuntimeError("Demo daemon failed to start")


def wait_for_prediction(page, timeout_ms: int = 25000) -> str:
    page.wait_for_function(
        """() => {
            const p = document.querySelector('.p4m-pill');
            const t = document.querySelector('.p4m-pill-text');
            return p && (p.dataset.state === 'ready' || p.dataset.state === 'refined') && t && t.textContent.trim().length > 3 && !t.textContent.includes('Predicting') && !t.textContent.includes('Drafting');
        }""",
        timeout=timeout_ms,
    )
    # Give Tier-1 KV-warm streaming LLM a beat to upgrade instant prediction so telemetry shows KV hit %
    page.wait_for_timeout(900)
    return (page.locator(".p4m-pill-text").text_content() or "").strip()


def transcode_webm_to_mp4(src_webm: Path, dst_mp4: Path) -> None:
    """Resample Playwright VFR .webm to constant 25fps H.264 yuv420p .mp4 using PyAV."""
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    fps_int = 25
    dt = 1.0 / fps_int

    in_container = av.open(str(src_webm))
    in_stream = in_container.streams.video[0]
    width = in_stream.codec_context.width
    height = in_stream.codec_context.height
    width -= width % 2
    height -= height % 2

    out_container = av.open(str(dst_mp4), mode="w", options={"movflags": "+faststart"})
    out_stream = out_container.add_stream("libx264", rate=fps_int)
    out_stream.width = width
    out_stream.height = height
    out_stream.pix_fmt = "yuv420p"
    out_stream.options = {"preset": "veryfast", "crf": "24"}

    out_idx = 0
    prev_img = None
    first_t = None

    def emit(img) -> None:
        nonlocal out_idx
        vf = av.VideoFrame.from_image(img).reformat(width=width, height=height, format="yuv420p")
        vf.pts = out_idx
        out_idx += 1
        for packet in out_stream.encode(vf):
            out_container.mux(packet)

    for frame in in_container.decode(video=0):
        raw_t = float(frame.pts * frame.time_base) if frame.pts is not None else (out_idx * dt)
        if first_t is None:
            first_t = raw_t
        t_sec = max(0.0, raw_t - first_t)
        img = frame.to_image()
        if prev_img is None:
            emit(img)
        else:
            # Fill CFR ticks up to t_sec using the previous frame to preserve real-time pacing.
            while (out_idx * dt) < t_sec:
                emit(prev_img)
        prev_img = img

    if prev_img is not None:
        for _ in range(12):
            emit(prev_img)

    for packet in out_stream.encode():
        out_container.mux(packet)

    out_container.close()
    in_container.close()
    duration_s = out_idx / float(fps_int)
    size_mb = dst_mp4.stat().st_size / (1024 * 1024)
    print(f"[demo] Transcoded {out_idx} frames ({duration_s:.1f}s @ {fps_int}fps) -> {dst_mp4} ({size_mb:.2f} MB)", flush=True)


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="p4m_demo_") as tmp:
        tmp_path = Path(tmp)
        video_dir = tmp_path / "video"
        video_dir.mkdir()
        db_path = tmp_path / "demo.db"

        print("[demo] Starting live prompt4me daemon with Qwen3 0.6B…", flush=True)
        proc = start_daemon(db_path)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    record_video_dir=str(video_dir),
                    record_video_size={"width": 1280, "height": 800},
                )
                page = context.new_page()
                page.on("pageerror", lambda err: console_errors.append(f"PAGEERROR: {err}"))
                page.on(
                    "console",
                    lambda msg: console_errors.append(f"CONSOLE_{msg.type}: {msg.text}")
                    if msg.type == "error"
                    else None,
                )

                # --- Scene 1: Antigravity Surface + Multi-Turn Progression (T2 -> T3 -> T4) ---
                print("[demo] Scene 1: Antigravity Surface + Prompt #2 -> #3 -> #4", flush=True)
                page.goto(BASE_URL, wait_until="networkidle")
                pred_t2 = wait_for_prediction(page)
                print(f"  Prompt #2 (Steer): {pred_t2}", flush=True)
                # Open Inspector so Speed Waterfall + KV hit % are showcased clearly
                page.locator("#toggleInspectorBtn").click()
                page.wait_for_timeout(1400)
                page.screenshot(path=str(ARTIFACT_DIR / "01_antigravity_prediction.png"))

                # Press Tab inside empty composer (never auto-sends!), add quick tweak, send -> Turn #3
                page.locator("#promptInput").click()
                page.wait_for_timeout(400)
                page.keyboard.press("Tab")
                page.wait_for_timeout(700)
                page.keyboard.type(" + zero deps", delay=55)
                page.wait_for_timeout(500)
                page.keyboard.press("Enter")
                page.wait_for_timeout(600)
                pred_t3 = wait_for_prediction(page)
                print(f"  Prompt #3 (Verify): {pred_t3}", flush=True)
                page.wait_for_timeout(1600)

                # Accept Turn #3 -> Turn #4 (Ship)
                page.locator("#promptInput").click()
                page.keyboard.press("Tab")
                page.wait_for_timeout(600)
                page.keyboard.press("Enter")
                page.wait_for_timeout(600)
                pred_t4 = wait_for_prediction(page)
                print(f"  Prompt #4 (Ship): {pred_t4}", flush=True)
                page.wait_for_timeout(1400)

                # Open Deep 8-Turn Auth Migration thread to showcase rolling context compression
                page.locator("#threadList button").nth(3).click()
                page.wait_for_timeout(400)
                pred_t5 = wait_for_prediction(page)
                print(f"  8-Turn Auth (Prompt #5): {pred_t5}", flush=True)
                page.wait_for_timeout(1800)
                page.screenshot(path=str(ARTIFACT_DIR / "01b_multiturn_context.png"))

                # --- Scene 2: Master-Detail Style DNA Studio (Local Agents + Web Chat Sync + Style Extractor) ---
                print("[demo] Scene 2: Style Studio (Local Agents + Web Chat Sync + Style Extractor + Import)", flush=True)
                page.locator("#openStudioBtn").click()
                page.wait_for_timeout(1000)
                page.screenshot(path=str(ARTIFACT_DIR / "05_harvest_web_sync.png"))

                page.locator("#tabBtnWebsync").click()
                page.wait_for_timeout(1000)

                page.locator("#tabBtnDna").click()
                page.wait_for_timeout(600)
                page.locator("#loadSampleDnaBtn").click()
                page.wait_for_timeout(900)
                page.screenshot(path=str(ARTIFACT_DIR / "02_style_dna_studio.png"))
                page.locator("#applyDnaBtn").click()
                page.wait_for_timeout(1200)

                # Briefly flash Import Local History tab
                page.locator("#tabBtnImport").click()
                page.wait_for_timeout(700)
                page.locator("#loadSampleHistoryBtn").click()
                page.wait_for_timeout(600)
                page.locator("#runImportBtn").click()
                page.wait_for_timeout(1200)
                page.locator("#closeStudioBtn").click()
                page.wait_for_timeout(600)

                # Switch to Maya · Staff Reviewer to show dramatic voice shift on same thread
                print("[demo] Scene 3: Persona shift -> Maya · Staff Reviewer", flush=True)
                page.locator("#threadList button").first.click()
                wait_for_prediction(page)
                page.locator("#profileSelect").select_option("maya-reviewer")
                page.wait_for_timeout(400)
                pred_maya = wait_for_prediction(page)
                print(f"  Maya prediction: {pred_maya}", flush=True)
                page.wait_for_timeout(1800)
                page.screenshot(path=str(ARTIFACT_DIR / "03_persona_shift.png"))

                # --- Scene 4: Multi-Surface Switch + Ultra-Light Mobile Model ---
                print("[demo] Scene 4: ChatGPT, Terminal, and Mobile (SmolLM2 360M)", flush=True)
                page.locator("#surfaceBtnChatgpt").click()
                page.wait_for_timeout(400)
                wait_for_prediction(page)
                page.wait_for_timeout(1200)

                page.locator("#surfaceBtnTerminal").click()
                page.locator("#threadList button").nth(2).click()
                pred_term = wait_for_prediction(page)
                print(f"  Terminal prediction: {pred_term}", flush=True)
                page.wait_for_timeout(1400)

                # Collapse inspector for clean mobile preview shot
                page.locator("#closeInspectorBtn").click()
                # Hot-swap to SmolLM2 360M (258 MB) & switch to Mobile surface
                page.locator("#modelSelect").select_option("smollm2-360m")
                page.wait_for_function(
                    """() => document.getElementById('engineStatusText').textContent.includes('SmolLM2')""",
                    timeout=30000,
                )
                page.locator("#surfaceBtnMobile").click()
                pred_mobile = wait_for_prediction(page)
                print(f"  Mobile SmolLM2 prediction: {pred_mobile}", flush=True)
                page.wait_for_timeout(1600)
                page.screenshot(path=str(ARTIFACT_DIR / "04_surfaces_mobile.png"))

                # Tap pill on mobile to pre-fill
                page.locator(".p4m-pill-primary").click()
                page.wait_for_timeout(1200)

                video_path = Path(page.video.path())
                context.close()
                browser.close()

            dst_mp4 = ARTIFACT_DIR / "prompt4me_demo.mp4"
            transcode_webm_to_mp4(video_path, dst_mp4)
            print(f"[demo] Console errors: {len(console_errors)}", flush=True)
            for e in console_errors:
                print("  !", e, flush=True)
            return 0 if not console_errors else 1
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
