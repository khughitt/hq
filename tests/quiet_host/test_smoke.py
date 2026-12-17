"""Unit and regression tests for tools/quiet_host/_smoke.py and the relay-smoke scripts."""
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from quiet_host import fence, process, store
from quiet_host._smoke import SmokeHarness, handle_of
from quiet_host.testing import HANDLE, FakeProc, U

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / 'tools'
EXCHANGE = TOOLS_DIR / 'fixtures' / 'writer-hold' / 'exchange.json'


def _clean_env(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    return {'PATH': os.defpath, 'HOME': str(home)}


def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding='utf-8').strip()
            if text:
                return text
        time.sleep(0.02)
    raise AssertionError(f'timed out waiting for {path}')


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat_path = Path(f'/proc/{pid}/stat')
    if stat_path.exists():
        text = stat_path.read_text(encoding='utf-8')
        state = text[text.rfind(')') + 2:].split()[0]
        if state in ('Z', 'X', 'x'):
            return False
    return True


def _assert_reaped(pid: int) -> None:
    alive = _pid_alive(pid)
    if alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    assert not alive, f'process {pid} survived cleanup()'


def test_cleanup_reaps_orphan_descendant_after_leader_exits(tmp_path):
    """If a session leader spawns a child and exits first, cleanup() must still signal the
    process group so the surviving descendant is reaped instead of leaked."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    smoke = SmokeHarness(str(tree), prefix='qhs-test-', pass_label='PASS', base_path=os.defpath)
    descendant_pid_file = Path(smoke.path('descendant.pid'))
    leader_code = (
        'import pathlib, subprocess, sys\n'
        f'child = subprocess.Popen([{sys.executable!r}, "-c", "import time; time.sleep(10)"])\n'
        f'tmp = pathlib.Path({str(descendant_pid_file) + ".tmp"!r})\n'
        'tmp.write_text(str(child.pid), encoding="utf-8")\n'
        f'tmp.replace({str(descendant_pid_file)!r})\n'
        'sys.exit(0)\n'
    )
    descendant_pid = None
    try:
        leader = smoke.start([sys.executable, '-c', leader_code], smoke.env, smoke.path('leader.log'))
        assert leader.wait(5) == 0
        assert leader.poll() == 0
        descendant_pid = int(_wait_for_file(descendant_pid_file))
        assert _pid_alive(descendant_pid)
    finally:
        root = smoke.root
        smoke.cleanup()

    assert descendant_pid is not None
    _assert_reaped(descendant_pid)
    assert not os.path.exists(root)


def test_cleanup_escalates_to_sigkill_for_sigterm_ignoring_orphan(tmp_path):
    """When an orphan descendant ignores SIGTERM, cleanup() polls the group and escalates to SIGKILL."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    smoke = SmokeHarness(str(tree), prefix='shs-test-', pass_label='ok', base_path=os.defpath, group_grace_s=0.1)
    ready_file = Path(smoke.path('stubborn.pid'))
    stubborn_child = (
        'import os, pathlib, signal, time\n'
        'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        f'tmp = pathlib.Path({str(ready_file) + ".tmp"!r})\n'
        'tmp.write_text(str(os.getpid()), encoding="utf-8")\n'
        f'tmp.replace({str(ready_file)!r})\n'
        'time.sleep(10)\n'
    )
    leader_code = (
        'import subprocess, sys\n'
        f'subprocess.Popen([{sys.executable!r}, "-c", {stubborn_child!r}])\n'
        'sys.exit(0)\n'
    )
    descendant_pid = None
    try:
        leader = smoke.start([sys.executable, '-c', leader_code], smoke.env, smoke.path('leader.log'))
        assert leader.wait(5) == 0
        descendant_pid = int(_wait_for_file(ready_file))
        assert _pid_alive(descendant_pid)
    finally:
        smoke.cleanup()

    assert descendant_pid is not None
    _assert_reaped(descendant_pid)


