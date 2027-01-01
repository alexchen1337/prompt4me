#!/usr/bin/env python3
"""Real end-to-end latency benchmark proving >=100x autofill speedup & KV-cache reuse.

Measures against the REAL local llama-server + SQLite seeded with 600 harvested pairs:
  1. Legacy Baseline   : blocking JSON schema /v1/chat/completions, cache_prompt=False, uncached SQLite
  2. Tier-0A Cache Hit : exact/normalized LRU cache (<1ms)
  3. Tier-0B Instant   : cold-context personalized InstantPredictor (<15ms, >=100x faster!)
  4. Tier-1 Stream LLM : KV-warm raw 1-line /completion stream (TTFT, full ms, tok/s, KV hit %)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from prompt4me.config import Settings, load_settings
from prompt4me.engine.context_compressor import compress_conversation
from prompt4me.engine.instant_predictor import predict_instant
from prompt4me.engine.llama_server import LlamaServerEngine
from prompt4me.engine.prediction_cache import PredictionCache
from prompt4me.engine.prompt_builder import PREDICTION_JSON_SCHEMA, build_kv_cached_completion_prompt, build_prediction_messages
from prompt4me.personalization.importers import ExtractedPair
from prompt4me.personalization.retriever import retrieve_examples
from prompt4me.personalization.store import LocalStore
from prompt4me.schemas import ChatMessage, classify_turn_stage


def _seed_600_pairs(store: LocalStore) -> str:
    pairs: list[ExtractedPair] = []
    templates = [
        ("I implemented {mod} with a wrapper class and YAML config.", "too heavy, drop the wrapper and keep {mod} flat", "antigravity", 2),
        ("Added unit tests for {mod} in tests/test_{mod}.py. Not run yet.", "run pytest on tests/test_{mod}.py and print timing in ms", "antigravity", 3),
        ("All checks are green for {mod} with 2 modified files.", "show git diff for {mod} then ship it", "terminal", 4),
        ("Here are three options for {mod}: extension, wrapper, or daemon.", "skip the extension, go local daemon for {mod}", "chatgpt", 2),
        ("Updated the {mod} layout CSS variables and light theme.", "check {mod} on mobile width + keyboard esc", "antigravity", 3),
        ("Summarized RAM and disk size for {mod} quantized models.", "just give me the size + ram table for {mod}", "claude", 2),
    ]
    for i in range(600):
        asst_t, user_t, surf, tnum = templates[i % len(templates)]
        mod = f"module_{i % 80}"
        pairs.append(
            ExtractedPair(
                assistant_context=asst_t.format(mod=mod),
                user_followup=user_t.format(mod=mod),
                surface=surf,
                turn_number=tnum,
                turn_stage=classify_turn_stage(tnum),
                prior_user_prompt=f"Build {mod}",
            )
        )
    res = store.import_extracted_pairs(
        pairs,
        format_detected="bench_seed",
        conversations_scanned=100,
        opening_prompts_skipped=100,
        create_new_profile=True,
        new_profile_name="Bench Builder",
        max_pairs=600,
    )
    return str(res["profile_id"])


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def _make_threads() -> list[list[ChatMessage]]:
    return [
        [
            ChatMessage(role="user", content="Make the local daemon resilient when llama-server restarts."),
            ChatMessage(role="assistant", content="I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for daemon.py. Ready for the next step."),
        ],
        [
            ChatMessage(role="user", content="Make the local daemon resilient when llama-server restarts."),
            ChatMessage(role="assistant", content="I added retry backoff and a circuit breaker wrapper class."),
            ChatMessage(role="user", content="too heavy, drop the yaml loader and keep it flat"),
            ChatMessage(role="assistant", content="Removed YAML loader and flattened retry logic into llama_server.py. Added tests/test_retry.py — I have not run them yet."),
        ],
        [
            ChatMessage(role="user", content="Compare tiny quantized LLMs for phone RAM."),
            ChatMessage(role="assistant", content="I evaluated Qwen3.5 0.8B (507 MB), Qwen3 0.6B (378 MB), and SmolLM2 360M (258 MB). Want me to benchmark CPU tok/s or draft a table?"),
        ],
        [
            ChatMessage(role="user", content="Run the test suite after flattening."),
            ChatMessage(role="assistant", content="4 passed in 0.26s\nantigravity@devbox:~/prompt4me$ "),
        ],
    ]


async def run_benchmark(*, model_id: str, trials: int, assert_sla: bool, json_out: str | None) -> int:
    base_cfg = load_settings()
    with tempfile.TemporaryDirectory(prefix="p4m_bench_") as tmp:
        tmp_path = Path(tmp)
        cfg = Settings(
            home_dir=base_cfg.home_dir,
            daemon_host=base_cfg.daemon_host,
            daemon_port=base_cfg.daemon_port,
            llama_host="127.0.0.1",
            llama_port=47839,
            default_model_id=model_id,
            threads=base_cfg.threads,
            context_size=base_cfg.context_size,
            batch_threads=base_cfg.batch_threads,
        )
        store = LocalStore(tmp_path / "bench.db")
        pid = _seed_600_pairs(store)
        profile = store.get_profile(pid)
        threads = _make_threads()

        engine = LlamaServerEngine(cfg, initial_model_id=model_id)
        print(f"[bench] Starting llama-server ({model_id}, threads={cfg.threads}, tb={cfg.batch_threads})...", flush=True)
        await engine.start()
        try:
            print(f"[bench] llama-server ready (kv_quant={engine._supports_kv_quant}, cache_reuse={engine._supports_cache_reuse})", flush=True)

            # Warm static prefix for Tier-1.
            anchors = [e.user_followup for e in store.get_examples(pid)[:2]]
            dummy_ctx = compress_conversation([], surface="antigravity")
            static_prefix, _, _ = build_kv_cached_completion_prompt(
                profile=profile,
                compressed=dummy_ctx,
                retrieved=[],
                surface="antigravity",
                model_spec=engine.active_model,
                static_anchors=anchors,
            )
            await engine.warm_prefix(static_prefix)

            # 1. Legacy Baseline (blocking JSON schema, cache_prompt=False, uncached retrieval).
            legacy_times: list[float] = []
            legacy_n = min(3, max(1, trials // 4))
            print(f"[bench] Running {legacy_n} legacy blocking JSON trials (cache_prompt=False)...", flush=True)
            async with httpx.AsyncClient(base_url=cfg.llama_base_url, trust_env=False, timeout=45.0) as client:
                for i in range(legacy_n):
                    msgs = threads[i % len(threads)]
                    t0 = time.perf_counter()
                    # Simulate legacy uncached retrieval over 600 examples + full JSON schema decode.
                    exs = store.get_examples(pid)
                    ctx = compress_conversation(msgs, surface="antigravity")
                    ret = retrieve_examples(ctx.latest_assistant, exs, k=3, surface="antigravity", target_turn_number=ctx.next_turn_number)
                    prompt_msgs = build_prediction_messages(profile=profile, retrieved=ret, messages=msgs, surface="antigravity", compressed=ctx)
                    payload = {
                        "messages": prompt_msgs,
                        "temperature": 0.35,
                        "top_p": 0.9,
                        "max_tokens": 110,
                        "cache_prompt": False,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {"name": "prompt4me_prediction", "strict": True, "schema": PREDICTION_JSON_SCHEMA},
                        },
                    }
                    if engine.active_model.disable_thinking:
                        payload["chat_template_kwargs"] = {"enable_thinking": False}
                    r = await client.post("/v1/chat/completions", json=payload)
                    r.raise_for_status()
                    legacy_times.append((time.perf_counter() - t0) * 1000.0)

            # 2. Tier-0B Instant Personalized Prediction (cold context, 600-pair cached RetrieverIndex).
            instant_times: list[float] = []
            cache = PredictionCache()
            index = store.get_retriever_index(pid)
            for i in range(trials):
                msgs = threads[i % len(threads)]
                surf = "terminal" if i % 4 == 3 else "antigravity"
                t0 = time.perf_counter()
                ctx = compress_conversation(msgs, surface=surf)
                resp, _ret, _cands = predict_instant(
                    profile=profile,
                    index=index,
                    messages=msgs,
                    surface=surf,  # type: ignore[arg-type]
                    model_id=model_id,
                    compressed=ctx,
                )
                instant_times.append((time.perf_counter() - t0) * 1000.0)
                cache.put(
                    profile_id=pid,
                    store_version=store.cache_version,
                    surface=surf,
                    turn_stage=ctx.effective_stage,
                    latest_assistant=ctx.latest_assistant,
                    prior_user_prompt=ctx.previous_user_prompt,
                    draft_prefix="",
                    model_id=model_id,
                    response=resp,
                )

            # 3. Tier-0A Exact Cache Hit.
            cache_times: list[float] = []
            for i in range(trials):
                msgs = threads[i % len(threads)]
                surf = "terminal" if i % 4 == 3 else "antigravity"
                t0 = time.perf_counter()
                ctx = compress_conversation(msgs, surface=surf)
                hit = cache.get(
                    profile_id=pid,
                    store_version=store.cache_version,
                    surface=surf,
                    turn_stage=ctx.effective_stage,
                    latest_assistant=ctx.latest_assistant,
                    prior_user_prompt=ctx.previous_user_prompt,
                    draft_prefix="",
                    model_id=model_id,
                )
                assert hit is not None
                cache_times.append((time.perf_counter() - t0) * 1000.0)

            # 4. Tier-1 KV-Warm Streaming /completion (T2 -> T3 -> T4 across surfaces!).
            await engine.warm_prefix(static_prefix)
            t1_ttft: list[float] = []
            t1_total: list[float] = []
            t1_tps: list[float] = []
            t1_kv: list[float] = []
            llm_trials = min(trials, 6)
            for i in range(llm_trials):
                msgs = threads[i % len(threads)]
                surf = "terminal" if i % 4 == 3 else "antigravity"
                ctx = compress_conversation(msgs, surface=surf)
                t0_resp, ret, cands = predict_instant(
                    profile=profile,
                    index=index,
                    messages=msgs,
                    surface=surf,  # type: ignore[arg-type]
                    model_id=model_id,
                    compressed=ctx,
                )
                final_resp = await engine.predict(
                    profile=profile,
                    retrieved=ret,
                    messages=msgs,
                    surface=surf,  # type: ignore[arg-type]
                    compressed=ctx,
                    static_anchors=anchors,
                    fallback_response=t0_resp,
                    tier0_candidates=cands,
                    retrieval_ms=t0_resp.telemetry.retrieval_ms,
                )
                t1_ttft.append(final_resp.telemetry.ttft_ms)
                t1_total.append(final_resp.telemetry.latency_ms)
                if final_resp.telemetry.tokens_per_sec > 0:
                    t1_tps.append(final_resp.telemetry.tokens_per_sec)
                t1_kv.append(final_resp.telemetry.cache_hit_ratio * 100.0)
                print(
                    f"  [tier1 #{i+1}] {surf:11s} {final_resp.telemetry.latency_ms:6.1f}ms "
                    f"(TTFT {final_resp.telemetry.ttft_ms:5.1f}ms, KV {final_resp.telemetry.cache_hit_ratio*100:4.1f}% "
                    f"[{final_resp.telemetry.cached_tokens}/{final_resp.telemetry.cached_tokens + final_resp.telemetry.prompt_tokens}]) "
                    f"-> {final_resp.primary!r}",
                    flush=True,
                )

            leg_p50 = statistics.median(legacy_times)
            c_p50, c_p95 = statistics.median(cache_times), _pct(cache_times, 95)
            i_p50, i_p95 = statistics.median(instant_times), _pct(instant_times, 95)
            l_ttft = statistics.median(t1_ttft)
            l_tot = statistics.median(t1_total)
            l_tps = statistics.median(t1_tps) if t1_tps else 0.0
            l_kv = statistics.median(t1_kv) if t1_kv else 0.0
            speedup_instant = leg_p50 / max(0.001, i_p50)
            speedup_cache = leg_p50 / max(0.001, c_p50)
            speedup_llm = leg_p50 / max(0.001, l_tot)

            report = {
                "model_id": model_id,
                "legacy_p50_ms": round(leg_p50, 1),
                "tier0_cache_p50_ms": round(c_p50, 3),
                "tier0_cache_p95_ms": round(c_p95, 3),
                "tier0_instant_p50_ms": round(i_p50, 2),
                "tier0_instant_p95_ms": round(i_p95, 2),
                "tier1_ttft_p50_ms": round(l_ttft, 1),
                "tier1_complete_p50_ms": round(l_tot, 1),
                "tier1_tps_p50": round(l_tps, 1),
                "tier1_kv_hit_pct_p50": round(l_kv, 1),
                "speedup_instant_x": round(speedup_instant, 1),
                "speedup_cache_x": round(speedup_cache, 1),
                "speedup_llm_x": round(speedup_llm, 1),
            }

            print("\n=== prompt4me 100x Speed Benchmark ===")
            print(f"Model                    : {model_id} (600-pair DB)")
            print(f"Legacy Blocking JSON p50 : {leg_p50:7.1f} ms  (1.0x baseline, 0% KV)")
            print(f"Tier-0A Cache Hit        : {c_p50:7.3f} ms  (p95 {c_p95:.3f} ms)  -> {speedup_cache:,.0f}x faster")
            print(f"Tier-0B Instant Predict  : {i_p50:7.2f} ms  (p95 {i_p95:.2f} ms)   -> {speedup_instant:,.0f}x faster")
            print(f"Tier-1 Stream LLM (KV)   : {l_tot:7.1f} ms  (TTFT {l_ttft:.1f} ms, {l_tps:.1f} tok/s, {l_kv:.1f}% KV) -> {speedup_llm:.1f}x faster")

            if json_out:
                out_p = Path(json_out)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")

            if assert_sla:
                failures = []
                if c_p95 >= 2.0:
                    failures.append(f"tier0_cache_p95_ms={c_p95:.3f} >= 2.0")
                if i_p95 >= 15.0:
                    failures.append(f"tier0_instant_p95_ms={i_p95:.2f} >= 15.0")
                if speedup_instant < 100.0:
                    failures.append(f"speedup_instant_x={speedup_instant:.1f} < 100.0")
                if l_kv < 50.0:
                    failures.append(f"tier1_kv_hit_pct_p50={l_kv:.1f}% < 50.0%")
                if failures:
                    print(f"[bench] SLA FAILED: {'; '.join(failures)}", file=sys.stderr)
                    return 1
                print("[bench] ALL SLA GATES PASSED (>=100x speedup verified!)", flush=True)
            return 0
        finally:
            await engine.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="qwen3-0.6b")
    parser.add_argument("--trials", type=int, default=16)
    parser.add_argument("--assert-sla", action="store_true")
    parser.add_argument("--json", default=None)
    args = parser.parse_args()
    return asyncio.run(run_benchmark(model_id=args.model, trials=args.trials, assert_sla=args.assert_sla, json_out=args.json))


if __name__ == "__main__":
    raise SystemExit(main())
