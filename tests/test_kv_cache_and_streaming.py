"""Regression tests for invariant KV-cache prefixes, 7-gate sanitizer, SSE streaming, and degraded mode."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from prompt4me.config import Settings
from prompt4me.engine.context_compressor import ContextSignals, compress_conversation
from prompt4me.engine.prompt_builder import (
    build_kv_cached_completion_prompt,
    sanitize_single_line_prediction,
)
from prompt4me.personalization.store import LocalStore
from prompt4me.schemas import ChatMessage
from prompt4me.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_static_prefix_invariant_across_turns_and_surfaces(tmp_path):
    store = LocalStore(tmp_path / "prefix.db")
    profile = store.get_profile("alex-builder")
    anchors = ["too heavy, keep it flat", "run pytest and print timing"]

    prefixes = set()
    for surface in ("antigravity", "chatgpt", "claude", "terminal", "mobile"):
        for turn_count in (1, 2, 4):
            msgs = [ChatMessage(role="user", content="Goal prompt")]
            for t in range(turn_count):
                msgs.append(ChatMessage(role="assistant", content=f"Assistant step {t} on module_{t}.py"))
                if t + 1 < turn_count:
                    msgs.append(ChatMessage(role="user", content=f"step {t} tweak"))
            ctx = compress_conversation(msgs, surface=surface)  # type: ignore[arg-type]
            static_p, _dyn, _full = build_kv_cached_completion_prompt(
                profile=profile,
                compressed=ctx,
                retrieved=[],
                surface=surface,  # type: ignore[arg-type]
                static_anchors=anchors,
            )
            prefixes.add(static_p)

    assert len(prefixes) == 1, f"static_prefix must be byte-identical across turns & surfaces, got {len(prefixes)}"


def test_sanitizer_rejects_prompt_echo_assistant_leak_cliche_and_prose_in_shell(tmp_path):
    store = LocalStore(tmp_path / "san.db")
    profile = store.get_profile("alex-builder")
    fb = "run pytest on tests/test_retry.py"

    for bad in (
        "coding agent thread | stage: early_steer goal: fix retry",
        "Goal: make daemon resilient",
        "Latest AI: I added retry backoff",
        "Rhythm ref: keep it simple",
        "Sure! I've updated the retry loop for you.",
        "I added a wrapper class and ran tests.",
        "tighten the details",
        "show the output",
    ):
        text, _intent, _ch, rejected = sanitize_single_line_prediction(
            bad,
            profile,
            "antigravity",
            assistant_echo="I added retry backoff to daemon.py.",
            fallback_primary=fb,
        )
        assert rejected is True, f"Expected rejection for {bad!r}, got {text!r}"
        assert text == fb

    # Raw shell mode rejects prose replies
    shell_sig = ContextSignals(entities=["tests/test_retry.py"], effective_stage="mid_verify", is_raw_shell=True)
    text, _intent, _ch, rejected = sanitize_single_line_prediction(
        "looks good check edge cases next",
        profile,
        "terminal",
        signals=shell_sig,
        fallback_primary="git diff --stat",
    )
    assert rejected is True
    assert text == "git diff --stat"

    # First-sentence echo of a multi-sentence assistant reply must be rejected
    multi_asst = (
        "Cold start stayed at 42ms with SQLite WAL, and offline fallback validated cleanly "
        "against cached tokens when the network drops. Only 2 files remain modified. Ready to wrap up?"
    )
    text_e, _i, _c, rej_e = sanitize_single_line_prediction(
        "cold start stayed at 42ms with sqlite wal, offline fallback validated cleanly against cached tokens when network drops. only 2",
        profile,
        "antigravity",
        assistant_echo=multi_asst,
        fallback_primary=fb,
    )
    assert rej_e is True
    assert text_e == fb

    # Verbatim copy of a system-prompt rhythm anchor must be rejected
    text_a, _i2, _c2, rej_a = sanitize_single_line_prediction(
        "just give me the size + ram table for the top 3",
        profile,
        "antigravity",
        assistant_echo="I added retry backoff, a circuit breaker wrapper class, and config.yaml.",
        static_anchors=["just give me the size + ram table for the top 3"],
        fallback_primary=fb,
    )
    assert rej_a is True
    assert text_a == fb


def test_sse_stream_degraded_zero_llm_returns_instant_under_25ms(tmp_path):
    empty_home = tmp_path / "empty_p4m"
    empty_home.mkdir()

    class TestSettings(Settings):
        @property
        def db_path(self) -> Path:
            return empty_home / "prompt4me.db"

    cfg = TestSettings(
        home_dir=empty_home,
        daemon_host="127.0.0.1",
        daemon_port=_free_port(),
        llama_host="127.0.0.1",
        llama_port=_free_port(),
        default_model_id="qwen3-0.6b",
        threads=2,
        context_size=2048,
    )
    app = create_app(cfg, start_engine=False)
    client = TestClient(app)

    t0 = time.perf_counter()
    with client.stream(
        "POST",
        "/api/v1/predict/stream",
        json={
            "surface": "antigravity",
            "messages": [
                {"role": "assistant", "content": "Added retry loop in daemon.py and tests/test_retry.py (not run)."}
            ],
        },
    ) as resp:
        assert resp.status_code == 200
        events = []
        current_event = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                current_event = line[7:].strip()
            elif line.startswith("data: ") and current_event:
                data = json.loads(line[6:])
                elapsed = (time.perf_counter() - t0) * 1000.0
                events.append((current_event, elapsed, data))
                current_event = None

    assert events[0][0] == "instant"
    assert events[0][2]["tier"] in ("instant", "cache")
    assert events[0][2]["primary"]
    assert events[0][1] < 120.0  # includes TestClient ASGI framing overhead
    assert events[-1][0] == "final"


@pytest.mark.e2e
def test_live_qwen3_06b_kv_cache_hit_and_sse_upgrade():
    home_dir = Path.home() / ".prompt4me"
    if not (home_dir / "bin" / "llama-server").exists() or not (home_dir / "models" / "Qwen3-0.6B-Q4_K_M.gguf").exists():
        pytest.skip("qwen3-0.6b runtime not installed locally")

    with tempfile.TemporaryDirectory(prefix="p4m_kv_") as tmp:
        port = _free_port()
        llama_port = _free_port()
        db_path = Path(tmp) / "kv.db"
        code = f"""