def test_cleanup_waits_for_graceful_leader_before_sigkill_and_kills_stubborn_leader(tmp_path):
    """cleanup() lets a live leader handle SIGTERM within leader_grace_s without premature SIGKILL,
    and escalates to SIGKILL when a leader ignores SIGTERM past leader_grace_s."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    graceful_smoke = SmokeHarness(
        str(tree),
        prefix='qhs-test-',
        pass_label='PASS',
        base_path=os.defpath,
        leader_grace_s=2.0,
        group_grace_s=0.02,
    )
    graceful_ready = Path(graceful_smoke.path('graceful.ready'))
    graceful_code = (
        'import os, pathlib, signal, sys, time\n'
        'signal.signal(signal.SIGTERM, lambda *_: (time.sleep(0.08), sys.exit(0)))\n'
        f'pathlib.Path({str(graceful_ready)!r}).write_text(str(os.getpid()), encoding="utf-8")\n'
        'time.sleep(10)\n'
    )
    try:
        graceful_leader = graceful_smoke.start(
            [sys.executable, '-c', graceful_code], graceful_smoke.env, graceful_smoke.path('graceful.log')
        )
        assert int(_wait_for_file(graceful_ready)) == graceful_leader.pid
    finally:
        graceful_smoke.cleanup()
    assert graceful_leader.returncode == 0

    stubborn_smoke = SmokeHarness(
        str(tree),
        prefix='qhs-test-',
        pass_label='PASS',
        base_path=os.defpath,
        leader_grace_s=0.1,
        group_grace_s=0.05,
    )
    stubborn_ready = Path(stubborn_smoke.path('leader.ready'))
    stubborn_code = (
        'import os, pathlib, signal, time\n'
        'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        f'pathlib.Path({str(stubborn_ready)!r}).write_text(str(os.getpid()), encoding="utf-8")\n'
        'time.sleep(10)\n'
    )
    leader_pid = None
    try:
        stubborn_leader = stubborn_smoke.start(
            [sys.executable, '-c', stubborn_code], stubborn_smoke.env, stubborn_smoke.path('leader.log')
        )
        leader_pid = int(_wait_for_file(stubborn_ready))
        assert leader_pid == stubborn_leader.pid
        stubborn_smoke.stop(stubborn_leader, leader_timeout=0.05)
        assert not _pid_alive(leader_pid)
    finally:
        stubborn_smoke.cleanup()

    assert leader_pid is not None
    _assert_reaped(leader_pid)


def test_outside_runs_in_detached_group_and_reaps_timed_out_group(tmp_path):
    """outside() detaches into a new process group, preserves default timeout configuration,
    and records timed-out detached process groups for cleanup()."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    smoke = SmokeHarness(
        str(tree),
        prefix='shs-test-',
        pass_label='ok',
        outside_timeout=1.5,
        base_path=os.defpath,
    )
    detached_pgid = None
    sleeper_pid = None
    try:
        assert smoke.outside_timeout == 1.5
        rc, out, err = smoke.outside([
            sys.executable,
            '-c',
            'import os, sys; print(os.getpgid(0)); sys.stderr.write("err-msg"); sys.exit(7)',
        ])
        assert rc == 7
        assert int(out.strip()) != os.getpgid(0)
        assert err == 'err-msg'

        sleeper_pid_file = Path(smoke.path('home', 'detached.pid'))
        rc_timeout, out_timeout, err_timeout = smoke.outside(
            [
                sys.executable,
                '-c',
                'import os, pathlib, time\n'
                f'tmp = pathlib.Path({str(sleeper_pid_file) + ".tmp"!r})\n'
                'tmp.write_text(str(os.getpid()), encoding="utf-8")\n'
                f'tmp.replace({str(sleeper_pid_file)!r})\n'
                'time.sleep(5)\n',
            ],
            timeout=0.1,
        )
        assert (rc_timeout, out_timeout, err_timeout) == (124, '', 'timed out')
        assert len(smoke.detached) == 1
        detached_pgid = smoke.detached[0]
        sleeper_pid = int(_wait_for_file(sleeper_pid_file))
        os.killpg(detached_pgid, 0)
        assert _pid_alive(sleeper_pid)
    finally:
        smoke.cleanup()

    assert detached_pgid is not None and sleeper_pid is not None
    with pytest.raises(ProcessLookupError):
        os.killpg(detached_pgid, 0)
    _assert_reaped(sleeper_pid)


