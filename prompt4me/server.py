"""FastAPI local daemon for prompt4me (Multi-Tier Instant + Streaming SSE + Scoped WS + Security)."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import secrets
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .adapters import (
    DesktopController,
    clipboard_text_to_messages,
    list_adapters,
    normalize_web_messages,
    parse_antigravity_transcript_messages,
    terminal_output_to_messages,
)
from .config import WEB_DIR, Settings, load_settings
from .engine import LlamaServerEngine
from .engine.context_compressor import compress_conversation
from .engine.instant_predictor import predict_instant
from .engine.prediction_cache import PredictionCache
from .engine.prompt_builder import build_kv_cached_completion_prompt
from .models import list_model_specs
from .personalization import (
    SAMPLE_ANTIGRAVITY_TRANSCRIPT,
    SAMPLE_CLAUDE_DNA_OUTPUT,
    STYLE_EXTRACTOR_META_PROMPT,
    LocalStore,
    build_bookmarklet,
    build_console_snippet,
    discover_sources,
    harvest_ssh_hosts,
    inspect_claude_code_retention,
    parse_style_dna_payload,
    protect_claude_code_history,
)
from .schemas import (
    AntigravityIngestRequest,
    ClaudeRetentionProtectRequest,
    ClipboardIngestRequest,
    FeedbackRequest,
    HarvestScanRequest,
    HistoryImportRequest,
    ModelSelectRequest,
    PredictRequest,
    PredictResponse,
    ProfileSelectRequest,
    SshHarvestRequest,
    StyleDnaImportRequest,
    WebSyncIngestRequest,
)


def _is_local_origin(origin: str) -> bool:
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
        host = (parsed.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _is_allowed_transcript_path(p: Path) -> bool:
    try:
        resolved = p.resolve()
        gemini_root = (Path.home() / ".gemini").resolve()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        return resolved.is_relative_to(gemini_root) or resolved.is_relative_to(tmp_root)
    except Exception:
        return False


class OverlayBroadcaster:
    """Non-blocking per-client bounded-queue WebSocket broadcaster with dead-client pruning."""

    def __init__(self, max_queue: int = 32) -> None:
        self._max_queue = max_queue
        self._clients: dict[WebSocket, tuple[asyncio.Queue[str], asyncio.Task]] = {}

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._max_queue)
        writer = asyncio.create_task(self._writer(ws, queue))
        self._clients[ws] = (queue, writer)

    async def _writer(self, ws: WebSocket, queue: asyncio.Queue[str]) -> None:
        try:
            while True:
                msg = await queue.get()
                await asyncio.wait_for(ws.send_text(msg), timeout=2.0)
        except Exception:
            self.disconnect(ws)

    def disconnect(self, ws: WebSocket) -> None:
        entry = self._clients.pop(ws, None)
        if entry is not None:
            _q, writer = entry
            if not writer.done():
                writer.cancel()

    async def send_direct(self, ws: WebSocket, event_type: str, payload: dict) -> None:
        entry = self._clients.get(ws)
        if entry is None:
            return
        q, _ = entry
        msg = json.dumps({"event": event_type, "data": payload})
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass

    async def broadcast(self, event_type: str, payload: dict) -> None:
        if not self._clients:
            return
        message = json.dumps({"event": event_type, "data": payload})
        for ws, (q, _writer) in list(self._clients.items()):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                self.disconnect(ws)


def create_app(settings: Settings | None = None, start_engine: bool = True) -> FastAPI:
    cfg = settings or load_settings()
    cfg.ensure_dirs()

    store = LocalStore(cfg.db_path)
    engine = LlamaServerEngine(cfg)
    cache = PredictionCache()
    broadcaster = OverlayBroadcaster()
    boot_id = uuid.uuid4().hex[:10]
    sync_token = os.environ.get("PROMPT4ME_SYNC_TOKEN") or secrets.token_urlsafe(24)
    workspace_name = os.environ.get("PROMPT4ME_WORKSPACE") or Path.cwd().name or "prompt4me"
    desktop_holder: dict[str, DesktopController] = {}
    bg_tasks: set[asyncio.Task] = set()

    def _track_task(coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        bg_tasks.add(t)
        t.add_done_callback(bg_tasks.discard)
        return t

    def _static_anchors(profile_id: str) -> list[str]:
        examples = store.get_examples(profile_id)
        if not examples:
            return []
        steer = next((e.user_followup for e in examples if e.turn_stage == "early_steer"), "")
        verify = next((e.user_followup for e in examples if e.turn_stage in ("mid_verify", "late_ship")), "")
        return [a for a in (steer, verify) if a][:2]

    async def _warm_active_profile() -> None:
        try:
            if engine.state != "ready":
                return
            profile = store.get_profile()
            anchors = _static_anchors(profile.id)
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
        except Exception:
            pass

    async def _boot_engine_bg() -> None:
        try:
            await engine.start()
            await broadcaster.broadcast("engine_state", await engine.health())
            await _warm_active_profile()
        except Exception as exc:
            print(f"[prompt4me] Running on Tier-0 Instant (local LLM unavailable: {exc})", flush=True)
            await broadcaster.broadcast("engine_state", await engine.health())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_engine:
            # Non-blocking startup: daemon serves Tier-0 Instant (<10ms) immediately while LLM warms!
            _track_task(_boot_engine_bg())
        if os.environ.get("PROMPT4ME_DESKTOP_WATCHERS") == "1" and "ctrl" in desktop_holder:
            await desktop_holder["ctrl"].start(
                clipboard=True,
                tmux=True,
                antigravity_transcript=os.environ.get("PROMPT4ME_ANTIGRAVITY_TRANSCRIPT") or None,
                antigravity_enabled=True,
                agent_logs=True,
            )
        yield
        for t in list(bg_tasks):
            t.cancel()
        if "ctrl" in desktop_holder:
            await desktop_holder["ctrl"].stop()
        if start_engine:
            await engine.stop()

    app = FastAPI(
        title="prompt4me",
        description="Zero-API-key, surface-agnostic local follow-up prompt predictor.",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.store = store
    app.state.engine = engine
    app.state.cache = cache
    app.state.broadcaster = broadcaster
    app.state.sync_token = sync_token

    @app.middleware("http")
    async def security_and_cors_middleware(request: Request, call_next):
        origin = request.headers.get("origin", "")
        path = request.url.path
        is_web_ingest = path == "/api/v1/harvest/web-ingest"
        is_web_sync_route = path in ("/api/v1/harvest/web-ingest", "/api/v1/harvest/synced-ids")
        is_privileged = path.startswith("/api/v1/desktop/") or path.startswith("/api/v1/adapters/")

        # Reject cross-origin requests from arbitrary web pages to privileged OS injection/file endpoints.
        if is_privileged and origin and not _is_local_origin(origin):
            return JSONResponse(status_code=403, content={"detail": "Cross-origin access denied for local OS endpoint."})

        # Handle CORS preflight explicitly.
        if request.method == "OPTIONS":
            headers: dict[str, str] = {}
            if is_web_sync_route:
                headers["Access-Control-Allow-Origin"] = origin or "*"
                headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
                headers["Access-Control-Allow-Headers"] = "Content-Type, X-Prompt4Me-Sync-Token"
                headers["Access-Control-Allow-Private-Network"] = "true"
                headers["Vary"] = "Origin"
                return JSONResponse(status_code=204, content=None, headers=headers)
            if origin and _is_local_origin(origin):
                headers["Access-Control-Allow-Origin"] = origin
                headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
                headers["Access-Control-Allow-Headers"] = "Content-Type, X-Prompt4Me-Sync-Token"
                headers["Vary"] = "Origin"
                return JSONResponse(status_code=204, content=None, headers=headers)
            return JSONResponse(status_code=403, content={"detail": "Origin not allowed"})

        # Cap body size on web-ingest to 25 MB for large all-time batches.
        if is_web_ingest:
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > 25 * 1024 * 1024:
                return JSONResponse(status_code=413, content={"detail": "Payload too large (max 25 MB)."})

        response = await call_next(request)
        if is_web_sync_route:
            response.headers["Access-Control-Allow-Origin"] = origin or "*"
            response.headers["Access-Control-Allow-Private-Network"] = "true"
            response.headers["Vary"] = "Origin"
        elif origin and _is_local_origin(origin):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    def _normalize_msgs(req: PredictRequest):
        if req.surface == "terminal":
            messages = [
                m
                if m.role != "assistant"
                else m.model_copy(update={"content": terminal_output_to_messages(m.content)[0].content})
                for m in req.messages
                if m.content.strip()
            ]
        else:
            messages = normalize_web_messages(req.messages, req.surface)
        return messages

    def _prepare_instant(req: PredictRequest, *, target_window_id: str | None = None):
        profile = store.get_profile(req.profile_id)
        messages = _normalize_msgs(req)
        if not messages:
            raise HTTPException(status_code=400, detail="Provide at least one message for prediction.")
        ctx = compress_conversation(messages, draft_prefix=req.draft_prefix, surface=req.surface)
        model_id = req.model_id or engine.active_model.id

        # Tier-0A exact/near-dup cache check (<0.3ms).
        if not req.bypass_cache:
            t_c = time.perf_counter()
            cached = cache.get(
                profile_id=profile.id,
                store_version=store.cache_version,
                surface=req.surface,
                turn_stage=ctx.effective_stage,
                latest_assistant=ctx.latest_assistant,
                prior_user_prompt=ctx.previous_user_prompt,
                draft_prefix=req.draft_prefix,
                model_id=model_id,
            )
            if cached is not None:
                hit_ms = (time.perf_counter() - t_c) * 1000.0
                # If caller requested instant/hybrid OR cached item is already LLM-refined, return cache hit immediately!
                if req.mode in ("instant", "hybrid") or cached.tier == "llm" or engine.state != "ready":
                    hit_tel = cached.telemetry.model_copy(
                        update={
                            "latency_ms": round(hit_ms, 2),
                            "ttfa_ms": round(hit_ms, 2),
                            "ttft_ms": round(hit_ms, 2),
                            "tier": "cache",
                            "engine": "tier0-cache",
                            "engine_state": engine.state,
                        }
                    )
                    hit_resp = cached.model_copy(
                        update={
                            "telemetry": hit_tel,
                            "tier": "cache",
                            "prediction_id": f"c-{uuid.uuid4().hex[:10]}",
                            "request_seq": req.request_seq,
                            "scope": req.scope,
                            "target_window_id": target_window_id,
                        }
                    )
                    return profile, messages, ctx, [], [], hit_resp, True

        # Tier-0B personalized instant local predictor (<5ms).
        index = store.get_retriever_index(profile.id)
        instant_resp, retrieved, cands = predict_instant(
            profile=profile,
            index=index,
            messages=messages,
            surface=req.surface,
            draft_prefix=req.draft_prefix,
            model_id=engine.active_model.id,
            model_name=engine.active_model.name,
            model_size_mb=engine.active_model.size_mb,
            mobile_ram_mb=engine.active_model.mobile_ram_mb,
            engine_state=engine.state,
            compressed=ctx,
            request_seq=req.request_seq,
            scope=req.scope,
            target_window_id=target_window_id,
        )
        return profile, messages, ctx, retrieved, cands, instant_resp, False

    def _run_instant_sync(req: PredictRequest, *, target_window_id: str | None = None) -> PredictResponse:
        _, _, _, _, _, resp, _ = _prepare_instant(req, target_window_id=target_window_id)
        return resp

    async def _run_prediction(req: PredictRequest) -> PredictResponse:
        if req.model_id and req.model_id != engine.active_model.id:
            await engine.switch_model(req.model_id)
            _track_task(_warm_active_profile())

        profile, messages, ctx, retrieved, cands, tier0_resp, cache_hit = _prepare_instant(req)
        if cache_hit or req.mode == "instant" or engine.state != "ready":
            if not cache_hit and req.mode == "instant":
                cache.put(
                    profile_id=profile.id,
                    store_version=store.cache_version,
                    surface=req.surface,
                    turn_stage=ctx.effective_stage,
                    latest_assistant=ctx.latest_assistant,
                    prior_user_prompt=ctx.previous_user_prompt,
                    draft_prefix=req.draft_prefix,
                    model_id=engine.active_model.id,
                    response=tier0_resp,
                )
            return tier0_resp

        dismissed = store.get_dismissed_followups(profile.id)
        anchors = _static_anchors(profile.id)
        try:
            prediction = await engine.predict(
                profile=profile,
                retrieved=retrieved,
                messages=messages,
                surface=req.surface,
                draft_prefix=req.draft_prefix,
                temperature=req.temperature,
                compressed=ctx,
                dismissed=dismissed,
                static_anchors=anchors,
                fallback_response=tier0_resp,
                tier0_candidates=cands,
                retrieval_ms=tier0_resp.telemetry.retrieval_ms,
                request_seq=req.request_seq,
                scope=req.scope,
            )
        except Exception:
            return tier0_resp

        cache.put(
            profile_id=profile.id,
            store_version=store.cache_version,
            surface=req.surface,
            turn_stage=ctx.effective_stage,
            latest_assistant=ctx.latest_assistant,
            prior_user_prompt=ctx.previous_user_prompt,
            draft_prefix=req.draft_prefix,
            model_id=engine.active_model.id,
            response=prediction,
        )
        return prediction

    @app.get("/api/v1/health")
    async def health() -> dict:
        eng_health = await engine.health()
        profile = store.get_profile()
        return {
            "status": "ok",
            "version": "0.2.0",
            "boot_id": boot_id,
            "workspace_name": workspace_name,
            "engine": eng_health,
            "active_profile": {
                "id": profile.id,
                "name": profile.name,
                "handle": profile.handle,
                "source": profile.source,
            },
            "stats": store.stats(profile.id),
            "ws_clients": broadcaster.client_count,
        }

    @app.get("/api/v1/onboarding/status")
    async def onboarding_status() -> dict:
        sources = await asyncio.to_thread(discover_sources, include_downloads=True)
        total_files = sum(int(s.get("file_count") or s.get("count") or 0) for s in sources)
        eng_health = await engine.health()
        return {
            "is_seeded_only": store.is_seeded_only(),
            "discovered_sources": sources,
            "total_files_found": total_files,
            "engine_state": eng_health["state"],
            "workspace_name": workspace_name,
            "os_user": os.environ.get("USERNAME") or os.environ.get("USER") or "Me",
        }

    @app.post("/api/v1/predict", response_model=PredictResponse)
    async def predict(req: PredictRequest) -> PredictResponse:
        return await _run_prediction(req)

    @app.post("/api/v1/predict/stream")
    async def predict_stream(req: PredictRequest, request: Request) -> StreamingResponse:
        if req.model_id and req.model_id != engine.active_model.id:
            await engine.switch_model(req.model_id)
            _track_task(_warm_active_profile())

        profile, messages, ctx, retrieved, cands, tier0_resp, cache_hit = _prepare_instant(req)

        async def _sse():
            # Frame 1: immediate Tier-0A cache or Tier-0B instant suggestion (<10ms!).
            yield f"event: instant\ndata: {tier0_resp.model_dump_json()}\n\n"
            if cache_hit and tier0_resp.tier == "cache" and req.mode != "llm" and tier0_resp.telemetry.cached_tokens >= 0:
                # If cached response was already refined by LLM, skip redundant decode!
                if tier0_resp.telemetry.prompt_tokens > 0 or req.mode == "instant":
                    yield f"event: final\ndata: {tier0_resp.model_dump_json()}\n\n"
                    return
            if req.mode == "instant" or engine.state != "ready":
                yield f"event: final\ndata: {tier0_resp.model_dump_json()}\n\n"
                return

            dismissed = store.get_dismissed_followups(profile.id)
            anchors = _static_anchors(profile.id)
            try:
                async for ev_type, payload in engine.predict_stream(
                    profile=profile,
                    retrieved=retrieved,
                    messages=messages,
                    surface=req.surface,
                    draft_prefix=req.draft_prefix,
                    temperature=req.temperature,
                    compressed=ctx,
                    dismissed=dismissed,
                    static_anchors=anchors,
                    fallback_response=tier0_resp,
                    tier0_candidates=cands,
                    retrieval_ms=tier0_resp.telemetry.retrieval_ms,
                    request_seq=req.request_seq,
                    scope=req.scope,
                ):
                    if await request.is_disconnected():
                        engine.cancel_active_generation()
                        return
                    if ev_type == "delta":
                        yield f"event: delta\ndata: {json.dumps(payload)}\n\n"
                    elif ev_type == "final" and isinstance(payload, PredictResponse):
                        cache.put(
                            profile_id=profile.id,
                            store_version=store.cache_version,
                            surface=req.surface,
                            turn_stage=ctx.effective_stage,
                            latest_assistant=ctx.latest_assistant,
                            prior_user_prompt=ctx.previous_user_prompt,
                            draft_prefix=req.draft_prefix,
                            model_id=engine.active_model.id,
                            response=payload,
                        )
                        yield f"event: final\ndata: {payload.model_dump_json()}\n\n"
            except asyncio.CancelledError:
                return
            except Exception:
                yield f"event: final\ndata: {tier0_resp.model_dump_json()}\n\n"

        return StreamingResponse(
            _sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/feedback")
    async def feedback(req: FeedbackRequest) -> dict:
        result = await asyncio.to_thread(
            store.record_feedback,
            profile_id=req.profile_id,
            surface=req.surface,
            action=req.action,
            assistant_context=req.assistant_context,
            predicted_text=req.predicted_text,
            final_text=req.final_text,
            turn_number=req.turn_number,
            prior_user_prompt=req.prior_user_prompt,
        )
        cache.invalidate_profile(result["profile_id"])
        await broadcaster.broadcast("feedback", result)
        return result

    @app.get("/api/v1/profile")
    async def get_profile() -> dict:
        active = store.get_profile()
        all_profiles = store.list_profiles()
        return {
            "active": active.model_dump(),
            "stats": store.stats(active.id),
            "profiles": [
                {
                    "id": p.id,
                    "name": p.name,
                    "handle": p.handle,
                    "tagline": p.tagline,
                    "source": p.source,
                    "casing": p.voice.casing,
                    "avg_words": p.voice.avg_words,
                    "example_count": store.count_examples(p.id),
                    "active": p.id == active.id,
                }
                for p in all_profiles
            ],
        }

    @app.post("/api/v1/profile/select")
    async def select_profile(req: ProfileSelectRequest) -> dict:
        try:
            active = await asyncio.to_thread(store.set_active_profile, req.profile_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        payload = {"active": active.model_dump(), "stats": store.stats(active.id)}
        _track_task(_warm_active_profile())
        await broadcaster.broadcast("profile_changed", payload)
        return payload

    @app.get("/api/v1/profile/examples")
    async def get_examples(profile_id: str | None = None) -> dict:
        profile = store.get_profile(profile_id)
        examples = store.get_examples(profile.id)
        return {
            "profile_id": profile.id,
            "count": len(examples),
            "examples": [ex.model_dump() for ex in examples],
        }

    @app.get("/api/v1/meta-prompt")
    async def get_meta_prompt() -> dict:
        return {
            "schema": "prompt4me-dna-v1",
            "prompt": STYLE_EXTRACTOR_META_PROMPT,
            "sample_output": SAMPLE_CLAUDE_DNA_OUTPUT,
            "sample_antigravity_transcript": SAMPLE_ANTIGRAVITY_TRANSCRIPT,
        }

    @app.post("/api/v1/profile/import-dna")
    async def import_dna(req: StyleDnaImportRequest) -> dict:
        try:
            profile, examples = parse_style_dna_payload(req.raw_text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        saved = await asyncio.to_thread(store.save_dna_profile, profile, examples, req.activate)
        cache.invalidate_profile(saved.id)
        _track_task(_warm_active_profile())
        payload = {
            "profile": saved.model_dump(),
            "examples_imported": len(examples),
            "total_examples": store.count_examples(saved.id),
            "activated": req.activate,
        }
        await broadcaster.broadcast("dna_imported", payload)
        return payload

    @app.post("/api/v1/profile/import-history")
    async def import_history(req: HistoryImportRequest) -> dict:
        def _do_import():
            payload_content: str | bytes = (
                base64.b64decode(req.content) if req.encoding == "base64" else req.content
            )
            return store.import_history(
                filename=req.filename,
                content=payload_content,
                profile_id=req.profile_id,
                create_new_profile=req.create_new_profile,
                new_profile_name=req.new_profile_name,
            )

        try:
            result = await asyncio.to_thread(_do_import)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cache.invalidate_profile(result["profile_id"])
        _track_task(_warm_active_profile())
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("history_imported", result)
        return result

    @app.get("/api/v1/harvest/discover")
    async def harvest_discover(include_downloads: bool = True) -> dict:
        sources = await asyncio.to_thread(discover_sources, include_downloads=include_downloads)
        return {"sources": sources}

    @app.post("/api/v1/harvest/scan")
    async def harvest_scan(req: HarvestScanRequest) -> dict:
        # Prevent silently polluting seeded @alex persona when user didn't pick a target profile.
        create_new = req.create_new_profile
        target_pid = req.profile_id
        new_name = req.new_profile_name
        if not create_new and not target_pid:
            active = store.get_profile()
            if active.source == "seeded":
                create_new = True
                new_name = new_name or (os.environ.get("USERNAME") or os.environ.get("USER") or "Me")

        result = await asyncio.to_thread(
            store.harvest_machine,
            req.sources,
            include_downloads=req.include_downloads,
            extra_dirs=[Path(d) for d in req.extra_dirs] if req.extra_dirs else None,
            profile_id=target_pid,
            create_new_profile=create_new,
            new_profile_name=new_name,
            max_pairs=req.max_pairs,
        )
        cache.invalidate_profile(result["profile_id"])
        _track_task(_warm_active_profile())
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("history_imported", result)
        return result

    @app.get("/api/v1/harvest/synced-ids")
    async def harvest_synced_ids(request: Request, source: str = "generic_web") -> dict:
        origin = request.headers.get("origin", "")
        if origin and not _is_local_origin(origin):
            provided = request.headers.get("x-prompt4me-sync-token", "")
            if not provided or not hmac.compare_digest(provided, sync_token):
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing X-Prompt4Me-Sync-Token.",
                )
        ids = await asyncio.to_thread(store.get_synced_conversation_ids, source)
        return {"source": source, "ids": ids, "count": len(ids)}

    @app.get("/api/v1/harvest/claude-retention")
    async def harvest_claude_retention() -> dict:
        data = await asyncio.to_thread(inspect_claude_code_retention)
        data["sync_summary"] = await asyncio.to_thread(store.get_synced_summary)
        return data

    @app.post("/api/v1/harvest/protect-claude-retention")
    async def harvest_protect_claude_retention(req: ClaudeRetentionProtectRequest) -> dict:
        try:
            return await asyncio.to_thread(protect_claude_code_history, req.days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/harvest/ssh")
    async def harvest_ssh(req: SshHarvestRequest) -> dict:
        hosts = [h.strip() for h in (req.hosts or []) if h and h.strip()]
        if not hosts:
            raise HTTPException(status_code=400, detail="Provide at least one SSH host (e.g. user@server).")
        create_new = req.create_new_profile
        target_pid = req.profile_id
        new_name = req.new_profile_name
        if not create_new and not target_pid:
            active = store.get_profile()
            if active.source == "seeded":
                create_new = True
                new_name = new_name or (os.environ.get("USERNAME") or os.environ.get("USER") or "Me")

        bundle = await asyncio.to_thread(harvest_ssh_hosts, hosts)
        result = await asyncio.to_thread(
            store.import_extracted_pairs,
            bundle.pairs,
            format_detected="ssh_harvest",
            conversations_scanned=bundle.total_conversations,
            opening_prompts_skipped=bundle.total_opening_skipped,
            source_tag="ssh",
            profile_id=target_pid,
            create_new_profile=create_new,
            new_profile_name=new_name,
            max_pairs=req.max_pairs,
        )
        result["sources_report"] = bundle.sources_report
        result["total_files_scanned"] = bundle.total_files_scanned
        result["errors"] = bundle.errors[:20]
        cache.invalidate_profile(result["profile_id"])
        _track_task(_warm_active_profile())
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("history_imported", result)
        return result

    @app.post("/api/v1/harvest/web-ingest")
    async def harvest_web_ingest(req: WebSyncIngestRequest, request: Request) -> dict:
        origin = request.headers.get("origin", "")
        if origin and not _is_local_origin(origin):
            provided = request.headers.get("x-prompt4me-sync-token", "")
            if not provided or not hmac.compare_digest(provided, sync_token):
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing X-Prompt4Me-Sync-Token. Re-copy the Web Extractor snippet from prompt4me Studio.",
                )
        try:
            raw = req.raw_payload if req.raw_payload else req.model_dump(by_alias=True)
            result = await asyncio.to_thread(
                store.import_web_sync,
                raw,
                profile_id=req.profile_id,
                create_new_profile=req.create_new_profile,
                new_profile_name=req.new_profile_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cache.invalidate_profile(result["profile_id"])
        _track_task(_warm_active_profile())
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("web_sync_imported", result)
        return result

    @app.get("/api/v1/harvest/web-extractor")
    async def harvest_web_extractor(max_conversations: int = 0) -> dict:
        daemon_url = cfg.daemon_base_url
        return {
            "daemon_url": daemon_url,
            "ingest_url": f"{daemon_url}/api/v1/harvest/web-ingest",
            "script_url": f"{daemon_url}/web-extractor.js",
            "console_snippet": build_console_snippet(
                daemon_url=daemon_url,
                max_conversations=max_conversations,
                sync_token=sync_token,
            ),
            "bookmarklet": build_bookmarklet(
                daemon_url=daemon_url,
                max_conversations=max_conversations,
                sync_token=sync_token,
            ),
            "supported_sites": [
                "claude.ai",
                "chatgpt.com",
                "gemini.google.com",
                "perplexity.ai",
                "grok.com",
                "chat.deepseek.com",
                "any web chat",
            ],
        }

    @app.get("/api/v1/models")
    async def list_models() -> dict:
        active_id = engine.active_model.id
        return {
            "active_model_id": active_id,
            "models": [spec.to_dict(cfg.models_dir, active_model_id=active_id) for spec in list_model_specs()],
        }

    @app.post("/api/v1/models/select")
    async def select_model(req: ModelSelectRequest) -> dict:
        try:
            spec = await engine.switch_model(req.model_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _track_task(_warm_active_profile())
        payload = {"active_model_id": spec.id, "model": spec.to_dict(cfg.models_dir, active_model_id=spec.id)}
        await broadcaster.broadcast("model_changed", payload)
        return payload

    desktop = DesktopController(
        run_prediction=_run_prediction,
        run_instant_prediction=_run_instant_sync,
        record_feedback=store.record_feedback,
        broadcast=broadcaster.broadcast,
        on_web_sync=store.import_web_sync,
        cancel_llm=engine.cancel_active_generation,
    )
    desktop_holder["ctrl"] = desktop
    app.state.desktop = desktop

    @app.get("/api/v1/adapters")
    async def adapters() -> dict:
        return {
            "adapters": list_adapters(desktop_active=desktop._running),
            "ws_url": f"ws://{cfg.daemon_host}:{cfg.daemon_port}/ws/overlay",
        }

    @app.get("/api/v1/desktop/status")
    async def desktop_status() -> dict:
        return desktop.status()

    @app.post("/api/v1/desktop/watchers")
    async def desktop_watchers(body: dict) -> dict:
        if not desktop._running and any(body.get(k) for k in ("clipboard", "tmux", "antigravity_enabled", "antigravity_transcript", "agent_logs")):
            await desktop.start(
                clipboard=bool(body.get("clipboard", True)),
                tmux=bool(body.get("tmux", True)),
                antigravity_transcript=body.get("antigravity_transcript"),
                antigravity_enabled=bool(body.get("antigravity_enabled", True)),
                agent_logs=bool(body.get("agent_logs", True)),
            )
            return desktop.status()
        return await desktop.configure(
            clipboard=body.get("clipboard"),
            tmux=body.get("tmux"),
            antigravity_transcript=body.get("antigravity_transcript"),
            antigravity_enabled=body.get("antigravity_enabled"),
            agent_logs=body.get("agent_logs"),
        )

    @app.post("/api/v1/desktop/accept")
    async def desktop_accept(body: dict) -> dict:
        return await desktop.accept(
            choice=str(body.get("choice") or "primary"),
            custom_text=str(body.get("custom_text") or ""),
            prediction_id=str(body.get("prediction_id") or ""),
        )

    @app.post("/api/v1/desktop/dismiss")
    async def desktop_dismiss() -> dict:
        return await desktop.dismiss()

    @app.post("/api/v1/desktop/undo")
    async def desktop_undo() -> dict:
        return await desktop.undo_last()

    @app.post("/api/v1/desktop/snooze")
    async def desktop_snooze(body: dict) -> dict:
        return await desktop.set_snooze(int(body.get("minutes") or 0))

    @app.post("/api/v1/desktop/clipboard-self-write")
    async def desktop_clipboard_self_write(body: dict) -> dict:
        desktop.mark_clipboard_self_write(str(body.get("text") or ""))
        return {"ok": True}

    @app.post("/api/v1/desktop/capture")
    async def desktop_capture() -> dict:
        try:
            pred = await desktop.capture_now()
            return pred.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/adapters/terminal/ingest", response_model=PredictResponse)
    async def terminal_ingest(body: dict) -> PredictResponse:
        try:
            return await desktop.ingest_terminal(
                command=str(body.get("command") or ""),
                output=str(body.get("output") or ""),
                cwd=str(body.get("cwd") or ""),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/adapters/clipboard/ingest", response_model=PredictResponse)
    async def clipboard_ingest(req: ClipboardIngestRequest) -> PredictResponse:
        msgs = clipboard_text_to_messages(req.text)
        if not msgs:
            raise HTTPException(status_code=400, detail="Clipboard snapshot is empty.")
        return await _run_prediction(
            PredictRequest(surface=req.surface, messages=msgs, draft_prefix=req.draft_prefix)
        )

    @app.post("/api/v1/adapters/antigravity/ingest", response_model=PredictResponse)
    async def antigravity_ingest(req: AntigravityIngestRequest) -> PredictResponse:
        raw = req.transcript_text or ""
        if not raw and req.transcript_path:
            p = Path(req.transcript_path).expanduser()
            if not _is_allowed_transcript_path(p):
                raise HTTPException(status_code=403, detail="Transcript path must reside under ~/.gemini/ or temp directory.")
            if not p.exists():
                raise HTTPException(status_code=404, detail=f"Transcript not found: {p}")
            raw = await asyncio.to_thread(p.read_text, encoding="utf-8", errors="ignore")
        msgs = parse_antigravity_transcript_messages(raw)
        if not msgs:
            raise HTTPException(status_code=400, detail="No conversation messages found in Antigravity transcript.")
        return await _run_prediction(
            PredictRequest(surface="antigravity", messages=msgs, draft_prefix=req.draft_prefix)
        )

    @app.websocket("/ws/overlay")
    async def ws_overlay(ws: WebSocket) -> None:
        await broadcaster.connect(ws)
        try:
            await broadcaster.send_direct(
                ws,
                "hello",
                {
                    "version": "0.2.0",
                    "boot_id": boot_id,
                    "workspace_name": workspace_name,
                    "model_id": engine.active_model.id,
                    "engine_state": engine.state,
                    "profile_id": store.get_profile().id,
                    "request_seq": desktop.request_seq,
                    "snoozed_until": desktop.snoozed_until,
                    "active_window": desktop.last_target_window.to_dict() if desktop.last_target_window else None,
                    "anchor": desktop._last_anchor.to_dict() if getattr(desktop, "_last_anchor", None) else None,
                    "last_prediction": desktop.last_prediction.model_dump() if desktop.last_prediction else None,
                },
            )
            while True:
                msg = await ws.receive_text()
                if msg.strip().lower() == "ping":
                    await broadcaster.send_direct(ws, "pong", {"ts": time.time()})
        except (WebSocketDisconnect, Exception):
            broadcaster.disconnect(ws)

    # Static Web UI served at /
    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(str(WEB_DIR / "index.html"))

        @app.get("/web-extractor.js")
        async def web_extractor_js() -> FileResponse:
            return FileResponse(str(WEB_DIR / "web-extractor.js"), media_type="application/javascript")

        @app.get("/{asset_name}")
        async def root_asset(asset_name: str):
            candidate = (WEB_DIR / asset_name).resolve()
            if candidate.parent == WEB_DIR.resolve() and candidate.is_file():
                return FileResponse(str(candidate))
            raise HTTPException(status_code=404, detail="Not found")

    return app


app = create_app()
