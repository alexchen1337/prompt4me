#!/usr/bin/env python3
"""Download prebuilt llama-server (with shared libs) and sub-1B GGUF models."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from prompt4me.config import Settings, load_settings
from prompt4me.models.registry import MODEL_CATALOG, get_model_spec


def _resolve_llama_asset(tag: str) -> tuple[str, str]:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "linux":
        if machine in ("x86_64", "amd64"):
            filename = f"llama-{tag}-bin-ubuntu-x64.tar.gz"
        elif machine in ("aarch64", "arm64"):
            filename = f"llama-{tag}-bin-ubuntu-arm64.tar.gz"
        else:
            raise RuntimeError(f"Unsupported Linux architecture: {machine}")
    elif system == "darwin":
        arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
        filename = f"llama-{tag}-bin-macos-{arch}.tar.gz"
    elif system == "windows":
        filename = f"llama-{tag}-bin-win-cpu-x64.zip"
    else:
        raise RuntimeError(f"Unsupported OS: {system}")
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{filename}"
    return filename, url


def _download_file(url: str, dest: Path, label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_suffix(dest.suffix + ".part")
    print(f"[setup] Downloading {label} -> {dest}", flush=True)
    with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0)
        downloaded = 0
        last_pct = -10
        with part_path.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    if pct >= last_pct + 20 or pct == 100:
                        mb = downloaded / (1024 * 1024)
                        tot_mb = total / (1024 * 1024)
                        print(f"  {pct:3d}% ({mb:.1f} / {tot_mb:.1f} MB)", flush=True)
                        last_pct = pct
    os.replace(part_path, dest)
    print(f"[setup] Saved {dest} ({dest.stat().st_size / (1024 * 1024):.1f} MB)", flush=True)


def install_llama_server(settings: Settings, force: bool = False) -> Path:
    settings.ensure_dirs()
    if settings.llama_server_bin.exists() and not force:
        print(f"[setup] llama-server already installed at {settings.llama_server_bin}")
        return settings.llama_server_bin

    filename, url = _resolve_llama_asset(settings.llama_release_tag)
    with tempfile.TemporaryDirectory(prefix="prompt4me_llama_") as tmpdir:
        tmp = Path(tmpdir)
        archive_path = tmp / filename
        _download_file(url, archive_path, f"llama.cpp {settings.llama_release_tag} ({filename})")

        extract_dir = tmp / "extracted"
        extract_dir.mkdir()
        if filename.endswith(".tar.gz"):
            with tarfile.open(archive_path, "r:gz") as tf:
                tf.extractall(extract_dir, filter="data")
        elif filename.endswith(".zip"):
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(extract_dir)
        else:
            raise RuntimeError(f"Unsupported archive format: {filename}")

        copied_libs = 0
        found_server = False
        for item in extract_dir.rglob("*"):
            if item.is_dir():
                continue
            name = item.name
            is_server = name in ("llama-server", "llama-server.exe")
            is_cli = name in ("llama-cli", "llama-cli.exe")
            is_lib = (
                ".so" in name
                or name.endswith(".dylib")
                or name.endswith(".dll")
            )
            if not (is_server or is_cli or is_lib):
                continue
            target = settings.bin_dir / name
            if target.exists() or target.is_symlink():
                target.unlink()
            if item.is_symlink():
                link_target = os.readlink(item)
                os.symlink(link_target, target)
            else:
                shutil.copy2(item, target)
                if is_server or is_cli or name.endswith(".so") or ".so." in name:
                    mode = target.stat().st_mode
                    target.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            if is_server:
                found_server = True
            elif is_lib:
                copied_libs += 1

        if not found_server:
            raise RuntimeError(f"Could not find llama-server binary inside {filename}")

        print(
            f"[setup] Installed llama-server + {copied_libs} shared library entries into {settings.bin_dir}",
            flush=True,
        )
    return settings.llama_server_bin


def download_models(settings: Settings, model_ids: list[str], force: bool = False) -> list[Path]:
    settings.ensure_dirs()
    paths: list[Path] = []
    for mid in model_ids:
        spec = get_model_spec(mid)
        dest = spec.path_in(settings.models_dir)
        if dest.exists() and dest.stat().st_size > 10 * 1024 * 1024 and not force:
            mb = dest.stat().st_size / (1024 * 1024)
            print(f"[setup] Model {spec.id} already downloaded ({mb:.1f} MB): {dest}")
            paths.append(dest)
            continue
        _download_file(spec.download_url, dest, f"{spec.name} ({spec.quant})")
        paths.append(dest)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Setup llama-server and tiny GGUF models for prompt4me.")
    parser.add_argument(
        "--models",
        nargs="+",
        default=["qwen3-0.6b", "smollm2-360m"],
        choices=list(MODEL_CATALOG.keys()),
        help="Model IDs to download.",
    )
    parser.add_argument("--skip-llama", action="store_true", help="Only download models.")
    parser.add_argument("--skip-models", action="store_true", help="Only install llama-server.")
    parser.add_argument("--force", action="store_true", help="Re-download existing files.")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not args.skip_llama:
        install_llama_server(settings, force=args.force)
    if not args.skip_models:
        download_models(settings, args.models, force=args.force)
    print("[setup] Done!", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
