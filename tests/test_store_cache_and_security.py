"""Regression tests for SQLite WAL, StoreCache invalidation, data integrity, and local daemon security."""

from __future__ import annotations

import socket
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from prompt4me.config import Settings
from prompt4me.personalization.importers import ExtractedPair
from prompt4me.personalization.store import LocalStore
from prompt4me.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_wal_store_cache_hit_and_invalidation(tmp_path):
    db_path = tmp_path / "cache.db"
    store = LocalStore(db_path)

    with sqlite3.connect(db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"

    # Prime cache
    ex1 = store.get_examples("alex-builder")
    t0 = time.perf_counter()
    for _ in range(50):
        assert len(store.get_examples("alex-builder")) == len(ex1)
    avg_ms = ((time.perf_counter() - t0) * 1000.0) / 50.0
    assert avg_ms < 0.5, f"Expected cached read < 0.5ms, got {avg_ms:.3f}ms"

    v0 = store.cache_version
    store.record_feedback(
        profile_id="alex-builder",
        surface="antigravity",
        action="manual",
        assistant_context="Added new cache layer.",
        predicted_text="",
        final_text="keep cache layer simple and bound size",
    )
    assert store.cache_version > v0
    assert any("bound size" in e.user_followup for e in store.get_examples("alex-builder"))

    # External out-of-process SQLite write must invalidate cache via PRAGMA data_version
    with sqlite3.connect(db_path) as ext:
        ext.execute(
            """INSERT INTO examples (
                id, profile_id, assistant_context, user_followup,
                surface, tags_json, source, weight, created_at,
                turn_number, turn_stage, prior_user_prompt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "ext-row-1", "alex-builder", "External ctx", "from external sqlite write",
                "antigravity", "[]", "manual", 1.5, time.time(), 2, "early_steer", "",
            ),
        )
        ext.commit()

    refreshed = store.get_examples("alex-builder")
    assert any(e.id == "ext-row-1" for e in refreshed)


def test_upsert_profile_preserves_examples_under_foreign_keys(tmp_path):
    db_path = tmp_path / "fk.db"
    store = LocalStore(db_path)
    before = len(store.get_examples("alex-builder"))
    assert before >= 9

    profile = store.get_profile("alex-builder").model_copy(update={"tagline": "Updated tagline"})
    with store._connect(write=True) as conn:
        store._upsert_profile_conn(conn, profile)

    after = len(store.get_examples("alex-builder"))
    assert after == before
    assert store.get_profile("alex-builder").tagline == "Updated tagline"


def test_dedupe_before_max_pairs_and_non_inverted_recency(tmp_path):
    store = LocalStore(tmp_path / "dedupe.db")
    dup_pairs = [
        ExtractedPair(
            assistant_context="Source 1 ctx",
            user_followup="repeated source one followup",
            surface="antigravity",
            turn_number=2,
            turn_stage="early_steer",
        )
        for _ in range(15)
    ]
    src2_pairs = [
        ExtractedPair(
            assistant_context=f"Source 2 ctx {i}",
            user_followup=f"unique source two reply {i}",
            surface="claude",
            turn_number=3,
            turn_stage="mid_verify",
        )
        for i in range(4)
    ]
    res = store.import_extracted_pairs(
        dup_pairs + src2_pairs,
        format_detected="test_mix",
        conversations_scanned=5,
        opening_prompts_skipped=5,
        create_new_profile=True,
        new_profile_name="MixTest",
        max_pairs=5,
    )
    assert res["new_pairs_added"] == 5
    examples = store.get_examples(res["profile_id"])
    followups = [e.user_followup for e in examples]
    assert any("unique source two reply" in f for f in followups)

    # First item in fresh list gets strictly newer created_at than second item
    by_text = {e.user_followup: e.created_at for e in examples}
    assert by_text["unique source two reply 0"] > by_text["unique source two reply 1"]


def test_cors_lna_token_and_path_allowlist_security(tmp_path):
    class TestSettings(Settings):
        @property
        def db_path(self) -> Path:
            return tmp_path / "sec.db"

    cfg = TestSettings(
        home_dir=tmp_path,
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

    # Cross-origin blocked on privileged desktop/adapter routes
    r_desk = client.post(
        "/api/v1/desktop/accept",
        json={"choice": "primary"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_desk.status_code == 403

    r_ad = client.post(
        "/api/v1/adapters/clipboard/ingest",
        json={"text": "hello world"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_ad.status_code == 403

    # Cross-origin web-ingest requires X-Prompt4Me-Sync-Token
    payload = {
        "schema": "prompt4me-web-sync-v1",
        "source": "claude_web",
        "conversations": [
            {
                "id": "s1",
                "messages": [
                    {"role": "user", "content": "Build auth"},
                    {"role": "assistant", "content": "Done."},
                    {"role": "user", "content": "keep token check strict"},
                ],
            }
        ],
    }
    r_no_tok = client.post(
        "/api/v1/harvest/web-ingest",
        json=payload,
        headers={"Origin": "https://claude.ai"},
    )
    assert r_no_tok.status_code == 401

    r_bad_tok = client.post(
        "/api/v1/harvest/web-ingest",
        json=payload,
        headers={"Origin": "https://claude.ai", "X-Prompt4Me-Sync-Token": "wrong"},
    )
    assert r_bad_tok.status_code == 401

    r_ok_tok = client.post(
        "/api/v1/harvest/web-ingest",
        json=payload,
        headers={"Origin": "https://claude.ai", "X-Prompt4Me-Sync-Token": app.state.sync_token},
    )
    assert r_ok_tok.status_code == 200
    assert r_ok_tok.headers.get("access-control-allow-private-network") == "true"

    # OPTIONS preflight allowed ONLY on web-ingest
    r_opt = client.options("/api/v1/harvest/web-ingest", headers={"Origin": "https://claude.ai"})
    assert r_opt.status_code == 204
    assert r_opt.headers.get("access-control-allow-private-network") == "true"

    r_opt_evil = client.options("/api/v1/desktop/accept", headers={"Origin": "https://evil.example"})
    assert r_opt_evil.status_code == 403

    # Arbitrary filesystem read blocked on antigravity/ingest
    r_lfi = client.post(
        "/api/v1/adapters/antigravity/ingest",
        json={"transcript_path": "/etc/passwd"},
    )
    assert r_lfi.status_code == 403
