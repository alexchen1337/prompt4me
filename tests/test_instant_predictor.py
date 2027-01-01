"""Regression tests for Tier-0B instant personalized predictor (<15ms p95 on 600 pairs)."""

from __future__ import annotations

import statistics
import time

from prompt4me.engine.instant_predictor import (
    BANNED_CLICHES,
    _entity_substitute,
    is_banned_cliche,
    merge_prefix_suffix,
    predict_instant,
)
from prompt4me.personalization.importers import ExtractedPair
from prompt4me.personalization.store import LocalStore
from prompt4me.schemas import ChatMessage, classify_turn_stage


def _seed_600_pairs(store: LocalStore) -> str:
    pairs = []
    for i in range(600):
        t = 2 + (i % 3)
        pairs.append(
            ExtractedPair(
                assistant_context=f"Updated module_{i}.py and added tests/test_module_{i}.py with retry wrapper.",
                user_followup=(
                    f"drop wrapper in module_{i}.py + keep it flat"
                    if t == 2
                    else f"run pytest on tests/test_module_{i}.py and print timing"
                    if t == 3
                    else f"git diff module_{i}.py then ship it"
                ),
                surface="terminal" if i % 5 == 0 else "antigravity",
                turn_number=t,
                turn_stage=classify_turn_stage(t),
                prior_user_prompt=f"refactor module_{i}.py",
            )
        )
    res = store.import_extracted_pairs(
        pairs,
        format_detected="synthetic",
        conversations_scanned=200,
        opening_prompts_skipped=200,
        profile_id="alex-builder",
        max_pairs=600,
    )
    assert res["new_pairs_added"] >= 590
    return "alex-builder"


def test_instant_predictor_p95_under_15ms_on_600_pairs(tmp_path):
    store = LocalStore(tmp_path / "bench600.db")
    pid = _seed_600_pairs(store)
    profile = store.get_profile(pid)
    index = store.get_retriever_index(pid)

    msgs = [
        ChatMessage(role="user", content="Make llama_server.py resilient on restart."),
        ChatMessage(
            role="assistant",
            content="Simplified llama_server.py and added 4 unit tests in tests/test_retry.py (not run yet).",
        ),
    ]
    # Warm index once
    predict_instant(profile=profile, index=index, messages=msgs, surface="antigravity")

    timings_ms = []
    for _ in range(40):
        t0 = time.perf_counter()
        resp, _ret, _cands = predict_instant(profile=profile, index=index, messages=msgs, surface="antigravity")
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
        assert resp.primary
        assert resp.tier == "instant"
        assert len(resp.alternates) == 2
        assert not is_banned_cliche(resp.primary)
        for alt in resp.alternates:
            assert not is_banned_cliche(alt)

    timings_ms.sort()
    p95 = timings_ms[int(len(timings_ms) * 0.95) - 1]
    assert statistics.median(timings_ms) < 8.0
    assert p95 < 15.0, f"Expected p95 < 15ms, got {p95:.2f}ms"


def test_persona_voice_separation_alex_vs_maya(tmp_path):
    store = LocalStore(tmp_path / "voice.db")
    msgs = [
        ChatMessage(
            role="assistant",
            content="I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for daemon.py.",
        )
    ]
    alex = store.get_profile("alex-builder")
    maya = store.get_profile("maya-reviewer")

    r_alex, _, _ = predict_instant(
        profile=alex, index=store.get_retriever_index("alex-builder"), messages=msgs, surface="antigravity"
    )
    r_maya, _, _ = predict_instant(
        profile=maya, index=store.get_retriever_index("maya-reviewer"), messages=msgs, surface="antigravity"
    )

    assert r_alex.primary != r_maya.primary
    # Alex: lowercase, no trailing period/bang
    assert not r_alex.primary.endswith((".", "!"))
    first_alpha = next((ch for ch in r_alex.primary if ch.isalpha()), "")
    assert first_alpha.islower() or r_alex.primary.split()[0].upper() in {"API", "CLI", "SQL", "YAML"}
    # Maya: sentence-case, punctuated
    assert r_maya.primary[0].isupper()
    assert r_maya.primary[-1] in ".?!"


