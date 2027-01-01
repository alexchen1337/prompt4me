"""Local llama-server subprocess engine for prompt4me."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time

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
from .prompt_builder import (
    PREDICTION_JSON_SCHEMA,
    build_prediction_messages,
    sanitize_prediction,
)


def _extract_matched_cues(
    profile: StyleProfile,
    primary: str,
    retrieved: list[RetrievedExample],
    ctx: CompressedThreadContext,
) -> list[str]:
    cues: list[str] = [ctx.turn_stage_label]
    if profile.voice.casing == "lowercase":
        cues.append("lowercase")
    elif profile.voice.casing == "sentence":
        cues.append("sentence case")
    if profile.voice.trailing_punctuation == "none":
        cues.append("no period")
    for phrase in profile.signature_phrases:
        clean_p = phrase.strip().rstrip(",.").lower()
        if clean_p and clean_p in primary.lower():
            cues.append(f'"{clean_p}"')
            break
    if retrieved and retrieved[0].score > 0.3:
        cues.append(f"matched {len(retrieved)} past")
    return cues[:5]


class LlamaServerEngine(InferenceEngine):
    def __init__(self, settings: Settings, initial_model_id: str | None = None) -> None:
        self.settings = settings
        self._model: ModelSpec = get_model_spec(initial_model_id or settings.default_model_id)
        self._proc: subprocess.Popen | None = None
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._started_at: float = 0.0

    @property
    def active_model(self) -> ModelSpec:
        return self._model

    def _build_env(self) -> dict[str, str]:
        import sys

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

    async def _spawn_model(self, spec: ModelSpec) -> None:
        if not self.settings.llama_server_bin.exists():
            raise FileNotFoundError(
                f"llama-server not found at {self.settings.llama_server_bin}. Run `prompt4me setup` first."
            )
        model_path = spec.path_in(self.settings.models_dir)
        if not model_path.exists():
            raise FileNotFoundError(
                f"Model file not found at {model_path}. Run `prompt4me setup --models {spec.id}` first."
            )

        await self._terminate_proc()

        cmd = [
            str(self.settings.llama_server_bin),
            "-m",
            str(model_path),
            "--host",
            self.settings.llama_host,
            "--port",
            str(self.settings.llama_port),
            "-c",
            str(self.settings.context_size),
            "-t",
            str(self.settings.threads),
            "--log-disable",
        ]
        if spec.disable_thinking:
            cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])

        popen_kwargs: dict = {
            "env": self._build_env(),
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        self._proc = subprocess.Popen(cmd, **popen_kwargs)
        self._model = spec

        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.settings.llama_base_url, timeout=30.0)

        # Poll /health until ready (typically 0.5-2.5s for sub-1B Q4_K_M models).
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early with code {self._proc.returncode}")
            try:
                resp = await self._client.get("/health", timeout=1.0)
                if resp.status_code == 200:
                    self._started_at = time.time()
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
        raise TimeoutError(f"Timed out waiting for llama-server to load {spec.id}")

    async def _terminate_proc(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                await asyncio.to_thread(self._proc.wait, 5.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                await asyncio.to_thread(self._proc.wait, 2.0)
        self._proc = None

    async def start(self) -> None:
        async with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            await self._spawn_model(self._model)

    async def stop(self) -> None:
        async with self._lock:
            await self._terminate_proc()
            if self._client is not None:
                await self._client.aclose()
                self._client = None

    async def switch_model(self, model_id: str) -> ModelSpec:
        spec = get_model_spec(model_id)
        async with self._lock:
            if spec.id == self._model.id and self._proc is not None and self._proc.poll() is None:
                return spec
            await self._spawn_model(spec)
            return spec

    async def health(self) -> dict:
        running = self._proc is not None and self._proc.poll() is None
        llama_ok = False
        if running and self._client is not None:
            try:
                r = await self._client.get("/health", timeout=1.0)
                llama_ok = r.status_code == 200
            except httpx.HTTPError:
                llama_ok = False
        return {
            "status": "ok" if llama_ok else "degraded",
            "engine": "llama.cpp",
            "running": running,
            "model": self._model.to_dict(self.settings.models_dir, active_model_id=self._model.id),
            "started_at": self._started_at,
            "local_only": True,
        }

    async def predict(
        self,
        *,
        profile: StyleProfile,
        retrieved: list[RetrievedExample],
        messages: list[ChatMessage],
        surface: SurfaceType,
        draft_prefix: str = "",
        temperature: float = 0.35,
        compressed: CompressedThreadContext | None = None,
    ) -> PredictResponse:
        ctx = compressed or compress_conversation(messages, draft_prefix=draft_prefix)
        async with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                await self._spawn_model(self._model)
            assert self._client is not None

            prompt_msgs = build_prediction_messages(
                profile=profile,
                retrieved=retrieved,
                messages=messages,
                surface=surface,
                draft_prefix=draft_prefix,
                compressed=ctx,
            )
            assistant_echo = ctx.latest_assistant or next(
                (m.content for m in reversed(messages) if m.role == "assistant" and m.content.strip()),
                "",
            )

            payload: dict = {
                "messages": prompt_msgs,
                "temperature": max(0.1, min(1.0, temperature)),
                "top_p": 0.9,
                "max_tokens": 110,
                "cache_prompt": True,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "prompt4me_prediction",
                        "strict": True,
                        "schema": PREDICTION_JSON_SCHEMA,
                    },
                },
            }
            if self._model.disable_thinking:
                payload["chat_template_kwargs"] = {"enable_thinking": False}

            t0 = time.perf_counter()
            resp = await self._client.post("/v1/chat/completions", json=payload, timeout=30.0)
            resp.raise_for_status()
            latency_ms = (time.perf_counter() - t0) * 1000.0
            data = resp.json()

        raw_content = data["choices"][0]["message"].get("content") or ""
        timings = data.get("timings") or {}
        primary, alternates, intent, raw_cleaned = sanitize_prediction(
            raw_content,
            profile,
            surface,
            assistant_echo=assistant_echo,
            previous_user_prompt=ctx.previous_user_prompt,
            turn_stage=ctx.turn_stage,
        )

        model_dict = self._model.to_dict(self.settings.models_dir, active_model_id=self._model.id)
        telemetry = PredictionTelemetry(
            model_id=self._model.id,
            model_name=self._model.name,
            model_size_mb=model_dict["size_mb"],
            mobile_ram_mb=self._model.mobile_ram_mb,
            latency_ms=round(latency_ms, 1),
            prompt_ms=round(float(timings.get("prompt_ms") or 0.0), 1),
            predicted_ms=round(float(timings.get("predicted_ms") or 0.0), 1),
            tokens_per_sec=round(float(timings.get("predicted_per_second") or 0.0), 1),
            prompt_tokens=int(timings.get("prompt_n") or 0),
            cached_tokens=int(timings.get("cache_n") or 0),
            predicted_tokens=int(timings.get("predicted_n") or 0),
            engine="llama.cpp",
            local_only=True,
        )

        return PredictResponse(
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
        )
