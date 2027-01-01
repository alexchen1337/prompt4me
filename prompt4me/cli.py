"""CLI entrypoint for prompt4me."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
import uvicorn

from .adapters import parse_antigravity_transcript_messages, watch_transcript_file
from .config import load_settings
from .models import list_model_specs
from .personalization import (
    STYLE_EXTRACTOR_META_PROMPT,
    LocalStore,
    build_bookmarklet,
    build_console_snippet,
    discover_sources,
)


def _cmd_setup(args: argparse.Namespace) -> int:
    # Reuse scripts/setup_llama.py logic via import.
    repo_scripts = Path(__file__).resolve().parent.parent / "scripts"
    sys.path.insert(0, str(repo_scripts))
    import setup_llama  # type: ignore[import-not-found]

    argv = ["--models", *args.models]
    if args.skip_llama:
        argv.append("--skip-llama")
    if args.force:
        argv.append("--force")
    return setup_llama.main(argv)


def _cmd_serve(args: argparse.Namespace) -> int:
    settings = load_settings()
    host = args.host or settings.daemon_host
    port = args.port or settings.daemon_port
    print(f"[prompt4me] Starting local daemon at http://{host}:{port} (model: {settings.default_model_id})", flush=True)
    uvicorn.run("prompt4me.server:app", host=host, port=port, log_level="warning")
    return 0


def _cmd_meta_prompt(_args: argparse.Namespace) -> int:
    print(STYLE_EXTRACTOR_META_PROMPT)
    return 0


def _cmd_models(_args: argparse.Namespace) -> int:
    settings = load_settings()
    for spec in list_model_specs():
        d = spec.to_dict(settings.models_dir)
        status = "installed" if d["installed"] else "not downloaded"
        print(f"- {d['id']:14s}  {d['name']:14s}  {d['size_mb']:3d} MB  RAM~{d['mobile_ram_mb']} MB  [{status}]")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    settings = load_settings()
    store = LocalStore(settings.db_path)
    path = Path(args.file).expanduser()
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        return 1
    result = store.import_history(
        filename=path.name,
        content=path.read_bytes(),
        profile_id=args.profile,
        create_new_profile=args.new_profile,
        new_profile_name=args.name,
    )
    print(json.dumps({**result, "updated_voice": result["updated_voice"].model_dump()}, indent=2))
    return 0


def _cmd_harvest(args: argparse.Namespace) -> int:
    include_downloads = not args.no_downloads
    if args.dry_run:
        sources = discover_sources(include_downloads=include_downloads)
        if args.json:
            print(json.dumps({"sources": sources}, indent=2))
        else:
            print("Discovered local history sources:")
            for s in sources:
                mark = "✓" if s["available"] else "·"
                print(f"  {mark} {s['label']:20s}  {s['file_count']:3d} file(s)  [{s['id']}]  {s['hint']}")
        return 0

    settings = load_settings()
    store = LocalStore(settings.db_path)
    result = store.harvest_machine(
        sources=args.sources or None,
        include_downloads=include_downloads,
        profile_id=args.profile,
        create_new_profile=args.new_profile,
        new_profile_name=args.name,
        max_pairs=args.max_pairs,
    )
    payload = {**result, "updated_voice": result["updated_voice"].model_dump()}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"[prompt4me] Harvested {result['total_files_scanned']} file(s), "
            f"{result['conversations_scanned']} conversation(s) → "
            f"+{result['new_pairs_added']} new follow-up(s) "
            f"({result['duplicates_skipped']} duplicate(s) skipped, "
            f"{result['opening_prompts_skipped']} opening prompt(s) skipped)."
        )
        for rep in result["sources_report"]:
            if rep["files_found"] or rep["pairs_extracted"]:
                print(f"  - {rep['label']:20s}: {rep['files_scanned']} file(s), {rep['pairs_extracted']} pair(s)")
        print(f"  Active profile: {result['profile_id']} ({result['total_examples']} total pairs)")
    return 0


def _cmd_web_sync(args: argparse.Namespace) -> int:
    import platform
    import subprocess

    settings = load_settings()
    host = args.host or settings.daemon_host
    port = args.port or settings.daemon_port
    daemon_url = f"http://{host}:{port}"
    output = (
        build_bookmarklet(daemon_url=daemon_url, max_conversations=args.max_conversations)
        if args.bookmarklet
        else build_console_snippet(daemon_url=daemon_url, max_conversations=args.max_conversations)
    )
    if args.copy:
        copied = False
        sys_name = platform.system().lower()
        cmds = (
            [["pbcopy"]]
            if sys_name == "darwin"
            else [["xclip", "-i", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
            if sys_name == "linux"
            else [["clip"]]
        )
        for cmd in cmds:
            try:
                subprocess.run(cmd, input=output, text=True, check=True, timeout=2.0)
                copied = True
                break
            except Exception:
                continue
        if copied:
            kind = "bookmarklet URL" if args.bookmarklet else "DevTools console snippet"
            print(f"[prompt4me] Copied {kind} to clipboard. Paste it into Claude.ai, ChatGPT, or Gemini.", file=sys.stderr)
            return 0
    print(output)
    return 0


def _cmd_predict(args: argparse.Namespace) -> int:
    settings = load_settings()
    text = sys.stdin.read() if args.stdin else (args.text or "")
    text = text.strip()
    if not text:
        print("Provide text argument or --stdin.", file=sys.stderr)
        return 1
    payload = {
        "surface": args.surface,
        "messages": [{"role": "assistant", "content": text}],
        "draft_prefix": args.prefix or "",
    }
    if args.profile:
        payload["profile_id"] = args.profile
    if args.model:
        payload["model_id"] = args.model
    r = httpx.post(f"{settings.daemon_base_url}/api/v1/predict", json=payload, timeout=30.0)
    r.raise_for_status()
    data = r.json()
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(data["primary"])
        for alt in data.get("alternates", []):
            print(f"  alt: {alt}")
        tel = data.get("telemetry", {})
        print(f"  [{tel.get('model_name')} · {tel.get('latency_ms'):.0f}ms · local]")
    return 0


def _cmd_watch_antigravity(args: argparse.Namespace) -> int:
    settings = load_settings()
    path = Path(args.transcript).expanduser()
    print(f"[prompt4me] Watching Antigravity transcript: {path}", flush=True)

    async def on_turn(messages):
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(
                f"{settings.daemon_base_url}/api/v1/predict",
                json={"surface": "antigravity", "messages": [m.model_dump() for m in messages]},
            )
            if r.status_code == 200:
                d = r.json()
                print(f"\n> {d['primary']}", flush=True)
                for alt in d.get("alternates", []):
                    print(f"  alt: {alt}", flush=True)

    asyncio.run(watch_transcript_file(path, on_turn))
    return 0


def _resolve_electron_command(desktop_dir: Path) -> list[str]:
    import os
    import shutil

    if os.name == "nt":
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "electron.exe"
    elif sys.platform == "darwin":
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS" / "Electron"
    else:
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "electron"

    if electron_bin.exists():
        return [str(electron_bin), str(desktop_dir)]

    npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
    if npm_bin:
        return [npm_bin, "start"]

    raise FileNotFoundError(
        "Could not find Electron binary or npm. Run: cd desktop && npm install && node node_modules/electron/install.js"
    )


def _cmd_desktop(args: argparse.Namespace) -> int:
    import os
    import subprocess
    import time

    settings = load_settings()
    host = args.host or settings.daemon_host
    port = args.port or settings.daemon_port
    repo_root = Path(__file__).resolve().parent.parent
    desktop_dir = repo_root / "desktop"
    if not (desktop_dir / "node_modules" / "electron").exists():
        print("[prompt4me] Electron not installed. Run: cd desktop && npm install && node node_modules/electron/install.js", file=sys.stderr)
        return 1

    env = os.environ.copy()
    env["PROMPT4ME_DESKTOP_WATCHERS"] = "1"
    env["PROMPT4ME_HOST"] = host
    env["PROMPT4ME_PORT"] = str(port)
    if args.model:
        env["PROMPT4ME_MODEL"] = args.model
    if args.transcript:
        env["PROMPT4ME_ANTIGRAVITY_TRANSCRIPT"] = args.transcript

    daemon_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "prompt4me.server:app", "--host", host, "--port", str(port), "--log-level", "warning"],
        env=env,
        cwd=str(repo_root),
    )
    print(f"[prompt4me] Waiting for local daemon at http://{host}:{port}…", flush=True)
    ready = False
    for _ in range(90):
        try:
            r = httpx.get(f"http://{host}:{port}/api/v1/health", timeout=1.0)
            if r.status_code == 200 and r.json()["engine"]["status"] == "ok":
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.25)
    if not ready:
        daemon_proc.terminate()
        print("[prompt4me] Daemon failed to become ready.", file=sys.stderr)
        return 1

    print("[prompt4me] Launching always-on-top floating pill…", flush=True)
    pill_env = env.copy()
    pill_env["PROMPT4ME_DAEMON_URL"] = f"http://{host}:{port}"
    try:
        electron_cmd = _resolve_electron_command(desktop_dir)
        pill_proc = subprocess.Popen(electron_cmd, cwd=str(desktop_dir), env=pill_env)
        return pill_proc.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        daemon_proc.terminate()
        try:
            daemon_proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            daemon_proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prompt4me", description="Local follow-up prompt predictor (zero API keys).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Download llama-server and tiny GGUF models.")
    p_setup.add_argument("--models", nargs="+", default=["qwen3.5-0.8b"])
    p_setup.add_argument("--skip-llama", action="store_true")
    p_setup.add_argument("--force", action="store_true")
    p_setup.set_defaults(func=_cmd_setup)

    p_serve = sub.add_parser("serve", help="Run the local prompt4me daemon and web workbench.")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.set_defaults(func=_cmd_serve)

    p_desk = sub.add_parser("desktop", help="Launch daemon with OS watchers + always-on-top Electron floating pill.")
    p_desk.add_argument("--host", default=None)
    p_desk.add_argument("--port", type=int, default=None)
    p_desk.add_argument("--model", default=None)
    p_desk.add_argument("--transcript", default=None)
    p_desk.set_defaults(func=_cmd_desktop)

    p_meta = sub.add_parser("meta-prompt", help="Print the copy-paste Style Extractor meta-prompt.")
    p_meta.set_defaults(func=_cmd_meta_prompt)

    p_models = sub.add_parser("models", help="List lightweight local GGUF models.")
    p_models.set_defaults(func=_cmd_models)

    p_imp = sub.add_parser("import", help="Import ChatGPT, Claude, Takeout (.zip/.json/.html), or agent logs locally.")
    p_imp.add_argument("file")
    p_imp.add_argument("--profile", default=None)
    p_imp.add_argument("--new-profile", action="store_true")
    p_imp.add_argument("--name", default=None)
    p_imp.set_defaults(func=_cmd_import)

    p_harv = sub.add_parser("harvest", help="Auto-discover & harvest prompt history from local agents and ~/Downloads.")
    p_harv.add_argument("--sources", nargs="*", default=None, help="Specific source IDs (e.g. claude_code codex cursor).")
    p_harv.add_argument("--dry-run", action="store_true", help="List discovered sources and file counts without importing.")
    p_harv.add_argument("--profile", default=None)
    p_harv.add_argument("--new-profile", action="store_true")
    p_harv.add_argument("--name", default=None)
    p_harv.add_argument("--no-downloads", action="store_true")
    p_harv.add_argument("--max-pairs", type=int, default=600)
    p_harv.add_argument("--json", action="store_true")
    p_harv.set_defaults(func=_cmd_harvest)

    p_ws = sub.add_parser("web-sync", help="Generate zero-extension web chat extractor snippet or bookmarklet.")
    p_ws.add_argument("--copy", action="store_true", help="Copy output to OS clipboard.")
    p_ws.add_argument("--bookmarklet", action="store_true", help="Emit draggable javascript: bookmarklet URL.")
    p_ws.add_argument("--max-conversations", type=int, default=30)
    p_ws.add_argument("--host", default=None)
    p_ws.add_argument("--port", type=int, default=None)
    p_ws.set_defaults(func=_cmd_web_sync)

    p_pred = sub.add_parser("predict", help="Predict your next follow-up prompt via the local daemon.")
    p_pred.add_argument("text", nargs="?", default="")
    p_pred.add_argument("--stdin", action="store_true")
    p_pred.add_argument("--surface", default="terminal")
    p_pred.add_argument("--profile", default=None)
    p_pred.add_argument("--model", default=None)
    p_pred.add_argument("--prefix", default="")
    p_pred.add_argument("--json", action="store_true")
    p_pred.set_defaults(func=_cmd_predict)

    p_watch = sub.add_parser("watch-antigravity", help="Tail an Antigravity transcript.jsonl file.")
    p_watch.add_argument("transcript")
    p_watch.set_defaults(func=_cmd_watch_antigravity)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