def test_check_labels_failure_details_log_modes_and_dump_logs(tmp_path, capsys):
    """check() uses the configured pass label ('PASS' vs 'ok'), prints details only on failures,
    start() honors configured log open mode ('w' vs 'a'), and dump_logs() prints existing log tails."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    quiet = SmokeHarness(str(tree), prefix='qhs-test-', pass_label='PASS', log_mode='w', base_path=os.defpath)
    strong = SmokeHarness(
        str(tree),
        prefix='shs-test-',
        pass_label='ok',
        log_mode='a',
        extra_dirs=('cgroup', 'repo'),
        extra_env={'HQ_TASKS': '/bin/true'},
        base_path=os.defpath,
    )
    try:
        assert os.path.isdir(strong.path('cgroup'))
        assert os.path.isdir(strong.path('repo'))
        assert strong.env['HQ_TASKS'] == '/bin/true'
        assert set(quiet.env) == {
            'PATH', 'LANG', 'HOME', 'XDG_STATE_HOME', 'XDG_CONFIG_HOME', 'RELAY_STATE_DIR', 'HQ_RELAY',
        }

        assert quiet.check('step one', True, 'ignored on pass') is True
        assert quiet.check('step two', False, 'boom') is False
        assert quiet.check('step three', False) is False
        assert quiet.failures == 2

        assert strong.check('step a', True) is True
        assert strong.check('step b', False, 'bad') is False
        assert strong.failures == 1

        lines = capsys.readouterr().out.splitlines()
        assert lines == [
            'PASS step one',
            'FAIL step two: boom',
            'FAIL step three',
            'ok step a',
            'FAIL step b: bad',
        ]

        qlog = quiet.path('run.log')
        quiet.start([sys.executable, '-c', 'print("first")'], quiet.env, qlog).wait(5)
        quiet.start([sys.executable, '-c', 'print("second")'], quiet.env, qlog).wait(5)
        assert Path(qlog).read_text(encoding='utf-8').splitlines() == ['second']

        slog = strong.path('run.log')
        strong.start([sys.executable, '-c', 'print("first")'], strong.env, slog).wait(5)
        strong.start([sys.executable, '-c', 'print("second")'], strong.env, slog).wait(5)
        assert Path(slog).read_text(encoding='utf-8').splitlines() == ['first', 'second']

        err_buf = io.StringIO()
        strong.dump_logs(('run.log', 'missing.log'), stream=err_buf)
        assert err_buf.getvalue() == '--- run.log (tail)\nfirst\nsecond\n\n'
    finally:
        quiet.cleanup()
        strong.cleanup()


def test_guard_runs_quiet_host_guard_for_named_session(tmp_path):
    """guard() passes session_id and hook_event_name to tools/quiet-host-guard under smoke.env."""
    tree = tmp_path / 'relay-tree'
    tree.mkdir()
    smoke = SmokeHarness(str(tree), prefix='qhs-test-', pass_label='PASS', base_path=os.defpath)
    try:
        registry = {
            'schema': 2,
            'generation': U,
            'revision': 1,
            'agents': {
                'claude-code:exempt-session': {'id': 'claude-code:exempt-session', 'process': dict(HANDLE)},
                'claude-code:session-a': {'id': 'claude-code:session-a', 'process': dict(HANDLE, pid=4243)},
            },
        }
        Path(smoke.path('relay', 'agents.json')).write_text(json.dumps(registry), encoding='utf-8')
        proposal = {
            'purpose': 'shared-subsystem',
            'deadline': 4_000_000_000_000,
            'scope': 'records',
            'exemption': {
                'member': {'agentId': 'claude-code:exempt-session', 'process': dict(HANDLE)},
                'reason': 'exempt',
            },
            'externalGaps': [],
        }
        fence.install(smoke.env, U, proposal, 'strong:test', 1_800_000_000_000)
        fence.activate(smoke.env, U, 1)

        exempt_out = smoke.guard(
            'exempt-session',
            'PreToolUse',
            tool_name='Bash',
            tool_input={'command': 'pytest -q'},
            tool_use_id='call-1',
        )
        assert exempt_out is None

        denied = smoke.guard(
            'session-a',
            'PreToolUse',
            tool_name='Bash',
            tool_input={'command': 'pytest -q'},
            tool_use_id='call-2',
        )
        assert denied is not None
        assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
        assert store.read_binding(smoke.env, 'claude-code:session-a') is not None
    finally:
        smoke.cleanup()


def test_handle_of_parses_parenthesized_comm_and_matches_live_process(tmp_path):
    """handle_of() parses starttime past comm names containing ')' and spaces, rejects malformed
    stat contents explicitly, and produces handles accepted by quiet_host.process.alive()."""
    fake_root = tmp_path / 'proc'
    proc = FakeProc(str(fake_root), host='box-1', boot='boot-xyz')
    proc.add(4242, 1, ['weird'], start='987654')
    stat_file = fake_root / '4242' / 'stat'
    fields = ['S', '1'] + ['0'] * 17 + ['987654'] + ['0'] * 30
    stat_file.write_text(f'4242 (my (weird) proc) {" ".join(fields)}\n', encoding='utf-8')

    handle = handle_of(4242, proc=str(fake_root))
    assert handle == {
        'platform': 'linux',
        'host': 'box-1',
        'bootId': 'boot-xyz',
        'pid': 4242,
        'start': '987654',
    }
    assert process.alive(handle, proc=str(fake_root)) is True

    bad_dir = fake_root / '9999'
    bad_dir.mkdir()
    (bad_dir / 'stat').write_text('9999 broken_without_parens\n', encoding='utf-8')
    with pytest.raises(ValueError, match='malformed'):
        handle_of(9999, proc=str(fake_root))

    (bad_dir / 'stat').write_text('9999 (short) S 1 0\n', encoding='utf-8')
    with pytest.raises(ValueError, match='truncated'):
        handle_of(9999, proc=str(fake_root))

    live = handle_of(os.getpid())
    assert process.alive(live) is True


def test_strong_hold_emit_fixture_verifier_and_production_import_boundary(tmp_path):
    """strong-hold-relay-smoke --emit-fixture-verifier preserves Relay's external CLI contract,
    refuses non-empty output directories with exit 2, and production guard/verifier modules
    never import quiet_host._smoke."""
    env = _clean_env(tmp_path / 'home')
    script = str(TOOLS_DIR / 'strong-hold-relay-smoke')
    cases = {c['case']: c for c in json.loads(EXCHANGE.read_text(encoding='utf-8'))['cases']}

    for case_name, expected_fence in (('quiescent', 'sustained'), ('invalidated', 'lost')):
        out_dir = tmp_path / 'emitted' / case_name
        emitted = subprocess.run(
            [sys.executable, script, '--emit-fixture-verifier', str(out_dir), '--case', case_name],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert emitted.returncode == 0, emitted.stderr
        verifier_bin = Path(emitted.stdout.strip())
        assert verifier_bin == (out_dir / 'verifier').resolve()
        assert (out_dir / 'FIXTURE-ONLY').is_file()

        request = cases[case_name]['reply']['request']
        answered = subprocess.run(
            [str(verifier_bin)],
            input=json.dumps(request) + '\n',
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert answered.returncode == 0, answered.stderr
        reply = json.loads(answered.stdout)
        assert reply['request'] == request
        assert reply['observation']['fence'] == expected_fence

    refused = subprocess.run(
        [sys.executable, script, '--emit-fixture-verifier', str(tmp_path / 'emitted' / 'quiescent'), '--case', 'partial'],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert refused.returncode == 2
    assert 'not empty' in refused.stderr

    missing_case = subprocess.run(
        [sys.executable, script, '--emit-fixture-verifier', str(tmp_path / 'emitted' / 'nocase')],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert missing_case.returncode == 2
    assert '--emit-fixture-verifier needs --case' in missing_case.stderr

    quiet_bad_tree = subprocess.run(
        [sys.executable, str(TOOLS_DIR / 'quiet-host-relay-smoke'), '--relay-tree', str(tmp_path / 'no-relay')],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert quiet_bad_tree.returncode == 2
    assert 'holds no bin/relay.js' in quiet_bad_tree.stderr

    boundary = subprocess.run(
        [
            sys.executable,
            '-c',
            f'import sys; sys.path.insert(0, {str(TOOLS_DIR)!r}); '
            'import quiet_host, quiet_host.guard, quiet_host.verifier, '
            'quiet_host.strong.guard, quiet_host.strong.verifier; '
            'assert "quiet_host._smoke" not in sys.modules, list(sys.modules)',
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert boundary.returncode == 0, boundary.stderr
