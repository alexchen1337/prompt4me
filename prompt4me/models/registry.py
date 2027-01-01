"""Registry of ultra-lightweight, mobile-capable sub-1B GGUF models."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    params: str
    quant: str
    filename: str
    download_url: str
    size_mb: int
    mobile_ram_mb: int
    tier: str
    summary: str
    license: str
    disable_thinking: bool = False
    recommended: bool = False

    def path_in(self, models_dir: Path) -> Path:
        return models_dir / self.filename

    def to_dict(self, models_dir: Path, active_model_id: str | None = None) -> dict:
        local_path = self.path_in(models_dir)
        installed = local_path.exists() and local_path.stat().st_size > 10 * 1024 * 1024
        actual_mb = round(local_path.stat().st_size / (1024 * 1024)) if installed else self.size_mb
        return {
            "id": self.id,
            "name": self.name,
            "params": self.params,
            "quant": self.quant,
            "filename": self.filename,
            "download_url": self.download_url,
            "size_mb": actual_mb,
            "mobile_ram_mb": self.mobile_ram_mb,
            "tier": self.tier,
            "summary": self.summary,
            "license": self.license,
            "disable_thinking": self.disable_thinking,
            "recommended": self.recommended,
            "installed": installed,
            "active": self.id == active_model_id,
        }


MODEL_CATALOG: dict[str, ModelSpec] = {
    "qwen3-0.6b": ModelSpec(
        id="qwen3-0.6b",
        name="Qwen3 0.6B",
        params="0.6B",
        quant="Q4_K_M",
        filename="Qwen3-0.6B-Q4_K_M.gguf",
        download_url=(
            "https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/resolve/main/"
            "Qwen3-0.6B-Q4_K_M.gguf"
        ),
        size_mb=378,
        mobile_ram_mb=580,
        tier="balanced",
        summary="Recommended default (~378 MB): 66–80% KV cache reuse, fast desktop + mobile CPU decode.",
        license="Apache-2.0",
        disable_thinking=True,
        recommended=True,
    ),
    "smollm2-360m": ModelSpec(
        id="smollm2-360m",
        name="SmolLM2 360M",
        params="360M",
        quant="Q4_K_M",
        filename="SmolLM2-360M-Instruct-Q4_K_M.gguf",
        download_url=(
            "https://huggingface.co/bartowski/SmolLM2-360M-Instruct-GGUF/resolve/main/"
            "SmolLM2-360M-Instruct-Q4_K_M.gguf"
        ),
        size_mb=258,
        mobile_ram_mb=420,
        tier="ultra-light",
        summary="Tiny mobile-first model (~258 MB) ideal for phones & instant CPU decode (~47 tok/s).",
        license="Apache-2.0",
        disable_thinking=False,
        recommended=False,
    ),
    "qwen3.5-0.8b": ModelSpec(
        id="qwen3.5-0.8b",
        name="Qwen3.5 0.8B",
        params="0.8B",
        quant="Q4_K_M",
        filename="Qwen3.5-0.8B-Q4_K_M.gguf",
        download_url=(
            "https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/"
            "Qwen3.5-0.8B-Q4_K_M.gguf"
        ),
        size_mb=507,
        mobile_ram_mb=780,
        tier="desktop-quality",
        summary="Optional hybrid SSM model (~507 MB): strong prose quality, lower KV cache reuse on CPU.",
        license="Apache-2.0",
        disable_thinking=True,
        recommended=False,
    ),
    "qwen3-1.7b": ModelSpec(
        id="qwen3-1.7b",
        name="Qwen3 1.7B",
        params="1.7B",
        quant="Q4_K_M",
        filename="Qwen3-1.7B-Q4_K_M.gguf",
        download_url=(
            "https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/resolve/main/"
            "Qwen3-1.7B-Q4_K_M.gguf"
        ),
        size_mb=1056,
        mobile_ram_mb=1500,
        tier="desktop-pro",
        summary="Highest desktop quality (~1 GB Q4_K_M) with minimal echoing & crisp persona match.",
        license="Apache-2.0",
        disable_thinking=True,
        recommended=False,
    ),
    "qwen2.5-0.5b": ModelSpec(
        id="qwen2.5-0.5b",
        name="Qwen2.5 0.5B",
        params="0.5B",
        quant="Q4_K_M",
        filename="qwen2.5-0.5b-instruct-q4_k_m.gguf",
        download_url=(
            "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/"
            "qwen2.5-0.5b-instruct-q4_k_m.gguf"
        ),
        size_mb=468,
        mobile_ram_mb=690,
        tier="balanced-fallback",
        summary="Battle-tested non-thinking instruct fallback with clean JSON adherence.",
        license="Apache-2.0",
        disable_thinking=False,
        recommended=False,
    ),
}


def get_model_spec(model_id: str) -> ModelSpec:
    if model_id not in MODEL_CATALOG:
        raise KeyError(f"Unknown model id: {model_id}. Options: {', '.join(MODEL_CATALOG)}")
    return MODEL_CATALOG[model_id]


def list_model_specs() -> list[ModelSpec]:
    return list(MODEL_CATALOG.values())
