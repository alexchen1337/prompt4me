"""Context adapter protocol for surface-agnostic prediction."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..schemas import SurfaceAdapterInfo


@dataclass
class ContextAdapter:
    id: str
    name: str
    surface: str
    mode: str  # "active" | "ready" | "protocol"
    description: str
    capabilities: list[str] = field(default_factory=list)
    endpoint: str | None = None

    def to_info(self) -> SurfaceAdapterInfo:
        return SurfaceAdapterInfo(
            id=self.id,
            name=self.name,
            surface=self.surface,
            mode=self.mode,  # type: ignore[arg-type]
            description=self.description,
            capabilities=self.capabilities,
            endpoint=self.endpoint,
        )
