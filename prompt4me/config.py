"""Runtime configuration and filesystem paths for prompt4me."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    home_dir: Path
    daemon_host: str
    daemon_port: int
    llama_host: str
    llama_port: int
    default_model_id: str
    threads: int
    context_size: int
    llama_release_tag: str = "b13876"

    @property
    def bin_dir(self) -> Path:
        return self.home_dir / "bin"

    @property
    def models_dir(self) -> Path:
        return self.home_dir / "models"

    @property
    def db_path(self) -> Path:
        return self.home_dir / "prompt4me.db"

    @property
    def llama_server_bin(self) -> Path:
        name = "llama-server.exe" if os.name == "nt" else "llama-server"
        return self.bin_dir / name

    @property
    def llama_base_url(self) -> str:
        return f"http://{self.llama_host}:{self.llama_port}"

    @property
    def daemon_base_url(self) -> str:
        return f"http://{self.daemon_host}:{self.daemon_port}"

    def ensure_dirs(self) -> None:
        self.home_dir.mkdir(parents=True, exist_ok=True)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    home_raw = os.environ.get("PROMPT4ME_HOME")
    home_dir = Path(home_raw).expanduser() if home_raw else Path.home() / ".prompt4me"
    cpu_count = os.cpu_count() or 4
    threads = int(os.environ.get("PROMPT4ME_THREADS", str(max(1, cpu_count))))
    return Settings(
        home_dir=home_dir,
        daemon_host=os.environ.get("PROMPT4ME_HOST", "127.0.0.1"),
        daemon_port=int(os.environ.get("PROMPT4ME_PORT", "47821")),
        llama_host=os.environ.get("PROMPT4ME_LLAMA_HOST", "127.0.0.1"),
        llama_port=int(os.environ.get("PROMPT4ME_LLAMA_PORT", "47822")),
        default_model_id=os.environ.get("PROMPT4ME_MODEL", "qwen3.5-0.8b"),
        threads=threads,
        context_size=int(os.environ.get("PROMPT4ME_CTX", "2048")),
    )


REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
