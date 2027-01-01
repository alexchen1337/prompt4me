"""End-to-end API tests against a live prompt4me daemon and real local llama-server."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest


@pytest.fixture(scope="module")
def live_daemon():
    with tempfile.TemporaryDirectory(prefix="p4m_test_") as tmp:
        env = os.environ.copy()
        env["PROMPT4ME_HOME"] = str(Path.home() / ".prompt4me")
        # Isolate test SQLite DB by copying? We use a temp port and override DB? Use custom wrapper script.
        db_path = Path(tmp) / "test.db"
        port = 47841
        llama_port = 47842
        code = f"""
from pathlib import Path
import uvicorn
from prompt4me.config import Settings
from prompt4me.server import create_app

cfg = Settings(
    home_dir=Path.home() / ".prompt4me",
    daemon_host="127.0.0.1",
    daemon_port={port},
    llama_host="127.0.0.1",
    llama_port={llama_port},
    default_model_id="qwen3-0.6b",
    threads=4,
    context_size=2048,
)
# Override db_path cleanly via subclass
class TestSettings(Settings):
    @property
    def db_path(self) -> Path:
        return Path({str(db_path)!r})

tcfg = TestSettings(**cfg.__dict__)
app = create_app(tcfg, start_engine=True)
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""
        proc = subprocess.Popen([sys.executable, "-c", code], env=env)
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
            assert ready, "Live prompt4me daemon failed to become ready"
            yield base_url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_predict_and_persona_shift(live_daemon: str):
    msgs = [
        {
            "role": "assistant",
            "content": "I added retry backoff, a circuit breaker class, and a YAML config loader for the local daemon.",
        }
    ]

    r_alex = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": msgs, "profile_id": "alex-builder"},
        timeout=30.0,
    )
    assert r_alex.status_code == 200
    alex = r_alex.json()
    assert alex["primary"]
    assert "<think>" not in alex["primary"].lower()
    assert len(alex["alternates"]) == 2
    assert alex["telemetry"]["local_only"] is True
    assert alex["telemetry"]["latency_ms"] > 0

    r_maya = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": msgs, "profile_id": "maya-reviewer"},
        timeout=30.0,
    )
    assert r_maya.status_code == 200
    maya = r_maya.json()
    assert maya["primary"]
    assert "<think>" not in maya["primary"].lower()
    assert maya["primary"].lower() != alex["primary"].lower()


def test_dna_import_and_history_import_endpoints(live_daemon: str):
    meta = httpx.get(f"{live_daemon}/api/v1/meta-prompt", timeout=10.0).json()
    r_dna = httpx.post(
        f"{live_daemon}/api/v1/profile/import-dna",
        json={"raw_text": meta["sample_output"], "activate": True},
        timeout=10.0,
    )
    assert r_dna.status_code == 200
    assert r_dna.json()["examples_imported"] == 6

    r_hist = httpx.post(
        f"{live_daemon}/api/v1/profile/import-history",
        json={
            "filename": "transcript.jsonl",
            "content": meta["sample_antigravity_transcript"],
            "create_new_profile": False,
        },
        timeout=10.0,
    )
    assert r_hist.status_code == 200
    assert r_hist.json()["secondary_pairs_extracted"] == 5
    assert r_hist.json()["opening_prompts_skipped"] == 1


def test_adapters_and_terminal_ingest(live_daemon: str):
    r_ad = httpx.get(f"{live_daemon}/api/v1/adapters", timeout=10.0)
    assert r_ad.status_code == 200
    ids = {a["id"] for a in r_ad.json()["adapters"]}
    assert {"web-overlay", "antigravity-transcript", "clipboard-bridge", "terminal-cli", "native-desktop-pill"}.issubset(ids)

    r_clip = httpx.post(
        f"{live_daemon}/api/v1/adapters/clipboard/ingest",
        json={"text": "18 passed in 0.64s. 3 files modified.", "surface": "terminal"},
        timeout=30.0,
    )
    assert r_clip.status_code == 200
    assert r_clip.json()["primary"]
    assert "<think>" not in r_clip.json()["primary"].lower()


def test_model_list_and_static_ui(live_daemon: str):
    r_models = httpx.get(f"{live_daemon}/api/v1/models", timeout=10.0)
    assert r_models.status_code == 200
    installed = {m["id"] for m in r_models.json()["models"] if m["installed"]}
    assert "qwen3-0.6b" in installed
    assert "smollm2-360m" in installed

    r_ui = httpx.get(f"{live_daemon}/", timeout=10.0)
    assert r_ui.status_code == 200
    assert "prompt4me" in r_ui.text


def test_multiturn_progression_and_long_thread_budget(live_daemon: str):
    # Turn 2 -> Turn 3 -> Turn 4 progression in one evolving thread
    msgs = [
        {"role": "user", "content": "Make the local prediction daemon resilient if llama-server restarts."},
        {"role": "assistant", "content": "I added retry backoff, a circuit breaker wrapper class, and a YAML config loader."},
    ]
    r2 = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": msgs, "profile_id": "alex-builder"},
        timeout=30.0,
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["context"]["next_turn_number"] == 2
    assert d2["context"]["turn_stage"] == "early_steer"

    msgs.extend([
        {"role": "user", "content": d2["primary"]},
        {"role": "assistant", "content": "Simplified llama_server.py and added 4 unit tests in tests/test_daemon.py (not run yet)."},
    ])
    r3 = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": msgs, "profile_id": "alex-builder"},
        timeout=30.0,
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["context"]["next_turn_number"] == 3
    assert d3["context"]["turn_stage"] == "mid_verify"
    assert d3["primary"].lower() != d2["primary"].lower()

    msgs.extend([
        {"role": "user", "content": d3["primary"]},
        {"role": "assistant", "content": "All 14 tests passed in 0.52s. Only 2 files modified; ready to inspect diff or ship."},
    ])
    r4 = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": msgs, "profile_id": "alex-builder"},
        timeout=30.0,
    )
    assert r4.status_code == 200
    d4 = r4.json()
    assert d4["context"]["next_turn_number"] == 4
    assert d4["context"]["turn_stage"] == "late_ship"
    assert d4["primary"].lower() != d3["primary"].lower()

    # 10-turn thread stays tightly compressed inside local context budget
    long_msgs = [{"role": "user", "content": "Migrate auth from cookies to local SQLite tokens."}]
    for i in range(1, 6):
        long_msgs.append({"role": "assistant", "content": f"Step {i}: " + ("context detail " * 25) + f"finished step {i}."})
        long_msgs.append({"role": "user", "content": f"step {i} looks okay, refine module {i}"})
    long_msgs.append({"role": "assistant", "content": "Cold start stayed at 42ms and all 16 tests passed. Ready to diff or ship?"})

    r_long = httpx.post(
        f"{live_daemon}/api/v1/predict",
        json={"surface": "antigravity", "messages": long_msgs, "profile_id": "alex-builder"},
        timeout=30.0,
    )
    assert r_long.status_code == 200
    d_long = r_long.json()
    assert d_long["context"]["next_turn_number"] == 7
    assert d_long["context"]["compression_ratio"] > 0.25
    assert d_long["telemetry"]["prompt_tokens"] < 900

