"""harnesses.toml names the harnesses only; hq tracks no operator config."""
import subprocess
import tomllib
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent
RETIRED = (
    "harnesses/claude/settings.json", "harnesses/claude/work/settings.json", "harnesses/codex/config.toml",
    "harnesses/codex/hooks.json", "harnesses/codex/work/hooks.json", "harnesses/agy/settings.json",
    "harnesses/agy/hooks.json", "harnesses/pi/settings.json", "harnesses/hook-routes.toml",
    "harnesses/qualification", "harnesses/codex/ssh-guide.md", "harnesses/codex/archive",
    "harnesses/claude/archive", "docs/live-state.md", ".githooks/harness-state-clean", ".githooks/codex-trust",
    ".githooks/live-picks", ".githooks/post-checkout", ".githooks/post-merge", ".githooks/post-rewrite",
    ".githooks/harness_state.py",
)


def test_manifest_has_no_live_state():
    data = tomllib.loads((CHECKOUT / "harnesses.toml").read_text())
    assert data["schema"] == 1
    assert all(entry == {} for entry in data["harnesses"].values()), data["harnesses"]


def test_no_tracked_operator_files():
    tracked = subprocess.run(["git", "-C", str(CHECKOUT), "ls-files", "--", *RETIRED], check=True,
                             capture_output=True, text=True).stdout.split()
    templates = subprocess.run(["git", "-C", str(CHECKOUT), "ls-files", "--", "relay/subscribers.*.json"],
                               check=True, capture_output=True, text=True).stdout.split()
    assert tracked == [] and templates == []


def test_gitattributes_routes_nothing_to_a_filter():
    path = CHECKOUT / ".gitattributes"
    assert not path.exists() or "filter=" not in path.read_text()
