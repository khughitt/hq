"""Make HQ's internal packages available from the relocated test tree."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from session_archive.testing import archive, home, manifest  # noqa: E402,F401
