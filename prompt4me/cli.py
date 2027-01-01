"""CLI entrypoint for prompt4me (lazy imports, UTF-8 Windows safe, doctor, self-healing desktop)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import load_settings


def _configure_stdio_utf8() -> None:
    """Prevent UnicodeEncodeError on Windows PowerShell 5.1 CP1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _cmd_setup(args: argparse.Namespace) -> int:
    from .setup_runtime import main as setup_main

    argv = ["--models", *args.models]
    if args.skip_llama:
        argv.append("--skip-llama")
    if args.force:
        argv.append("--force")
    return setup_main(argv)


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    settings = load_settings()
    host = args.host or settings.daemon_host
    port = args.port or settings.daemon_port
    print(f"[prompt4me] Starting local daemon at http://{host}:{port} (model: {settings.default_model_id})", flush=True)
    uvicorn.run("prompt4me.server:app", host=host, port=port, log_level="warning")
    return 0


def _cmd_meta_prompt(_args: argparse.Namespace) -> int:
    from .personalization import STYLE_EXTRACTOR_META_PROMPT

    print(STYLE_EXTRACTOR_META_PROMPT)
    return 0


def _cmd_models(_args: argparse.Namespace) -> int:
    from .models import list_model_specs

    settings = load_settings()
    for spec in list_model_specs():
        d = spec.to_dict(settings.models_dir)
        status = "installed" if d["installed"] else "not downloaded"
        print(f"- {d['id']:14s}  {d['name']:14s}  {d['size_mb']:3d} MB  RAM~{d['mobile_ram_mb']} MB  [{status}]")
    return 0


