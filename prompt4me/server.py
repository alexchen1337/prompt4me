"""FastAPI local daemon for prompt4me (REST + /ws/overlay + static web UI)."""

from __future__ import annotations

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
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
from .models import list_model_specs
from .personalization import (
    SAMPLE_ANTIGRAVITY_TRANSCRIPT,
    SAMPLE_CLAUDE_DNA_OUTPUT,
    STYLE_EXTRACTOR_META_PROMPT,
    LocalStore,
    build_bookmarklet,
    build_console_snippet,
    discover_sources,
    parse_style_dna_payload,
    retrieve_examples,
)
from .schemas import (
    AntigravityIngestRequest,
    ClipboardIngestRequest,
    FeedbackRequest,
    HarvestScanRequest,
    HistoryImportRequest,
    ModelSelectRequest,
    PredictRequest,
    PredictResponse,
    ProfileSelectRequest,
    StyleDnaImportRequest,
)


class OverlayBroadcaster:
    """Broadcasts live prediction events to any attached desktop/CLI/web overlay clients."""

    def __init__(self) -> None:
        self._sockets: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._sockets.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._sockets.discard(ws)

    async def broadcast(self, event_type: str, payload: dict) -> None:
        if not self._sockets:
            return
        message = json.dumps({"event": event_type, "data": payload})
        dead: list[WebSocket] = []
        for ws in list(self._sockets):
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._sockets.discard(ws)


