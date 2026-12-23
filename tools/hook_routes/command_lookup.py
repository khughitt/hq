"""Find a policy command as relay does: by name, in the host's list, never on the inherited PATH."""
import os
from pathlib import Path

__all__ = ["first_candidate"]


def first_candidate(name: str, directories: list[str]) -> tuple[Path | None, str | None]:
    """relay's rule for a subscriber command: the first candidate that exists decides.

    Returns the command, or why the deciding candidate is unusable, or neither when none exists."""
    for directory in directories:
        candidate = Path(directory) / name
        try:
            candidate.lstat()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate, None
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            return None, f"cannot inspect {candidate}: {error.strerror}"
        return None, f"{candidate} is not an executable regular file"
    return None, None