def _cmd_doctor(_args: argparse.Namespace) -> int:
    from .models import list_model_specs
    from .personalization import discover_sources

    settings = load_settings()
    repo_root = Path(__file__).resolve().parent.parent
    desktop_dir = repo_root / "desktop"
    print(f"prompt4me doctor ({platform.system()} {platform.machine()}, Python {sys.version.split()[0]})")
    print(f"  Home dir       : {settings.home_dir}")
    print(f"  llama-server   : {'OK' if settings.llama_server_bin.exists() else 'MISSING (run: prompt4me setup)'} ({settings.llama_server_bin})")
    installed = [s.id for s in list_model_specs() if s.to_dict(settings.models_dir)["installed"]]
    print(f"  Models         : {', '.join(installed) if installed else 'NONE (Tier-0 Instant works; run: prompt4me setup)'}")
    node_ok = shutil.which("node") is not None
    print(f"  Node.js        : {'OK' if node_ok else 'MISSING (needed for floating pill)'}")
    try:
        ecmd = _resolve_electron_command(desktop_dir)
        print(f"  Electron pill  : OK ({ecmd[0]})")
    except FileNotFoundError as exc:
        print(f"  Electron pill  : MISSING ({exc})")

    # Check port availability
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((settings.daemon_host, settings.daemon_port))
        print(f"  Port {settings.daemon_port}     : free")
    except OSError:
        print(f"  Port {settings.daemon_port}     : in use (likely prompt4me daemon already running)")
    finally:
        s.close()

    if platform.system().lower() == "linux":
        print(f"  X11 tools      : xdotool={'OK' if shutil.which('xdotool') else 'MISSING'}, xclip={'OK' if shutil.which('xclip') else 'MISSING'}")
    elif platform.system().lower() == "darwin":
        print("  Accessibility  : grant Terminal/Electron Accessibility permission in System Settings to paste drafts")

    sources = discover_sources(include_downloads=True)
    found = [(src["label"], src["file_count"]) for src in sources if src["available"]]
    if found:
        print("  Local histories: " + ", ".join(f"{lbl} ({cnt})" for lbl, cnt in found))
    else:
        print("  Local histories: none found yet (use Web Chat Sync in Studio for Claude/ChatGPT/Gemini)")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    from .personalization import LocalStore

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
    from .personalization import LocalStore, discover_sources

    include_downloads = not args.no_downloads
    if args.dry_run:
        sources = discover_sources(include_downloads=include_downloads)
        if args.json:
            print(json.dumps({"sources": sources}, indent=2))
        else:
            print("Discovered local history sources:")
            for s in sources:
                mark = "+" if s["available"] else "."
                print(f"  {mark} {s['label']:20s}  {s['file_count']:3d} file(s)  [{s['id']}]  {s['hint']}")
        return 0

    settings = load_settings()
    store = LocalStore(settings.db_path)
    extra_dirs = [Path(d).expanduser() for d in (args.extra_dir or []) if d]
    result = store.harvest_machine(
        sources=args.sources or None,
        include_downloads=include_downloads,
        extra_dirs=extra_dirs or None,
        profile_id=args.profile,
        create_new_profile=args.new_profile,
        new_profile_name=args.name,
        max_pairs=args.max_pairs,
    )
    if args.ssh:
        from .personalization import harvest_ssh_hosts

        ssh_bundle = harvest_ssh_hosts(args.ssh)
        ssh_res = store.import_extracted_pairs(
            ssh_bundle.pairs,
            format_detected="ssh_harvest",
            conversations_scanned=ssh_bundle.total_conversations,
            opening_prompts_skipped=ssh_bundle.total_opening_skipped,
            source_tag="ssh",
            profile_id=result["profile_id"],
            max_pairs=args.max_pairs,
        )
        result["total_files_scanned"] += ssh_bundle.total_files_scanned
        result["conversations_scanned"] += ssh_bundle.total_conversations
        result["opening_prompts_skipped"] += ssh_bundle.total_opening_skipped
        result["new_pairs_added"] += ssh_res["new_pairs_added"]
        result["duplicates_skipped"] += ssh_res["duplicates_skipped"]
        result["sources_report"].extend(ssh_bundle.sources_report)
        result["total_examples"] = ssh_res["total_examples"]
        result["updated_voice"] = ssh_res["updated_voice"]
        result["errors"] = list(result.get("errors") or []) + ssh_bundle.errors[:20]

    payload = {**result, "updated_voice": result["updated_voice"].model_dump()}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"[prompt4me] Harvested {result['total_files_scanned']} file(s), "
            f"{result['conversations_scanned']} conversation(s) -> "
            f"+{result['new_pairs_added']} new follow-up(s) "
            f"({result['duplicates_skipped']} duplicate(s) skipped, "
            f"{result['opening_prompts_skipped']} opening prompt(s) skipped)."
        )
        for rep in result["sources_report"]:
            if rep["files_found"] or rep["pairs_extracted"]:
                print(f"  - {rep['label']:20s}: {rep['files_scanned']} file(s), {rep['pairs_extracted']} pair(s)")
        print(f"  Active profile: {result['profile_id']} ({result['total_examples']} total pairs)")
        if result.get("errors"):
            print(f"  Warnings ({len(result['errors'])}): " + "; ".join(result["errors"][:3]))
    return 0


def _cmd_web_sync(args: argparse.Namespace) -> int:
    from .personalization import build_bookmarklet, build_console_snippet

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
        if sys_name == "windows":
            try:
                from .adapters.os_injector import _win_write_clipboard

                copied = _win_write_clipboard(output)
            except Exception:
                copied = False
        else:
            cmds = (
                [["pbcopy"]]
                if sys_name == "darwin"
                else [["xclip", "-i", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
            )
            for cmd in cmds:
                try:
                    subprocess.run(
                        cmd,
                        input=output,
                        text=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=True,
                        timeout=2.0,
                    )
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


def _cmd_protect_claude(args: argparse.Namespace) -> int:
    from .personalization import protect_claude_code_history

    res = protect_claude_code_history(days=args.days)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"[prompt4me] Updated {res['settings_path']}: cleanupPeriodDays={res['effective_cleanup_days']} "
            f"(protected={res['protected']}). "
            f"All-time history.jsonl prompts: {res['history_jsonl_prompts']}."
        )
    return 0


def _cmd_bundle(args: argparse.Namespace) -> int:
    from .personalization import LocalStore

    settings = load_settings()
    store = LocalStore(settings.db_path)
    target = Path(args.file).expanduser()
    if args.bundle_action == "export":
        bundle = store.export_bundle(profile_id=args.profile)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
        print(f"[prompt4me] Exported {len(bundle['examples'])} follow-up pairs to {target}")
        return 0
    if not target.exists():
        print(f"Bundle not found: {target}", file=sys.stderr)
        return 1
    data = json.loads(target.read_text(encoding="utf-8"))
    res = store.import_bundle(
        data,
        profile_id=args.profile,
        create_new_profile=args.new_profile,
        new_profile_name=args.name,
    )
    print(
        f"[prompt4me] Imported +{res['new_pairs_added']} new pairs ({res['duplicates_skipped']} dupes skipped) "
        f"into profile {res['profile_id']} ({res['total_examples']} total)."
    )
    return 0


def _cmd_predict(args: argparse.Namespace) -> int:
    import httpx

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
        "mode": args.mode,
    }
    if args.profile:
        payload["profile_id"] = args.profile
    if args.model:
        payload["model_id"] = args.model
    try:
        r = httpx.post(f"{settings.daemon_base_url}/api/v1/predict", json=payload, timeout=30.0, trust_env=False)
        r.raise_for_status()
    except httpx.ConnectError:
        print(
            "[prompt4me] Daemon offline. Start it with: prompt4me desktop (or prompt4me serve)",
            file=sys.stderr,
        )
        return 1
    data = r.json()
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(data["primary"])
        for alt in data.get("alternates", []):
            print(f"  alt: {alt}")
        tel = data.get("telemetry", {})
        print(f"  [{tel.get('engine')} · {tel.get('latency_ms', 0):.1f}ms · local]")
    return 0