def test_raw_shell_command_mode_never_outputs_prose(tmp_path):
    store = LocalStore(tmp_path / "shell.db")
    profile = store.get_profile("alex-builder")
    index = store.get_retriever_index("alex-builder")
    msgs = [
        ChatMessage(
            role="assistant",
            content="============================== 14 passed in 0.42s ==============================",
        )
    ]
    resp, _, _ = predict_instant(profile=profile, index=index, messages=msgs, surface="terminal")
    assert resp.primary.split()[0].lower() in {
        "git", "pytest", "python", "python3", "npm", "ruff", "cargo", "go", "ls",
    }, f"Expected executable shell command, got {resp.primary!r}"
    for alt in resp.alternates:
        assert not is_banned_cliche(alt)


def test_test_path_entity_substitution_never_mangles_paths():
    adapted, did_sub = _entity_substitute(
        "run pytest on tests/test_module_0.py and print timing",
        "Updated module_0.py and added tests/test_module_0.py.",
        ["llama_server.py", "tests/test_retry.py"],
    )
    assert did_sub is True
    assert "tests/test_retry.py" in adapted
    assert "tests/llama_server.py" not in adapted

    # Never substitute a non-test file into a test path when no test file is present
    rejected, did_sub_2 = _entity_substitute(
        "run pytest on tests/test_module_0.py",
        "Added tests/test_module_0.py.",
        ["llama_server.py"],
    )
    assert rejected == ""
    assert did_sub_2 is False


def test_draft_prefix_merge_dedupe_and_no_cliches_or_echo(tmp_path):
    assert merge_prefix_suffix("drop the", "the yaml loader") == "drop the yaml loader"
    assert merge_prefix_suffix("run pytest", "run pytest on tests/test_retry.py") == "run pytest on tests/test_retry.py"
    assert merge_prefix_suffix("keep it", "flat and local") == "keep it flat and local"

    store = LocalStore(tmp_path / "echo.db")
    profile = store.get_profile("alex-builder")
    index = store.get_retriever_index("alex-builder")
    prior = "drop redis and keep it in-memory flat"
    msgs = [
        ChatMessage(role="user", content=prior),
        ChatMessage(role="assistant", content="Removed redis wrapper and updated limiter.py. 6 passed in 0.2s."),
    ]
    resp, _, _ = predict_instant(profile=profile, index=index, messages=msgs, surface="antigravity")
    assert resp.primary.lower().strip() != prior
    for phrase in BANNED_CLICHES:
        assert resp.primary.lower().strip(" .!?") != phrase
        for alt in resp.alternates:
            assert alt.lower().strip(" .!?") != phrase


def test_unit_ratios_filtered_and_circuit_does_not_trigger_ui(tmp_path):
    from prompt4me.engine.context_compressor import extract_entities

    ents = extract_entities("Qwen3 0.6B runs at ~41 tok/s on CPU, 12 mb/s disk read")
    low_ents = {e.lower() for e in ents}
    assert "tok/s" not in low_ents
    assert "mb/s" not in low_ents
    assert "s" not in low_ents

    store = LocalStore(tmp_path / "daemon.db")
    profile = store.get_profile("alex-builder")
    index = store.get_retriever_index("alex-builder")
    msgs = [
        ChatMessage(role="user", content="Make the local prediction daemon resilient if llama-server restarts."),
        ChatMessage(
            role="assistant",
            content="I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for the local daemon. All settings can live in config.yaml.",
        ),
    ]
    resp, _, _ = predict_instant(profile=profile, index=index, messages=msgs, surface="antigravity")
    combined = " | ".join([resp.primary, *resp.alternates]).lower()
    assert "mobile width" not in combined
    assert "empty states" not in combined
    assert "size + ram table" not in combined
