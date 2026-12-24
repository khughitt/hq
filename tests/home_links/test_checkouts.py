"""project_checkouts turns one `tasks resolve` batch into paths, or names what is wrong."""
import json
import subprocess
from pathlib import Path

import pytest

from home_links import checkouts
from home_links.checkouts import CheckoutError, project_checkouts

HERE = {"input": "here", "kind": "prefix", "status": "resolved", "root": "/overlay/here",
        "entry": {}, "checkout": "/code/here"}
MOVED = {"input": "moved", "kind": "prefix", "status": "unregistered", "checkout": "/code/moved",
         "routed": {"prefix": "moved", "records_host": "authority"}}
ABSENT = {"input": "gone", "kind": "prefix", "status": "resolved", "root": "/code/gone",
          "missing": True, "entry_error": "it is not on this machine"}
RECORDS_GONE = {"input": "det", "kind": "prefix", "status": "resolved", "root": "/code/det",
                "checkout": "/code/det", "entry_error": "it is not on this machine"}


@pytest.fixture
def answer(monkeypatch):
    """Answer the lookup with these rows (or raw output) and record each command."""
    calls = []

    def set_answer(*rows, stdout=None, returncode=0, stderr=""):
        def run(command, **kwargs):
            calls.append(command)
            text = json.dumps({"results": rows, "warnings": []}) if stdout is None else stdout
            return subprocess.CompletedProcess(command, returncode, text, stderr)
        monkeypatch.setattr(checkouts.subprocess, "run", run)
        return calls
    return set_answer


def test_one_batch_gives_every_path_a_row_names(answer):
    calls = answer(HERE, MOVED, ABSENT, RECORDS_GONE)
    assert project_checkouts(["here", "moved", "gone", "det"]) == {
        "here": Path("/code/here"), "moved": Path("/code/moved"),
        "gone": Path("/code/gone"), "det": Path("/code/det")}
    assert calls == [["tasks", "resolve", "--json", "--", "here", "moved", "gone", "det"]]


@pytest.mark.parametrize("row, message", [
    ({"kind": "prefix", "status": "unregistered"}, "bad: project is not registered"),
    ({"kind": "prefix", "status": "resolved", "root": "/code/bad", "entry_error": "bad TOML"},
     "bad: .*bad TOML"),
    # What a tasks from before `checkout` answers for every registered project.
    ({"kind": "prefix", "status": "resolved", "root": "/code/bad", "entry": {}},
     "bad: .*no checkout.*update tasks"),
    ({"kind": "prefix", "status": "resolved", "root": "", "entry": {}, "checkout": ""},
     "bad: .*not an absolute path"),
    ({"kind": "prefix", "status": "resolved", "root": "code/bad", "missing": True},
     "bad: .*'code/bad' is not an absolute path"),
    ({"kind": "path", "status": "resolved", "root": "/code/bad", "checkout": "/code/bad"},
     "bad: not a project prefix"),
    ({"kind": "invalid", "status": "invalid", "detail": "expected an id"}, "bad: not a project prefix"),
])
def test_a_project_without_a_path_fails_by_name(answer, row, message):
    answer(HERE, {"input": "bad", **row})
    with pytest.raises(CheckoutError, match=message):
        project_checkouts(["here", "bad"])


@pytest.mark.parametrize("stdout", [
    "not json", "[]", "{}", '{"results": 3}', '{"results": [1]}', '{"results": []}',
    '{"results": [{"input": "here"}]}',
    '{"results": [{"input": "here", "kind": "prefix", "status": "resolved", "checkout": 3}]}',
    '{"results": [{"input": "here", "kind": "prefix", "status": "resolved", "missing": true}]}',
    '{"results": [{"input": "other", "kind": "prefix", "status": "unregistered"}]}',
])
def test_malformed_output_is_an_error_not_a_miss(answer, stdout):
    answer(stdout=stdout)
    with pytest.raises(CheckoutError, match="cannot read `tasks resolve`"):
        project_checkouts(["here"])


def test_a_failed_command_reports_its_reason(answer):
    answer(stdout="", returncode=1, stderr="records route is invalid\n")
    with pytest.raises(CheckoutError, match="`tasks resolve` failed: records route is invalid"):
        project_checkouts(["here"])


def test_a_missing_command_is_an_error(monkeypatch):
    def run(*_, **__):
        raise FileNotFoundError("tasks")
    monkeypatch.setattr(checkouts.subprocess, "run", run)
    with pytest.raises(CheckoutError, match="cannot run `tasks resolve`"):
        project_checkouts(["here"])
