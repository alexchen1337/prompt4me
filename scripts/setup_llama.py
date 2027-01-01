#!/usr/bin/env python3
"""Thin wrapper delegating to packaged prompt4me.setup_runtime."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from prompt4me.setup_runtime import download_models, install_llama_server, main

__all__ = ["download_models", "install_llama_server", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