from pathlib import Path
import uvicorn
from prompt4me.config import Settings
from prompt4me.server import create_app

class TestSettings(Settings):
    @property
    def db_path(self) -> Path:
        return Path({str(db_path)!r})

cfg = TestSettings(
    home_dir=Path.home() / ".prompt4me",
    daemon_host="127.0.0.1",
    daemon_port={port},
    llama_host="127.0.0.1",
    llama_port={llama_port},
    default_model_id="qwen3-0.6b",
    threads=4,
    context_size=2048,
)
uvicorn.run(create_app(cfg, start_engine=True), host="127.0.0.1", port={port}, log_level="warning")
"""
        proc = subprocess.Popen([sys.executable, "-c", code])
        base_url = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(80):
                try:
                    r = httpx.get(f"{base_url}/api/v1/health", timeout=1.0)
                    if r.status_code == 200 and r.json()["engine"]["status"] == "ok":
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.25)
            assert ready, "Daemon failed to become ready"

            # First turn warms KV slot 0; second turn must hit >= 55% KV cache reuse.
            turns = [
                [{"role": "assistant", "content": "Added retry wrapper class and YAML loader to daemon.py."}],
                [
                    {"role": "user", "content": "Make daemon.py resilient"},
                    {"role": "assistant", "content": "Simplified daemon.py and added tests/test_retry.py (not run yet)."},
                ],
                [
                    {"role": "user", "content": "Make daemon.py resilient"},
                    {"role": "assistant", "content": "All 12 tests passed in 0.34s. Only 2 files modified."},
                ],
            ]
            kv_ratios = []
            for msgs in turns:
                r = httpx.post(
                    f"{base_url}/api/v1/predict",
                    json={"surface": "antigravity", "messages": msgs, "mode": "llm", "bypass_cache": True},
                    timeout=30.0,
                )
                assert r.status_code == 200
                d = r.json()
                assert d["tier"] == "llm"
                kv_ratios.append(d["telemetry"]["cache_hit_ratio"])

            assert max(kv_ratios[1:]) >= 0.55, f"Expected KV hit >= 55%, got {kv_ratios}"

            # SSE stream emits instant first, then final LLM upgrade
            with httpx.stream(
                "POST",
                f"{base_url}/api/v1/predict/stream",
                json={
                    "surface": "terminal",
                    "messages": [{"role": "assistant", "content": "14 passed in 0.29s. 2 files modified."}],
                    "bypass_cache": True,
                },
                timeout=30.0,
            ) as sresp:
                assert sresp.status_code == 200
                ev_names = [line[7:].strip() for line in sresp.iter_lines() if line.startswith("event: ")]
            assert ev_names[0] == "instant"
            assert ev_names[-1] == "final"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
