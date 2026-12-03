"""Deterministic capability evidence and fixture-free pinned package operation."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tomllib

from harness_evidence import DECODER_VERSION, homes, index_agy, index_pi
from harness_evidence_testing import FIXTURES, path_of

TOOLS = Path(__file__).resolve().parent
ARTIFACT = TOOLS / "harness_evidence" / "capabilities.json"


def environment(tmp_path):
    home = tmp_path / "user-home"
    home.mkdir(parents=True, exist_ok=True)
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}


def command(root, env, *args, stdin=None):
    return subprocess.run([str(root / "tools/harness-evidence"), *args], cwd=root,
                          env=env, input=stdin, capture_output=True, text=True, timeout=60)


def git(root, env, *args):
    result = subprocess.run(["git", *args], cwd=root, env=env,
                            capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


def fixture_repo(tmp_path):
    root = tmp_path / "repo"
    (root / "tools").mkdir(parents=True)
    shutil.copytree(TOOLS / "harness_evidence", root / "tools/harness_evidence",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(TOOLS / "harness-evidence", root / "tools/harness-evidence")
    shutil.copy2(TOOLS / "hq", root / "tools/hq")
    shutil.copytree(TOOLS / "fixtures/harness-evidence", root / "tools/fixtures/harness-evidence")
    shutil.copytree(FIXTURES, root / "tools/fixtures/session-logs")
    (root / ".gitignore").write_text("__pycache__/\n")
    env = environment(tmp_path)
    git(root, env, "init", "-q")
    assert Path(git(root, env, "rev-parse", "--show-toplevel").decode().strip()) == root.resolve()
    assert Path(git(root, env, "rev-parse", "--absolute-git-dir").decode().strip()).is_relative_to(root.resolve())
    git(root, env, "add", ".")
    git(root, env, "commit", "-qm", "fixture")
    return root, env


def build_in(root, env):
    result = command(root, env, "capabilities", "--build")
    assert result.returncode == 0, result.stderr
    return (root / "tools/harness_evidence/capabilities.json").read_bytes()


def test_committed_artifact_equals_a_fresh_build(tmp_path):
    root, env = fixture_repo(tmp_path)
    assert build_in(root, env) == ARTIFACT.read_bytes()


def test_recorded_identity_capability_uses_only_qualifying_native_field(tmp_path):
    from harness_evidence.capabilities import build
    (tmp_path / "one.jsonl").write_text('{"type":"user","sessionId":"recorded"}\n')
    catalogue = tmp_path / "CATALOGUE.toml"
    catalogue.write_text('[[sample]]\npath="one.jsonl"\nharness="claude-code"\nversion="test"\nprovenance="synthetic"\n')
    evidence = build(catalogue)["harnesses"]["claude-code"]
    assert evidence["fields"]["header.recorded_identity.session"]["provenance"] == ["sessionId"]
    assert "header.recorded_identity.session" in evidence["versions"]["test"]["fields_seen"]["synthetic"]
    (tmp_path / "one.jsonl").write_text('{"type":"user","sessionId":"recorded","cwd":"/selected",'
                                      '"timestamp":"2026-11-11T23:59:00Z"}\n')
    seen = build(catalogue)["harnesses"]["claude-code"]["versions"]["test"]["fields_seen"]["synthetic"]
    assert "header.start_ms" in seen
    (tmp_path / "one.jsonl").write_text('{"type":"user","sessionId":"side","isSidechain":true}\n')
    assert "header.recorded_identity.session" not in build(catalogue)["harnesses"]["claude-code"]["versions"]["test"]["fields_seen"]["synthetic"]


def test_build_is_independent_of_revision_dirty_state_and_host_path(tmp_path):
    root, env = fixture_repo(tmp_path / "one")
    first = build_in(root, env)
    (root / "tools/harness_evidence/extra.py").write_text("# changed revision\n")
    git(root, env, "add", ".")
    git(root, env, "commit", "-qm", "changed revision")
    (root / "tools/harness_evidence/extra.py").write_text("# dirty package\n")
    assert build_in(root, env) == first
    other, other_env = fixture_repo(tmp_path / "elsewhere")
    assert build_in(other, other_env) == first
    assert b'"revision"' not in first and b'"dirty"' not in first
    assert str(tmp_path).encode() not in first


def test_served_view_attaches_current_identity_without_writing_artifact(tmp_path):
    root, env = fixture_repo(tmp_path)
    artifact = root / "tools/harness_evidence/capabilities.json"
    before = artifact.read_bytes(), artifact.stat().st_mtime_ns
    for dirty in (False, True):
        if dirty:
            (root / "tools/harness_evidence/extra.py").write_text("# dirty\n")
        result = command(root, env, "capabilities", "--json")
        assert result.returncode == 0, result.stderr
        view = json.loads(result.stdout)
        identity = json.loads(command(root, env, "version", "--json").stdout)["decoder"]
        assert view.pop("decoder") == identity
        assert view == json.loads(before[0])
    assert (artifact.read_bytes(), artifact.stat().st_mtime_ns) == before


def test_artifact_covers_catalogue_hashes_and_keeps_provenance_separate():
    artifact = json.loads(ARTIFACT.read_bytes())
    catalogue = (FIXTURES / "CATALOGUE.toml").read_bytes()
    samples = tomllib.loads(catalogue.decode())["sample"]
    index_root = TOOLS / "fixtures/harness-evidence"
    index_samples = tomllib.loads((index_root / "CATALOGUE.toml").read_text())["sample"]
    exceptions = json.loads((index_root / "relay-exceptions.json").read_bytes())
    sample_names = ({s["path"] for s in index_samples} | {case["path"] for case in exceptions}
                    | {"relay-exceptions.json"})
    assert set(artifact) == {"schema", "decoder_version", "built_from", "evidence_rule", "harnesses"}
    assert artifact["built_from"] == {
        "catalogue_sha256": hashlib.sha256(catalogue).hexdigest(),
        "index_catalogue_sha256": hashlib.sha256((TOOLS / "fixtures/harness-evidence/CATALOGUE.toml").read_bytes()).hexdigest(),
        "index_samples": {name: hashlib.sha256((index_root / name).read_bytes()).hexdigest() for name in sample_names},
        "samples": {s["path"]: hashlib.sha256((FIXTURES / s["path"]).read_bytes()).hexdigest()
                    for s in samples},
    }
    assert len(samples) == 245
    assert set(artifact["harnesses"]) == set(homes.SLUG.values())
    default_roots = {
        "claude-code": [".claude/projects", ".claude-work/projects"],
        "codex": [".codex/sessions", ".codex/archived_sessions",
                  ".codex-work/sessions", ".codex-work/archived_sessions"],
        "agy": [".gemini/antigravity-cli/brain"],
        "pi": [".pi/agent/sessions"],
    }
    for slug, harness in artifact["harnesses"].items():
        assert harness.get("discovery") == {"default_roots": default_roots[slug]}, slug
        assert set(harness) == {"record_kinds", "fields", "labels", "versions", "exceptions",
                                "header", "index", "discovery", "consumer"} | (
            {"side_inputs"} if slug in ("agy", "pi") else set())
        expected_cases = [case for case in exceptions if case["reader"].startswith(slug + "-")]
        wakes = [sample for sample in index_samples if sample["profile"] == "wake" and sample["harness"] == slug]
        assert harness["exceptions"] == expected_cases + [
            {"reader": "wake-judge", "sample": s["path"], "version": s["version"],
             "expected": s["expected"], "source": s["source"]} for s in wakes]
        assert harness["header"] == {"implemented": True, "line_limit": 50}
        if slug == "codex":
            assert harness["fields"]["response.usage.input_uncached"]["coverage_keys"] == [
                "applied:usage/input:input_tokens", "applied:usage/input:cached_input_tokens"]
            assert harness["index"]["features"]["stateful_execution"] is True
        elif slug == "agy":  # Index declarations only: agy has no reader decode.
            assert harness["side_inputs"] == index_agy.SIDE_INPUTS
            assert set(harness["side_inputs"]) == {"agy_conversation_summaries"}
            assert harness["record_kinds"] == [] and harness["labels"] == {}
            assert harness["fields"]["results[].exit_code"]["coverage_keys"] == ["applied:exit_line/input:exit_code"]
            assert harness["index"]["mode"] == "incremental" and harness["index"]["resume"]
        elif slug == "pi":
            assert harness["side_inputs"] == index_pi.SIDE_INPUTS
            assert set(harness["side_inputs"]) == {"pi_parent_sessions"}
            observed = harness["versions"]["unknown"]
            assert observed["observed"] == ["pi/sanitized-observed.jsonl"]
            assert "response.usage.output" in observed["fields_seen"]["observed"]
            assert harness["index"]["absent"]["response.usage.thinking"] == "not_recorded"
            assert harness["index"]["absent"]["response.usage.cache_write"] == "not_recorded"
            assert harness["index"]["mode"] == "incremental" and harness["index"]["resume"]
        else:
            assert harness["fields"]["calls[].raw_path"]["provenance"] == [
                "message.content[].input.file_path", "message.content[].input.notebook_path"]
            assert harness["fields"]["response.usage.input_uncached"]["coverage_keys"] == [
                "applied:usage/input:input_tokens"]
            assert harness["index"]["mode"] == "incremental" and harness["index"]["resume"]
        for version, value in harness["versions"].items():
            assert set(value) == {"synthetic", "observed", "fields_seen"}
            for provenance in ("synthetic", "observed"):
                expected = [s["path"] for s in samples
                            if s["harness"] == slug and s["version"] == version and s["provenance"] == provenance]
                expected += [s["profile"] + ":" + s["path"] for s in index_samples
                             if s["harness"] == slug and s["version"] == version and s["provenance"] == provenance]
                assert value[provenance] == sorted(expected)
                if not value[provenance]:
                    assert value["fields_seen"][provenance] == []
    assert set(artifact["harnesses"]["codex"]["versions"]) == {"0.156.1", "0.163.0", "0.164.0", "unknown"}
    assert ARTIFACT.read_text() == json.dumps(artifact, sort_keys=True, indent=1) + "\n"


def native_values(value, path):
    """Resolve documented dotted native paths, with [] denoting each array item."""
    if not path:
        return [value]
    key, _, rest = path.partition(".")
    many = key.endswith("[]")
    child = value.get(key[:-2] if many else key) if isinstance(value, dict) else None
    return [v for item in (child if isinstance(child, list) else []) for v in native_values(item, rest)] \
        if many else [] if child is None else native_values(child, rest)


def test_every_declared_native_path_occurs_in_its_harness_samples():
    from harness_evidence.capabilities import DECLARED
    samples = tomllib.loads((FIXTURES / "CATALOGUE.toml").read_text())["sample"]
    for slug, fields in DECLARED.items():
        native = []
        for sample in samples:
            if sample["harness"] != slug:
                continue
            for line in (FIXTURES / sample["path"]).read_bytes().splitlines():
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(value, dict):
                    native.append(value)
        index_root = TOOLS / "fixtures/harness-evidence"
        for sample in tomllib.loads((index_root / "CATALOGUE.toml").read_text())["sample"]:
            if sample["harness"] == slug:
                native += [json.loads(line) for line in (index_root / sample["path"]).read_bytes().splitlines()]
        for field, paths in fields.items():
            if (slug, field) == ("codex", "filename_identity.index_thread"):
                assert paths == []  # A filename convention, never native record evidence.
                continue
            if not paths:  # A declared absence, or a convention from the path, reads no native field.
                from harness_evidence.index_adapters import ADAPTERS
                proof = ADAPTERS[slug].provenance_defaults()[field]
                assert proof["rule"].startswith("absent:") or proof["basis"] == "convention", (slug, field)
            for path in paths:
                if (slug, field, path) in (("claude-code", "header.cwd", "payload.cwd"),
                                           ("codex", "header.cwd", "cwd")):
                    # An old selector-policy branch, not a Claude emission claim.
                    # Its unchanged Codex sample bytes exercise a Claude-placed header.
                    from harness_evidence import header
                    sample = FIXTURES / (path_of("XA") if slug == "claude-code" else "index/sizes.jsonl")
                    info = sample.stat()
                    request = {"id": 1, "files": [{"path": str(sample), "size": info.st_size,
                               "identity": {"device": info.st_dev, "inode": info.st_ino}}],
                               "roots": [{"harness": slug, "path": str(FIXTURES)}]}
                    out, err = io.StringIO(), io.StringIO()
                    assert header.run(io.StringIO(json.dumps(request) + "\n"), out, err,
                                      {"schema": "harness-evidence/1", "decoder": {"revision": "test"}}) == 0
                    row = json.loads(out.getvalue().splitlines()[0])
                    from test_harness_evidence_header import old_peek_cwd
                    assert row["header"]["cwd"] == old_peek_cwd(sample)
                    first = json.loads(sample.read_bytes().splitlines()[0])
                    assert native_values(first, path) == [row["header"]["cwd"]]
                    assert row["provenance"]["cwd"]["native_paths"] == [path]
                    continue
                if slug == "agy" and path.startswith("conversation_summaries."):
                    # A side-input column: it must be one agy_summaries reads and the SQL
                    # fixtures beside the agy samples write.
                    from harness_evidence import agy_summaries
                    column = path.removeprefix("conversation_summaries.")
                    assert column in agy_summaries.COLUMNS, path
                    assert any(column_values(sql, column) for sql in FIXTURES.glob("agy*/.gemini/antigravity-cli/*.sql")), path
                    continue
                assert any(native_values(row, path) for row in native), (slug, field, path)


def column_values(sql, column):
    """The nonempty values a fixture's summaries rows hold in `column`, read from the table
    the SQL builds (not its text), so a column no row fills is not evidence."""
    import sqlite3
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(sql.read_text())
        names = [row[1] for row in connection.execute("PRAGMA table_info(conversation_summaries)")]
        if column not in names:
            return []
        return [value for (value,) in connection.execute(f"SELECT {column} FROM conversation_summaries")
                if value not in (None, "")]
    finally:
        connection.close()


def test_fields_seen_require_native_evidence_but_keep_false_and_zero(tmp_path):
    from harness_evidence.capabilities import build
    samples = tmp_path / "samples"
    samples.mkdir()
    (samples / "one.jsonl").write_text(json.dumps({"type": "session_meta", "payload": {"id": "root"}}) + "\n")
    (samples / "two.jsonl").write_text("\n".join(json.dumps(row) for row in [
        {"type": "session_meta", "payload": {"id": "child", "source": {
            "subagent": {"thread_spawn": {"parent_thread_id": "root", "depth": 0}}}}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c",
                                               "output": {"success": True, "content": "ok"}}},
    ]) + "\n")
    catalogue = samples / "CATALOGUE.toml"
    catalogue.write_text('[[sample]]\npath="one.jsonl"\nharness="codex"\nversion="absent"\nprovenance="synthetic"\n'
                         '[[sample]]\npath="two.jsonl"\nharness="codex"\nversion="present"\nprovenance="observed"\n')
    versions = build(catalogue)["harnesses"]["codex"]["versions"]
    absent = versions["absent"]["fields_seen"]["synthetic"]
    present = versions["present"]["fields_seen"]["observed"]
    assert "header.depth" not in absent and "header.child" not in absent
    assert "turn_end_message" not in absent and "abort_reason" not in absent
    assert "call.is_error" in present and "header.depth" in present
    assert versions["present"]["synthetic"] == []


def test_header_defaults_cannot_borrow_native_evidence_from_later_metadata(tmp_path):
    from harness_evidence.capabilities import build
    (tmp_path / "one.jsonl").write_text("\n".join(json.dumps(row) for row in [
        {"type": "session_meta", "payload": {"id": "root"}},
        {"type": "session_meta", "payload": {"id": "inherited", "source": {
            "subagent": {"thread_spawn": {"parent_thread_id": "other", "agent_path": "/root/child", "depth": 2}}}}},
    ]) + "\n")
    catalogue = tmp_path / "CATALOGUE.toml"
    catalogue.write_text('[[sample]]\npath="one.jsonl"\nharness="codex"\nversion="test"\nprovenance="synthetic"\n')
    seen = build(catalogue)["harnesses"]["codex"]["versions"]["test"]["fields_seen"]["synthetic"]
    assert "header.depth" not in seen and "header.agent_path" not in seen


def test_absent_fork_marker_and_empty_origin_markers_remain_unobserved(tmp_path):
    from harness_evidence.capabilities import build
    (tmp_path / "one.jsonl").write_text(json.dumps({"type": "user", "sessionId": "s",
        "message": {"content": "plain text"}}) + "\n")
    catalogue = tmp_path / "CATALOGUE.toml"
    catalogue.write_text('[[sample]]\npath="one.jsonl"\nharness="claude-code"\nversion="test"\nprovenance="synthetic"\n')
    seen = build(catalogue)["harnesses"]["claude-code"]["versions"]["test"]["fields_seen"]["synthetic"]
    assert "header.forked" not in seen and "header.markers" not in seen
    assert "origin.markers" not in seen
    # Explicit false from source text still counts, unlike an empty marker/default list.
    assert "origin.unrecognized_tag.lead" in seen


def test_sidecars_and_uncatalogued_siblings_do_not_affect_build(tmp_path, monkeypatch):
    from harness_evidence.capabilities import build
    root, env = fixture_repo(tmp_path)
    before = build_in(root, env)
    fixtures = root / "tools/fixtures/session-logs"
    sidecar = next(fixtures.rglob("*.meta.json"))
    sidecar.write_text('{"toolUseId":"changed-unpinned-input"}\n')
    (sidecar.parent / "agent-uncatalogued.jsonl").write_text('{"type":"user","sessionId":"extra"}\n')
    assert build_in(root, env) == before
    catalogue = FIXTURES / "CATALOGUE.toml"
    allowed = {catalogue, *(FIXTURES / s["path"] for s in tomllib.loads(catalogue.read_text())["sample"])}
    index_catalogue = TOOLS / "fixtures/harness-evidence/CATALOGUE.toml"
    allowed.update({index_catalogue, *(index_catalogue.parent / s["path"] for s in tomllib.loads(index_catalogue.read_text())["sample"])})
    exception_catalogue = index_catalogue.parent / tomllib.loads(index_catalogue.read_text())["relay_exceptions"]
    allowed.add(exception_catalogue)
    allowed.update(index_catalogue.parent / case["path"] for case in json.loads(exception_catalogue.read_bytes()))
    read_bytes = Path.read_bytes

    def catalogued_bytes(path):
        assert path in allowed, f"uncatalogued read: {path}"
        return read_bytes(path)

    def no_discovery(*_args, **_kwargs):
        raise AssertionError("capability builds must not discover uncatalogued siblings")

    monkeypatch.setattr(Path, "read_bytes", catalogued_bytes)
    monkeypatch.setattr(Path, "glob", no_discovery)
    assert build(catalogue, index_catalogue=index_catalogue) == json.loads(before)


def test_nontext_content_does_not_establish_text_or_marker_fields(tmp_path):
    from harness_evidence.capabilities import build
    (tmp_path / "one.jsonl").write_text(json.dumps({"type": "user", "sessionId": "s",
        "message": {"content": [{"type": "image", "source": {"data": "example"}}]}}) + "\n")
    catalogue = tmp_path / "CATALOGUE.toml"
    catalogue.write_text('[[sample]]\npath="one.jsonl"\nharness="claude-code"\nversion="test"\nprovenance="synthetic"\n')
    seen = build(catalogue)["harnesses"]["claude-code"]["versions"]["test"]["fields_seen"]["synthetic"]
    assert "text" not in seen
    assert "origin.unrecognized_tag.lead" not in seen and "origin.unrecognized_tag.joined" not in seen


def test_text_view_is_a_table_and_never_claims_support(tmp_path):
    result = command(TOOLS.parent, environment(tmp_path), "capabilities")
    assert result.returncode == 0, result.stderr
    assert "supported" not in result.stdout.lower()
    assert "untested" in result.stdout.lower()
    assert "claude-code" in result.stdout and "codex" in result.stdout
    assert "provenance" in result.stdout and "catalogue_sha256" in result.stdout


def test_extracted_git_package_runs_every_command_without_checkout_or_fixtures(tmp_path):
    root, env = fixture_repo(tmp_path)
    archive = git(root, env, "archive", "HEAD", "tools/harness_evidence", "tools/harness-evidence")
    copy = tmp_path / "extracted"
    copy.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(copy, filter="data")
    (copy / "tools/harness_evidence/REVISION").write_text("a" * 40 + "\n")
    sample_dir = tmp_path / "sources"
    sample_dir.mkdir()
    sample = sample_dir / "rollout-t-T.jsonl"
    shutil.copy2(FIXTURES / path_of("XA"), sample)
    # Remove the original checkout to catch accidental fallback reads.
    shutil.rmtree(root)
    assert not (copy / "tools/fixtures").exists() and not (copy / ".git").exists()
    for args in [("version", "--json"), ("capabilities", "--json"),
                 ("discover", "--root", f"codex={sample_dir}")]:
        result = command(copy, env, *args)
        assert result.returncode == 0, result.stderr
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        assert all(row["decoder"]["revision"] == "a" * 40 for row in rows)
        assert all(row["decoder"]["version"] == DECODER_VERSION for row in rows)
        if args[0] == "discover":
            assert next(row for row in rows if row["object"] == "file")["filename_lookup"] == {
                "session_ids": ["T"], "basis": "convention", "rule": "rollout_name_lookup"}
    request = {"id": 1, "files": [{"path": str(sample), "size": sample.stat().st_size}], "roots": []}
    result = command(copy, env, "decode", stdin=json.dumps(request) + "\n")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows[-1]["object"] == "request_end"
    assert next(row for row in rows if row["object"] == "file_end")["status"] == "ok"
    claude = sample_dir / "claude.jsonl"
    claude.write_bytes((FIXTURES / "index/sizes.jsonl").read_bytes())
    info = claude.stat()
    request = {"id": 2, "files": [{"path": str(claude), "size": info.st_size,
               "identity": {"device": info.st_dev, "inode": info.st_ino}}],
               "roots": [{"harness": "claude-code", "path": str(sample_dir)}]}
    result = command(copy, env, "header", stdin=json.dumps(request) + "\n")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows[0]["header"]["cwd"] == "/w/project"
    assert rows[0]["decoder"]["revision"] == "a" * 40
    assert rows[-1]["object"] == "request_end" and rows[-1]["files"] == 1
    result = command(copy, env, "capabilities", "--build")
    assert result.returncode == 2 and "hq checkout" in result.stderr


def test_missing_artifact_fails_instead_of_building_from_fixtures(tmp_path):
    root, env = fixture_repo(tmp_path)
    (root / "tools/harness_evidence/capabilities.json").unlink()
    result = command(root, env, "capabilities", "--json")
    assert result.returncode == 2 and "capabilities" in result.stderr
    assert result.stdout == ""


def test_execution_support_is_distinct_from_synthetic_versioned_evidence():
    from harness_evidence.capabilities import build
    evidence = build(FIXTURES / "CATALOGUE.toml",
                     index_catalogue=TOOLS / "fixtures/harness-evidence/CATALOGUE.toml")
    for version in evidence["harnesses"]["claude-code"]["versions"].values():
        assert "execution" not in version["fields_seen"]["synthetic"]
    codex = evidence["harnesses"]["codex"]
    assert codex["index"]["features"]["stateful_execution"] is True
    assert "execution.runs" in codex["versions"]["unknown"]["fields_seen"]["synthetic"]
    assert all(not v["fields_seen"]["observed"] for v in codex["versions"].values())


def test_codex_question_and_execution_poll_kind_declarations():
    kinds = json.loads(ARTIFACT.read_text())['harnesses']['codex']['index']['tool_kinds']
    assert {name:kinds.get(name) for name in ('request_user_input','exec','wait','write_stdin','wait_agent')} == {
        'request_user_input':'question','exec':'script','wait':'poll','write_stdin':'poll','wait_agent':'other'}


def test_codex_selection_and_metric_dependencies_are_declared():
    view = json.loads(ARTIFACT.read_text())['harnesses']
    assert view['codex']['header'] == {'implemented':True, 'line_limit':50}
    assert view['codex']['discovery']['default_roots'] == [
        '.codex/sessions', '.codex/archived_sessions', '.codex-work/sessions', '.codex-work/archived_sessions']
    assert view['agy']['discovery']['default_roots'] == ['.gemini/antigravity-cli/brain']
    fields = view['codex']['fields']
    expected = {'results[].bytes':['applied:tool_output/input:output'],
                'results[].call_id':['applied:tool_output/input:call_id'],
                'results[].error':['applied:tool_output/input:output'],
                'execution.call_updates[].error':['applied:command_item/input:exit_code'],
                'calls[].skills':['applied:tool_call/input:value']}
    for field, keys in expected.items():
        assert fields[field]['coverage_keys'] == keys
    assert fields['filename_identity.index_thread']['provenance'] == []


def test_execution_origins_follow_native_envelope_grammar():
    from harness_evidence import index_codex_runs
    declared = json.loads(ARTIFACT.read_text())['harnesses']['codex']['index']
    assert declared['execution_origin_tools'] == ['exec', 'exec_command', 'shell_command']
    assert declared['tool_kinds']['exec'] == 'script'
    assert declared['tool_kinds']['shell'] == 'shell'
    # This declaration describes origins, not polling/resumption or every shell tool.
    for name in ('exec', 'exec_command', 'shell_command', 'shell', 'wait', 'write_stdin'):
        state = {}
        value = 'tools.exec_command({"cmd":"true"})' if name == 'exec' else '{}'
        index_codex_runs.on_call(state, 's', 'call', name, value, 1)
        origin = state['run_calls'].get('call', {}).get('kind') in ('exec', 'command')
        assert origin == (name in declared['execution_origin_tools'])