def _cmd_watch_antigravity(args: argparse.Namespace) -> int:
    import httpx
    from .adapters import watch_transcript_file

    settings = load_settings()
    path = Path(args.transcript).expanduser()
    print(f"[prompt4me] Watching Antigravity transcript: {path}", flush=True)

    client = httpx.AsyncClient(timeout=30.0, trust_env=False)

    async def _run() -> None:
        async def on_turn(messages):
            try:
                r = await client.post(
                    f"{settings.daemon_base_url}/api/v1/predict",
                    json={"surface": "antigravity", "messages": [m.model_dump() for m in messages]},
                )
                if r.status_code == 200:
                    d = r.json()
                    print(f"\n> {d['primary']}", flush=True)
                    for alt in d.get("alternates", []):
                        print(f"  alt: {alt}", flush=True)
            except httpx.ConnectError:
                print("[prompt4me] Daemon offline — start with: prompt4me desktop", file=sys.stderr)

        try:
            await watch_transcript_file(path, on_turn)
        finally:
            await client.aclose()

    asyncio.run(_run())
    return 0


def _resolve_electron_command(desktop_dir: Path) -> list[str]:
    if os.name == "nt":
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "electron.exe"
    elif sys.platform == "darwin":
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS" / "Electron"
    else:
        electron_bin = desktop_dir / "node_modules" / "electron" / "dist" / "electron"

    if electron_bin.exists():
        return [str(electron_bin), str(desktop_dir)]

    npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
    if npm_bin and (desktop_dir / "node_modules" / "electron").exists():
        return [npm_bin, "start"]

    raise FileNotFoundError(
        "Electron binary missing. Run in desktop/: npm install && node node_modules/electron/install.js"
    )


