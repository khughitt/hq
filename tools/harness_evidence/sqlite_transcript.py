"""Native SQLite evidence fields shared by the episode adapters."""
from dataclasses import dataclass

__all__ = ["DecodedEvent"]


@dataclass(frozen=True)
class DecodedEvent:
    position: tuple[str, int]
    role: str
    at_ms: int
    kind: str
    basis: str = "recorded"
    text: str = ""
    context: str = ""
    provider_id: str | None = None
    tool: str | None = None
    command: str | None = None
    call_position: tuple[str, int] | None = None
    error: bool | None = None
    finish: str | None = None
    raw_sha256: str | None = None
    malformed: bool = False
    unsupported: bool = False
