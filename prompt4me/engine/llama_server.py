"""Local llama-server subprocess engine tuned for KV-cached streaming & zero orphans."""

from __future__ import annotations

import asyncio
import atexit
import collections
import ctypes
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import AsyncIterator

import httpx

from ..config import Settings
from ..models.registry import ModelSpec, get_model_spec
from ..schemas import (
    ChatMessage,
    PredictionTelemetry,
    PredictResponse,
    RetrievedExample,
    StyleProfile,
    SurfaceType,
)
from .base import InferenceEngine
from .context_compressor import CompressedThreadContext, compress_conversation
from .instant_predictor import Candidate, generate_diverse_alternates
from .prompt_builder import (
    build_kv_cached_completion_prompt,
    sanitize_single_line_prediction,
)


def _extract_matched_cues(
    profile: StyleProfile,
    primary: str,
    retrieved: list[RetrievedExample],
    ctx: CompressedThreadContext,
) -> list[str]:
    cues: list[str] = [ctx.turn_stage_label]
    if ctx.signals.effective_stage == "debug_fix":
        cues.append("failure detected")
    elif ctx.signals.entities:
        ent = ctx.signals.entities[0].rsplit("/", 1)[-1]
        cues.append(f'"{ent}"')
    for phrase in profile.signature_phrases:
        clean_p = phrase.strip().rstrip(",.").lower()
        if clean_p and clean_p in primary.lower():
            cues.append(f'"{clean_p}"')
            break
    if retrieved and retrieved[0].score > 0.35:
        cues.append(f"matched {min(3, len(retrieved))} past")
    return cues[:4]


# Windows Job Object so `llama-server.exe` dies atomically if Python is killed.
_WIN_JOB_HANDLE = None


def _attach_win_job(proc: subprocess.Popen) -> None:
    global _WIN_JOB_HANDLE
    if os.name != "nt":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if _WIN_JOB_HANDLE is None:
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
            info.BasicLimitInformation.LimitFlags = 0x00002000
            kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            _WIN_JOB_HANDLE = job

        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        handle = int(getattr(proc, "_handle", 0))
        if handle:
            kernel32.AssignProcessToJobObject(_WIN_JOB_HANDLE, ctypes.c_void_p(handle))
    except Exception:
        pass


def _linux_pdeathsig_preexec():
    if sys.platform != "linux":
        return None

    def _set_pdeathsig() -> None:
        try:
            libc = ctypes.CDLL("libc.so.6")
            libc.prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG = 1
        except Exception:
            pass

    return _set_pdeathsig


