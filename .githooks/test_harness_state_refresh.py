"""The harness-state refresh heals detached agy settings through harness-links and nothing else."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).parent

STUB = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
Path({record!r}).write_text(json.dumps({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}}))
sys.exit({status})
"""


@pytest.fixture
def checkout(tmp_path):
    """The refresh beside a harness-links stub that records how it was called."""
    root = tmp_path / "hq"
    (root / ".githooks").mkdir(parents=True)
    (root / "tools").mkdir()
    shutil.copy2(HOOKS / "harness-state-refresh", root / ".githooks" / "harness-state-refresh")
    return root


def stub(root, tmp_path, status=0):
    record = tmp_path / "called.json"
    tool = root / "tools" / "harness-links"
    tool.write_text(STUB.format(record=str(record), status=status))
    tool.chmod(0o755)
    return record


def refresh(root, tmp_path, payload='{"hook_event_name":"Stop"}'):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run([sys.executable, str(root / ".githooks" / "harness-state-refresh")], cwd=home,
                          input=payload, text=True, capture_output=True,
                          env={"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"})


def test_refresh_runs_only_heal_and_passes_no_payload(checkout, tmp_path):
    record = stub(checkout, tmp_path)
    done = refresh(checkout, tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(record.read_text()) == {"argv": ["--heal"], "stdin": ""}


@pytest.mark.parametrize("status", [1, 2, 3])
def test_refresh_reports_any_heal_failure_as_exit_1(checkout, tmp_path, status):
    """Exit 2 from a Stop hook blocks Claude Code's stop; the refresh never passes it through."""
    stub(checkout, tmp_path, status)
    assert refresh(checkout, tmp_path).returncode == 1


def test_refresh_reads_no_git_state(checkout, tmp_path):
    """No repository around it, no filter config: the refresh still only heals."""
    record = stub(checkout, tmp_path)
    assert refresh(checkout, tmp_path, payload="").returncode == 0
    assert json.loads(record.read_text())["argv"] == ["--heal"]
