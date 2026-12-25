"""The sessions a listing chose and what it left out."""
from dataclasses import dataclass

from harness_stores import Session

__all__ = ["Selection"]


@dataclass(frozen=True)
class Selection:
    sessions: list[Session]   # to show, in order
    total: int                # matching sessions, shown or not
    coverage: dict            # the JSON fields saying what was skipped, excluded or absent
    notes: list[str]          # the same for a person, opening with the count