class LlamaServerEngine(InferenceEngine):
    def __init__(self, settings: Settings, initial_model_id: str | None = None) -> None:
        self.settings = settings
        self._model: ModelSpec = get_model_spec(initial_model_id or settings.default_model_id)
        self._proc: subprocess.Popen | None = None
        self._client: httpx.AsyncClient | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._gen_lock = asyncio.Lock()
        self._active_gen_task: asyncio.Task | None = None
        self._started_at: float = 0.0
        self._warmed_prefix_hash: str = ""
        self._last_error: str = ""
        self._state: str = "missing_runtime" if not self._runtime_available(self._model) else "starting"
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=64)
        self._supports_kv_quant: bool = True
        self._supports_cache_reuse: bool = True
        atexit.register(self._atexit_kill)

    def _runtime_available(self, spec: ModelSpec) -> bool:
        return self.settings.llama_server_bin.exists() and spec.path_in(self.settings.models_dir).exists()

    def _atexit_kill(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    @property
    def active_model(self) -> ModelSpec:
        return self._model

    @property
    def state(self) -> str:
        if self._proc is not None and self._proc.poll() is None and self._state == "ready":
            return "ready"
        return self._state

    @property
    def last_error(self) -> str:
        return self._last_error

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        bin_dir = str(self.settings.bin_dir)
        if os.name == "nt":
            existing = env.get("PATH", "")
            env["PATH"] = f"{bin_dir}{os.pathsep}{existing}" if existing else bin_dir
        elif sys.platform == "darwin":
            existing = env.get("DYLD_LIBRARY_PATH", "")
            env["DYLD_LIBRARY_PATH"] = f"{bin_dir}:{existing}" if existing else bin_dir
        else:
            existing = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{bin_dir}:{existing}" if existing else bin_dir
        return env

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.llama_base_url,
                trust_env=False,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                timeout=httpx.Timeout(connect=1.5, read=25.0, write=5.0, pool=2.0),
            )
        return self._client

    def _build_cmd(self, spec: ModelSpec, *, use_kv_quant: bool, use_cache_reuse: bool) -> list[str]:
        model_path = spec.path_in(self.settings.models_dir)
        batch_t = self.settings.batch_threads or self.settings.threads
        cmd = [
            str(self.settings.llama_server_bin),
            "-m", str(model_path),
            "--host", self.settings.llama_host,
            "--port", str(self.settings.llama_port),
            "-c", str(self.settings.context_size),
            "-np", "1",
            "-t", str(self.settings.threads),
            "-tb", str(batch_t),
            "-b", "512",
            "-ub", "512",
            "-fa", "on",
            "--cache-ram", "512",
            "--ctx-checkpoints", "16",
            "--log-disable",
        ]
        if use_kv_quant:
            cmd.extend(["-ctk", "q8_0", "-ctv", "q8_0"])
        if use_cache_reuse:
            cmd.extend(["--cache-reuse", "64"])
        if spec.disable_thinking:
            cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
        return cmd

    def _start_stderr_drain(self, proc: subprocess.Popen) -> None:
        pipe = proc.stderr
        if pipe is None:
            return
        self._stderr_tail.clear()

        def _drain() -> None:
            try:
                for raw_line in iter(pipe.readline, b""):
                    line = raw_line.decode("utf-8", errors="replace").rstrip()
                    if line:
                        self._stderr_tail.append(line)
            except Exception:
                pass
            finally:
                try:
                    pipe.close()
                except Exception:
                    pass

        threading.Thread(target=_drain, daemon=True, name="llama-stderr-drain").start()

    async def _spawn_once(self, spec: ModelSpec, *, use_kv_quant: bool, use_cache_reuse: bool) -> None:
        await self._terminate_proc()
        cmd = self._build_cmd(spec, use_kv_quant=use_kv_quant, use_cache_reuse=use_cache_reuse)

        popen_kwargs: dict = {
            "env": self._build_env(),
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        elif sys.platform == "linux":
            popen_kwargs["preexec_fn"] = _linux_pdeathsig_preexec()

        proc = subprocess.Popen(cmd, **popen_kwargs)
        _attach_win_job(proc)
        self._proc = proc
        self._start_stderr_drain(proc)
        self._model = spec
        self._warmed_prefix_hash = ""
        client = self._ensure_client()

        deadline = time.monotonic() + 45.0
        try:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    detail = " | ".join(list(self._stderr_tail)[-6:])
                    raise RuntimeError(f"llama-server exited early ({proc.returncode}): {detail}")
                try:
                    resp = await client.get("/health", timeout=1.0)
                    if resp.status_code == 200:
                        self._started_at = time.time()
                        self._state = "ready"
                        self._last_error = ""
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            raise TimeoutError(f"Timed out waiting for llama-server to load {spec.id}")
        except BaseException:
            await self._terminate_proc()
            raise

    async def _spawn_model(self, spec: ModelSpec) -> None:
        if not self.settings.llama_server_bin.exists():
            self._state = "missing_runtime"
            self._last_error = f"llama-server not found at {self.settings.llama_server_bin}. Run `prompt4me setup`."
            raise FileNotFoundError(self._last_error)
        model_path = spec.path_in(self.settings.models_dir)
        if not model_path.exists():
            self._state = "missing_runtime"
            self._last_error = f"Model not found at {model_path}. Run `prompt4me setup --models {spec.id}`."
            raise FileNotFoundError(self._last_error)

        self._state = "starting"
        # Try full optimized flag set first; gracefully drop flags only if build/model rejects them.
        attempts = [
            (self._supports_kv_quant, self._supports_cache_reuse),
            (False, self._supports_cache_reuse),
            (False, False),
        ]
        last_exc: Exception | None = None
        seen: set[tuple[bool, bool]] = set()
        for kv_q, c_reuse in attempts:
            if (kv_q, c_reuse) in seen:
                continue
            seen.add((kv_q, c_reuse))
            try:
                await self._spawn_once(spec, use_kv_quant=kv_q, use_cache_reuse=c_reuse)
                self._supports_kv_quant = kv_q
                self._supports_cache_reuse = c_reuse
                return
            except RuntimeError as exc:
                last_exc = exc
                low = str(exc).lower()
                if any(k in low for k in ("invalid", "unknown", "unsupported", "argument", "cache-reuse", "ctk", "ctv", "quant")):
                    continue
                break
            except Exception as exc:
                last_exc = exc
                break

        self._state = "error"
        self._last_error = str(last_exc or "failed to start llama-server")
        if last_exc is not None:
            raise last_exc

    async def _terminate_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 4.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 2.0)

    def cancel_active_generation(self) -> None:
        task = self._active_gen_task
        if task is not None and not task.done():
            task.cancel()

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if self._proc is not None and self._proc.poll() is None and self._state == "ready":
                return
            await self._spawn_model(self._model)

    async def stop(self) -> None:
        self.cancel_active_generation()
        async with self._lifecycle_lock:
            await self._terminate_proc()
            self._state = "missing_runtime" if not self._runtime_available(self._model) else "starting"
            client = self._client
            self._client = None
            if client is not None:
                await client.aclose()

    async def switch_model(self, model_id: str) -> ModelSpec:
        spec = get_model_spec(model_id)
        self.cancel_active_generation()
        async with self._lifecycle_lock:
            if spec.id == self._model.id and self._proc is not None and self._proc.poll() is None and self._state == "ready":
                return spec
            await self._spawn_model(spec)
            return spec

    async def health(self) -> dict:
        proc = self._proc
        running = proc is not None and proc.poll() is None
        client = self._client
        llama_ok = False
        if running and client is not None:
            try:
                r = await client.get("/health", timeout=0.8)
                llama_ok = r.status_code == 200
            except (httpx.HTTPError, RuntimeError):
                llama_ok = False
        if running and llama_ok and self._state == "ready":
            state = "ready"
        elif self._state == "starting":
            state = "starting"
        elif not self._runtime_available(self._model):
            state = "missing_runtime"
        else:
            state = "error" if self._last_error else "starting"
        return {
            "status": "ok" if state == "ready" else ("tier0_only" if state in ("missing_runtime", "starting") else "degraded"),
            "state": state,
            "engine": "llama.cpp" if state == "ready" else "tier0-instant",
            "running": running,
            "model": self._model.to_dict(self.settings.models_dir, active_model_id=self._model.id),
            "started_at": self._started_at,
            "last_error": self._last_error,
            "local_only": True,
            "kv_quant": self._supports_kv_quant,
            "cache_reuse": self._supports_cache_reuse,
        }

    async def warm_prefix(self, static_prefix: str) -> None:
        """Pre-warm slot 0 KV cache with the profile's invariant static system prompt."""
        if not static_prefix or self.state != "ready":
            return
        prefix_hash = f"{self._model.id}:{hash(static_prefix)}"
        if self._warmed_prefix_hash == prefix_hash:
            return
        client = self._client
        if client is None:
            return
        async with self._gen_lock:
            try:
                resp = await client.post(
                    "/completion",
                    json={
                        "prompt": static_prefix,
                        "n_predict": 0,
                        "id_slot": 0,
                        "cache_prompt": True,
                        "stream": False,
                    },
                    timeout=10.0,
                )
                if resp.status_code == 200:
                    self._warmed_prefix_hash = prefix_hash
            except (httpx.HTTPError, RuntimeError):
                pass

    async def predict_stream(
        self,
        *,
        profile: StyleProfile,
        retrieved: list[RetrievedExample],
        messages: list[ChatMessage],
        surface: SurfaceType,
        draft_prefix: str = "",
        temperature: float = 0.25,
        compressed: CompressedThreadContext | None = None,
        dismissed: list[str] | None = None,
        static_anchors: list[str] | None = None,
        fallback_response: PredictResponse | None = None,
        tier0_candidates: list[Candidate] | None = None,
        retrieval_ms: float = 0.0,
        request_seq: int = 0,
        scope: str = "api",
        target_window_id: str | None = None,
    ) -> AsyncIterator[tuple[str, dict | PredictResponse]]:
        """Stream raw 1-line primary prediction from `/completion` with KV reuse & preemption.

        Yields `("delta", {"token": ..., "partial": ..., "request_seq": ...})` and finishes
        with `("final", PredictResponse)`.
        """
        ctx = compressed or compress_conversation(messages, draft_prefix=draft_prefix, surface=surface)
        if self.state != "ready" or self._client is None:
            if fallback_response is not None:
                yield ("final", fallback_response)
                return
            raise RuntimeError("llama-server is not ready")

        client = self._client
        current_task = asyncio.current_task()
        if self._active_gen_task is not None and self._active_gen_task is not current_task and not self._active_gen_task.done():
            self._active_gen_task.cancel()
        self._active_gen_task = current_task

        static_prefix, _dyn, full_prompt = build_kv_cached_completion_prompt(
            profile=profile,
            compressed=ctx,
            retrieved=retrieved,
            surface=surface,
            draft_prefix=draft_prefix,
            model_spec=self._model,
            static_anchors=static_anchors,
        )

        target_words = int(round(profile.voice.median_words or profile.voice.avg_words or 9.0))
        max_tok = max(18, min(34, int(math.ceil(target_words * 1.75)) + 8))

        payload = {
            "prompt": full_prompt,
            "n_predict": max_tok,
            "stop": ["\n", "\r", "<|im_end|>", "<|endoftext|>"],
            "temperature": max(0.05, min(0.85, temperature)),
            "top_p": 0.85,
            "min_p": 0.08,
            "repeat_penalty": 1.12,
            "id_slot": 0,
            "cache_prompt": True,
            "stream": True,
        }

        t0 = time.perf_counter()
        ttft_ms = 0.0
        parts: list[str] = []
        timings: dict = {}

        async with self._gen_lock:
            async with client.stream("POST", "/completion", json=payload, timeout=20.0) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    tok = chunk.get("content") or ""
                    if tok:
                        if not parts:
                            ttft_ms = (time.perf_counter() - t0) * 1000.0
                        parts.append(tok)
                        partial = "".join(parts).strip()
                        if partial:
                            yield (
                                "delta",
                                {
                                    "token": tok,
                                    "partial": partial,
                                    "request_seq": request_seq,
                                    "scope": scope,
                                    "target_window_id": target_window_id,
                                },
                            )
                    if chunk.get("timings"):
                        timings = chunk["timings"]
                    if chunk.get("stop"):
                        break

        latency_ms = (time.perf_counter() - t0) * 1000.0
        if self._active_gen_task is current_task:
            self._active_gen_task = None

        raw_content = "".join(parts)
        self._warmed_prefix_hash = f"{self._model.id}:{hash(static_prefix)}"

        fallback_p = fallback_response.primary if fallback_response is not None else ""
        fallback_i = fallback_response.intent if fallback_response is not None else "refine"

        primary, intent, raw_cleaned, rejected = sanitize_single_line_prediction(
            raw_content,
            profile,
            surface,
            assistant_echo=ctx.latest_assistant,
            previous_user_prompt=ctx.previous_user_prompt,
            retrieved=retrieved,
            signals=ctx.signals,
            dismissed=dismissed,
            draft_prefix=draft_prefix,
            fallback_primary=fallback_p,
            fallback_intent=fallback_i,
            static_anchors=static_anchors,
        )

        # Free <0.5ms intent-diversified alternates (zero LLM tokens wasted!).
        if rejected and fallback_response is not None and fallback_response.alternates:
            alternates = list(fallback_response.alternates)
        else:
            alternates = generate_diverse_alternates(
                primary,
                intent,
                list(tier0_candidates or []),
                profile,
                ctx.signals,
                previous_user_prompt=ctx.previous_user_prompt,
            )

        prompt_n = int(timings.get("prompt_n") or 0)
        cache_n = int(timings.get("cache_n") or 0)
        total_prompt = prompt_n + cache_n
        cache_hit_ratio = round(cache_n / total_prompt, 3) if total_prompt > 0 else 0.0

        # Avoid disk stat() on every prediction: cache model size_mb at init/switch.
        model_size_mb = self._model.size_mb
        ttfa_ms = fallback_response.telemetry.ttfa_ms if fallback_response is not None else (ttft_ms or latency_ms)

        telemetry = PredictionTelemetry(
            model_id=self._model.id,
            model_name=self._model.name,
            model_size_mb=model_size_mb,
            mobile_ram_mb=self._model.mobile_ram_mb,
            latency_ms=round(latency_ms, 1),
            ttfa_ms=round(ttfa_ms, 2),
            ttft_ms=round(ttft_ms or latency_ms, 1),
            retrieval_ms=round(retrieval_ms, 2),
            prompt_ms=round(float(timings.get("prompt_ms") or 0.0), 1),
            predicted_ms=round(float(timings.get("predicted_ms") or 0.0), 1),
            tokens_per_sec=round(float(timings.get("predicted_per_second") or 0.0), 1),
            prompt_tokens=prompt_n,
            cached_tokens=cache_n,
            cache_hit_ratio=cache_hit_ratio,
            predicted_tokens=int(timings.get("predicted_n") or len(parts)),
            tier="llm",
            engine="llama.cpp",
            engine_state="ready",
            local_only=True,
        )

        yield (
            "final",
            PredictResponse(
                primary=primary,
                alternates=alternates,
                intent=intent,
                surface=surface,
                profile_id=profile.id,
                profile_name=profile.name,
                matched_cues=_extract_matched_cues(profile, primary, retrieved, ctx),
                retrieved_examples=retrieved,
                telemetry=telemetry,
                context=ctx.to_telemetry(),
                raw_cleaned=raw_cleaned,
                prediction_id=f"p-{uuid.uuid4().hex[:10]}",
                request_seq=request_seq,
                tier="llm",
                scope=scope,
                target_window_id=target_window_id,
            ),
        )

    async def predict(
        self,
        *,
        profile: StyleProfile,
        retrieved: list[RetrievedExample],
        messages: list[ChatMessage],
        surface: SurfaceType,
        draft_prefix: str = "",
        temperature: float = 0.25,
        compressed: CompressedThreadContext | None = None,
        dismissed: list[str] | None = None,
        static_anchors: list[str] | None = None,
        fallback_response: PredictResponse | None = None,
        tier0_candidates: list[Candidate] | None = None,
        retrieval_ms: float = 0.0,
        request_seq: int = 0,
        scope: str = "api",
        target_window_id: str | None = None,
    ) -> PredictResponse:
        final_resp: PredictResponse | None = None
        async for ev_type, payload in self.predict_stream(
            profile=profile,
            retrieved=retrieved,
            messages=messages,
            surface=surface,
            draft_prefix=draft_prefix,
            temperature=temperature,
            compressed=compressed,
            dismissed=dismissed,
            static_anchors=static_anchors,
            fallback_response=fallback_response,
            tier0_candidates=tier0_candidates,
            retrieval_ms=retrieval_ms,
            request_seq=request_seq,
            scope=scope,
            target_window_id=target_window_id,
        ):
            if ev_type == "final" and isinstance(payload, PredictResponse):
                final_resp = payload
        if final_resp is None:
            if fallback_response is not None:
                return fallback_response
            raise RuntimeError("llama-server returned no final prediction")
        return final_resp