def _port_in_use(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _cmd_desktop(args: argparse.Namespace) -> int:
    import httpx
    from .engine.llama_server import _attach_win_job

    settings = load_settings()
    host = args.host or settings.daemon_host
    port = args.port or settings.daemon_port
    daemon_url = f"http://{host}:{port}"
    repo_root = Path(__file__).resolve().parent.parent
    desktop_dir = repo_root / "desktop"

    try:
        electron_cmd = _resolve_electron_command(desktop_dir)
    except FileNotFoundError as exc:
        print(f"[prompt4me] {exc}", file=sys.stderr)
        return 1

    env = os.environ.copy()
    env["PROMPT4ME_DESKTOP_WATCHERS"] = "1"
    env["PROMPT4ME_HOST"] = host
    env["PROMPT4ME_PORT"] = str(port)
    if args.model:
        env["PROMPT4ME_MODEL"] = args.model
    if args.transcript:
        env["PROMPT4ME_ANTIGRAVITY_TRANSCRIPT"] = args.transcript

    daemon_proc: subprocess.Popen | None = None
    pill_proc: subprocess.Popen | None = None
    client = httpx.Client(timeout=1.0, trust_env=False)

    try:
        # Attach to an already-running prompt4me daemon instead of colliding on the port.
        if _port_in_use(host, port):
            try:
                r = client.get(f"{daemon_url}/api/v1/health")
                if r.status_code == 200 and "engine" in r.json():
                    print(f"[prompt4me] Attached to running daemon at {daemon_url}", flush=True)
                    try:
                        st = client.get(f"{daemon_url}/api/v1/desktop/status").json()
                        if not st.get("running"):
                            client.post(
                                f"{daemon_url}/api/v1/desktop/watchers",
                                json={
                                    "clipboard": True,
                                    "tmux": True,
                                    "antigravity_enabled": True,
                                    "agent_logs": True,
                                },
                                timeout=3.0,
                            )
                            print("[prompt4me] Enabled desktop watchers on running daemon.", flush=True)
                    except Exception:
                        pass
                else:
                    print(f"[prompt4me] Port {port} is already used by another app. Retry with --port 47825.", file=sys.stderr)
                    return 1
            except Exception:
                print(f"[prompt4me] Port {port} is busy. Retry with --port 47825.", file=sys.stderr)
                return 1
        else:
            daemon_proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "prompt4me.server:app", "--host", host, "--port", str(port), "--log-level", "warning"],
                env=env,
                cwd=str(repo_root),
            )
            _attach_win_job(daemon_proc)
            print(f"[prompt4me] Starting local daemon at {daemon_url}...", flush=True)
            ready = False
            for _ in range(60):
                if daemon_proc.poll() is not None:
                    print(f"[prompt4me] Daemon exited early (code {daemon_proc.returncode}). Run `prompt4me doctor`.", file=sys.stderr)
                    return 1
                try:
                    r = client.get(f"{daemon_url}/api/v1/health")
                    # Launch pill as soon as daemon responds (Tier-0 Instant works immediately while LLM warms!).
                    if r.status_code == 200 and r.json().get("status") == "ok":
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.15)
            if not ready:
                print("[prompt4me] Daemon failed to become ready. Run `prompt4me doctor`.", file=sys.stderr)
                return 1

        always_show = bool(getattr(args, "always_show", False))
        mod = "Cmd+Option+" if sys.platform == "darwin" else "Ctrl+Alt+"
        print("[prompt4me] Launching always-on-top floating pill...", flush=True)
        if always_show:
            print(f"[prompt4me] Idle bar pinned (--always-show). Press {mod}P to predict or {mod}H to toggle.", flush=True)
        else:
            print(
                f"[prompt4me] Prompt-anchored bar auto-hides between turns — look for the system tray icon "
                f"(startup toast appears briefly). Copy any AI reply, press {mod}P to predict, {mod}H to show/hide, "
                "or pass --always-show to keep it pinned.",
                flush=True,
            )
        pill_env = env.copy()
        pill_env["PROMPT4ME_DAEMON_URL"] = daemon_url
        if always_show:
            pill_env["PROMPT4ME_ALWAYS_SHOW_IDLE"] = "1"
        pill_proc = subprocess.Popen(electron_cmd, cwd=str(desktop_dir), env=pill_env)
        _attach_win_job(pill_proc)
        rc = pill_proc.wait()
        if rc != 0:
            print(
                f"[prompt4me] Floating bar exited with code {rc}. Run `prompt4me doctor` or reinstall Electron in desktop/.",
                file=sys.stderr,
            )
        return rc
    except KeyboardInterrupt:
        return 0
    finally:
        client.close()
        if pill_proc is not None and pill_proc.poll() is None:
            pill_proc.terminate()
            try:
                pill_proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                pill_proc.kill()
        if daemon_proc is not None and daemon_proc.poll() is None:
            daemon_proc.terminate()
            try:
                daemon_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                daemon_proc.kill()


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    raw_argv = sys.argv[1:] if argv is None else argv
    if not raw_argv:
        print("prompt4me — zero-API-key local follow-up prompt predictor")
        print("  1. prompt4me setup     (download llama-server + Qwen3 0.6B)")
        print("  2. prompt4me desktop   (launch daemon + floating pill + auto-harvest)")
        print("  3. prompt4me doctor    (check runtime, models, Electron, local histories)")
        return 0

    parser = argparse.ArgumentParser(prog="prompt4me", description="Local follow-up prompt predictor (zero API keys).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Download llama-server and tiny GGUF models.")
    p_setup.add_argument("--models", nargs="+", default=["qwen3-0.6b"])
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
    p_desk.add_argument("--always-show", action="store_true", help="Keep the compact idle bar pinned at the bottom between turns.")
    p_desk.set_defaults(func=_cmd_desktop)

    p_doc = sub.add_parser("doctor", help="Diagnose runtime, models, Electron, ports, and local AI histories.")
    p_doc.set_defaults(func=_cmd_doctor)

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

    p_harv = sub.add_parser("harvest", help="Auto-discover & harvest prompt history from local agents, SSH hosts, and ~/Downloads.")
    p_harv.add_argument("--sources", nargs="*", default=None, help="Specific source IDs (e.g. claude_code codex cursor).")
    p_harv.add_argument("--dry-run", action="store_true", help="List discovered sources and file counts without importing.")
    p_harv.add_argument("--extra-dir", action="append", default=[], help="Extra backup/synced folder to scan (repeatable).")
    p_harv.add_argument("--ssh", action="append", default=[], help="Pull Claude Code/Codex/Gemini logs from remote SSH host (repeatable).")
    p_harv.add_argument("--profile", default=None)
    p_harv.add_argument("--new-profile", action="store_true")
    p_harv.add_argument("--name", default=None)
    p_harv.add_argument("--no-downloads", action="store_true")
    p_harv.add_argument("--max-pairs", type=int, default=50_000)
    p_harv.add_argument("--json", action="store_true")
    p_harv.set_defaults(func=_cmd_harvest)

    p_ws = sub.add_parser("web-sync", help="Generate zero-extension all-time web chat extractor snippet or bookmarklet.")
    p_ws.add_argument("--copy", action="store_true", help="Copy output to OS clipboard.")
    p_ws.add_argument("--bookmarklet", action="store_true", help="Emit draggable javascript: bookmarklet URL.")
    p_ws.add_argument("--max-conversations", type=int, default=0, help="0 = ALL-TIME unlimited history.")
    p_ws.add_argument("--host", default=None)
    p_ws.add_argument("--port", type=int, default=None)
    p_ws.set_defaults(func=_cmd_web_sync)

    p_prot = sub.add_parser("protect-claude", help="Prevent Claude Code from auto-deleting ~/.claude/projects logs after 30 days.")
    p_prot.add_argument("--days", type=int, default=99999, help="cleanupPeriodDays value to write (default: 99999).")
    p_prot.add_argument("--json", action="store_true")
    p_prot.set_defaults(func=_cmd_protect_claude)

    p_bun = sub.add_parser("bundle", help="Export or merge portable .p4m.json history bundles across machines.")
    p_bun.add_argument("bundle_action", choices=["export", "import"])
    p_bun.add_argument("file")
    p_bun.add_argument("--profile", default=None)
    p_bun.add_argument("--new-profile", action="store_true")
    p_bun.add_argument("--name", default=None)
    p_bun.set_defaults(func=_cmd_bundle)

    p_pred = sub.add_parser("predict", help="Predict your next follow-up prompt via the local daemon.")
    p_pred.add_argument("text", nargs="?", default="")
    p_pred.add_argument("--stdin", action="store_true")
    p_pred.add_argument("--surface", default="terminal")
    p_pred.add_argument("--profile", default=None)
    p_pred.add_argument("--model", default=None)
    p_pred.add_argument("--prefix", default="")
    p_pred.add_argument("--mode", default="hybrid", choices=["instant", "hybrid", "llm"])
    p_pred.add_argument("--json", action="store_true")
    p_pred.set_defaults(func=_cmd_predict)

    p_watch = sub.add_parser("watch-antigravity", help="Tail an Antigravity transcript.jsonl file.")
    p_watch.add_argument("transcript")
    p_watch.set_defaults(func=_cmd_watch_antigravity)

    args = parser.parse_args(raw_argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