def create_app(settings: Settings | None = None, start_engine: bool = True) -> FastAPI:
    import os

    cfg = settings or load_settings()
    cfg.ensure_dirs()

    store = LocalStore(cfg.db_path)
    engine = LlamaServerEngine(cfg)
    broadcaster = OverlayBroadcaster()
    desktop_holder: dict[str, DesktopController] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_engine:
            try:
                await engine.start()
            except Exception as exc:
                print(f"[prompt4me] Warning: engine failed to start immediately: {exc}", flush=True)
        if os.environ.get("PROMPT4ME_DESKTOP_WATCHERS") == "1" and "ctrl" in desktop_holder:
            await desktop_holder["ctrl"].start(
                clipboard=True,
                tmux=True,
                antigravity_transcript=os.environ.get("PROMPT4ME_ANTIGRAVITY_TRANSCRIPT") or None,
            )
        yield
        if "ctrl" in desktop_holder:
            await desktop_holder["ctrl"].stop()
        if start_engine:
            await engine.stop()

    app = FastAPI(
        title="prompt4me",
        description="Zero-API-key, surface-agnostic local follow-up prompt predictor.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.store = store
    app.state.engine = engine
    app.state.broadcaster = broadcaster

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def allow_private_network_middleware(request, call_next):
        response = await call_next(request)
        if request.headers.get("access-control-request-private-network") == "true" or request.url.path.startswith("/api/v1/harvest/"):
            response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response

    async def _run_prediction(req: PredictRequest) -> PredictResponse:
        from .engine.context_compressor import compress_conversation

        profile = store.get_profile(req.profile_id)
        if req.model_id and req.model_id != engine.active_model.id:
            await engine.switch_model(req.model_id)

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

        if not messages:
            raise HTTPException(status_code=400, detail="Provide at least one message for prediction.")

        compressed = compress_conversation(messages, draft_prefix=req.draft_prefix)
        query_ctx = compressed.latest_assistant or messages[-1].content
        examples = store.get_examples(profile.id)
        retrieved = retrieve_examples(
            query_ctx,
            examples,
            k=3,
            surface=req.surface,
            target_turn_number=compressed.next_turn_number,
            thread_goal=compressed.goal_prompt,
            prior_user_prompt=compressed.previous_user_prompt,
        )

        prediction = await engine.predict(
            profile=profile,
            retrieved=retrieved,
            messages=messages,
            surface=req.surface,
            draft_prefix=req.draft_prefix,
            temperature=req.temperature,
            compressed=compressed,
        )
        await broadcaster.broadcast("prediction", prediction.model_dump())
        return prediction

    @app.get("/api/v1/health")
    async def health() -> dict:
        eng_health = await engine.health()
        profile = store.get_profile()
        return {
            "status": "ok",
            "version": "0.1.0",
            "engine": eng_health,
            "active_profile": {
                "id": profile.id,
                "name": profile.name,
                "handle": profile.handle,
            },
            "stats": store.stats(profile.id),
            "ws_clients": len(broadcaster._sockets),
        }

    @app.post("/api/v1/predict", response_model=PredictResponse)
    async def predict(req: PredictRequest) -> PredictResponse:
        return await _run_prediction(req)

    @app.post("/api/v1/feedback")
    async def feedback(req: FeedbackRequest) -> dict:
        result = store.record_feedback(
            profile_id=req.profile_id,
            surface=req.surface,
            action=req.action,
            assistant_context=req.assistant_context,
            predicted_text=req.predicted_text,
            final_text=req.final_text,
            turn_number=req.turn_number,
            prior_user_prompt=req.prior_user_prompt,
        )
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
            active = store.set_active_profile(req.profile_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        payload = {"active": active.model_dump(), "stats": store.stats(active.id)}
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
        saved = store.save_dna_profile(profile, examples, activate=req.activate)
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
        try:
            payload_content: str | bytes = (
                base64.b64decode(req.content) if req.encoding == "base64" else req.content
            )
            result = store.import_history(
                filename=req.filename,
                content=payload_content,
                profile_id=req.profile_id,
                create_new_profile=req.create_new_profile,
                new_profile_name=req.new_profile_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("history_imported", result)
        return result

    @app.get("/api/v1/harvest/discover")
    async def harvest_discover(include_downloads: bool = True) -> dict:
        return {"sources": discover_sources(include_downloads=include_downloads)}

    @app.post("/api/v1/harvest/scan")
    async def harvest_scan(req: HarvestScanRequest) -> dict:
        result = await asyncio.to_thread(
            store.harvest_machine,
            req.sources,
            include_downloads=req.include_downloads,
            profile_id=req.profile_id,
            create_new_profile=req.create_new_profile,
            new_profile_name=req.new_profile_name,
            max_pairs=req.max_pairs,
        )
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("history_imported", result)
        return result

    @app.post("/api/v1/harvest/web-ingest")
    async def harvest_web_ingest(body: dict) -> dict:
        try:
            raw = body.get("raw_payload") if isinstance(body, dict) and body.get("raw_payload") else body
            result = await asyncio.to_thread(
                store.import_web_sync,
                raw,
                profile_id=body.get("profile_id") if isinstance(body, dict) else None,
                create_new_profile=bool(body.get("create_new_profile")) if isinstance(body, dict) else False,
                new_profile_name=body.get("new_profile_name") if isinstance(body, dict) else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result["updated_voice"] = result["updated_voice"].model_dump()
        await broadcaster.broadcast("web_sync_imported", result)
        return result

    @app.get("/api/v1/harvest/web-extractor")
    async def harvest_web_extractor(max_conversations: int = 30) -> dict:
        daemon_url = cfg.daemon_base_url
        return {
            "daemon_url": daemon_url,
            "ingest_url": f"{daemon_url}/api/v1/harvest/web-ingest",
            "script_url": f"{daemon_url}/web-extractor.js",
            "console_snippet": build_console_snippet(daemon_url=daemon_url, max_conversations=max_conversations),
            "bookmarklet": build_bookmarklet(daemon_url=daemon_url, max_conversations=max_conversations),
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
        payload = {"active_model_id": spec.id, "model": spec.to_dict(cfg.models_dir, active_model_id=spec.id)}
        await broadcaster.broadcast("model_changed", payload)
        return payload

    desktop = DesktopController(
        run_prediction=_run_prediction,
        record_feedback=store.record_feedback,
        broadcast=broadcaster.broadcast,
        on_web_sync=store.import_web_sync,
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
        if not desktop._running and any(body.get(k) for k in ("clipboard", "tmux", "antigravity_enabled", "antigravity_transcript")):
            await desktop.start(
                clipboard=bool(body.get("clipboard", True)),
                tmux=bool(body.get("tmux", True)),
                antigravity_transcript=body.get("antigravity_transcript"),
            )
            return desktop.status()
        return await desktop.configure(
            clipboard=body.get("clipboard"),
            tmux=body.get("tmux"),
            antigravity_transcript=body.get("antigravity_transcript"),
            antigravity_enabled=body.get("antigravity_enabled"),
        )

    @app.post("/api/v1/desktop/accept")
    async def desktop_accept(body: dict) -> dict:
        return await desktop.accept(
            choice=str(body.get("choice") or "primary"),
            custom_text=str(body.get("custom_text") or ""),
        )

    @app.post("/api/v1/desktop/capture")
    async def desktop_capture() -> dict:
        try:
            pred = await desktop.capture_now()
            return pred.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/adapters/terminal/ingest", response_model=PredictResponse)
    async def terminal_ingest(body: dict) -> PredictResponse:
        return await desktop.ingest_terminal(
            command=str(body.get("command") or ""),
            output=str(body.get("output") or ""),
            cwd=str(body.get("cwd") or ""),
        )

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
            if not p.exists():
                raise HTTPException(status_code=404, detail=f"Transcript not found: {p}")
            raw = p.read_text(encoding="utf-8", errors="ignore")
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
            await ws.send_text(
                json.dumps(
                    {
                        "event": "hello",
                        "data": {
                            "version": "0.1.0",
                            "model_id": engine.active_model.id,
                            "profile_id": store.get_profile().id,
                        },
                    }
                )
            )
            while True:
                # Keep connection alive; allow ping/pong or future desktop overlay commands.
                msg = await ws.receive_text()
                if msg.strip().lower() == "ping":
                    await ws.send_text(json.dumps({"event": "pong"}))
        except WebSocketDisconnect:
            broadcaster.disconnect(ws)
        except Exception:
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
