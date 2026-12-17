"""Internal sandbox and process-group harness shared by HQ's Relay smoke drivers.

Never imported by production `guard` or `verifier` modules. Every process started via
`start()` runs in its own session (`start_new_session=True`), and `outside()` runs a
command double-forked out of the caller's process tree so Relay resolves it as the local
user while tracking timed-out process groups for teardown.
"""
from collections.abc import Mapping, Sequence
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

__all__ = ['SmokeHarness', 'handle_of', 'write_file']

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def write_file(path: str, text: str, mode: int = 0o644) -> str:
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    os.chmod(path, mode)
    return path


def handle_of(pid: int, proc: str = '/proc') -> dict:
    with open(os.path.join(proc, str(pid), 'stat'), encoding='utf-8') as f:
        stat = f.read()
    close = stat.rfind(')')
    if close < 0:
        raise ValueError(f'malformed stat for pid {pid}')
    fields = stat[close + 2:].split()
    if len(fields) < 20:
        raise ValueError(f'truncated stat for pid {pid}')
    with (
        open(os.path.join(proc, 'sys', 'kernel', 'hostname'), encoding='utf-8') as f_host,
        open(os.path.join(proc, 'sys', 'kernel', 'random', 'boot_id'), encoding='utf-8') as f_boot,
    ):
        return {
            'platform': 'linux',
            'host': f_host.read().strip(),
            'bootId': f_boot.read().strip(),
            'pid': pid,
            'start': fields[19],
        }


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


def _wait_group_gone(pgid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while _group_alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not _group_alive(pgid)


def _reap_group(
    pgid: int,
    leader: subprocess.Popen | None,
    *,
    leader_timeout: float,
    group_timeout: float,
) -> None:
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    if leader is not None and leader.poll() is None:
        try:
            leader.wait(leader_timeout)
        except subprocess.TimeoutExpired:
            pass
    if not _wait_group_gone(pgid, group_timeout):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        if leader is not None:
            try:
                leader.wait(leader_timeout)
            except subprocess.TimeoutExpired:
                pass
        _wait_group_gone(pgid, group_timeout)


class SmokeHarness:
    """Isolated `/tmp` state root, process-group starter, and detached `outside()` runner."""

    def __init__(
        self,
        tree: str,
        *,
        prefix: str,
        pass_label: str,
        outside_timeout: float = 30,
        log_mode: str = 'w',
        extra_dirs: Sequence[str] = (),
        extra_env: Mapping[str, str] | None = None,
        base_path: str | None = None,
        leader_grace_s: float = 5.0,
        group_grace_s: float = 0.5,
    ):
        self.tree = os.path.realpath(tree)
        self.root = tempfile.mkdtemp(prefix=prefix, dir='/tmp')  # Unix socket paths are limited to 108 bytes
        self.pass_label = pass_label
        self.outside_timeout = outside_timeout
        self.log_mode = log_mode
        self.leader_grace_s = leader_grace_s
        self.group_grace_s = group_grace_s
        self.children: list[subprocess.Popen] = []
        self.detached: list[int] = []
        self.failures = 0
        for name in ('home', 'state', 'config', 'relay', 'run', *extra_dirs):
            os.makedirs(self.path(name), mode=0o700)
        path_value = os.environ.get('PATH', os.defpath) if base_path is None else base_path
        self.env: dict[str, str] = {
            'PATH': path_value,
            'LANG': 'C.UTF-8',
            'HOME': self.path('home'),
            'XDG_STATE_HOME': self.path('state'),
            'XDG_CONFIG_HOME': self.path('config'),
            'RELAY_STATE_DIR': self.path('relay'),
            'HQ_RELAY': self.path('relay-cli'),
        }
        if extra_env:
            self.env.update(extra_env)
        self.script('relay-cli', f'#!/bin/sh\nexec node {self.tree}/bin/relay.js "$@"\n')

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def write(self, name: str, text: str, mode: int = 0o644) -> str:
        return write_file(self.path(name), text, mode)

    def script(self, name: str, text: str) -> str:
        return self.write(name, text, 0o755)

    def check(self, label: str, ok: bool, detail: str = '') -> bool:
        suffix = f': {detail}' if detail and not ok else ''
        print(f'{self.pass_label if ok else "FAIL"} {label}{suffix}', flush=True)
        if not ok:
            self.failures += 1
        return ok

    def start(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        log: str,
        *,
        mode: str | None = None,
    ) -> subprocess.Popen:
        open_mode = self.log_mode if mode is None else mode
        with open(log, open_mode, encoding='utf-8') as out_fh:
            child = subprocess.Popen(
                argv,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.children.append(child)
        return child

    def stop(self, child: subprocess.Popen, *, leader_timeout: float | None = None) -> None:
        wait_s = self.leader_grace_s if leader_timeout is None else leader_timeout
        _reap_group(child.pid, child, leader_timeout=wait_s, group_timeout=self.group_grace_s)

    def cleanup(self) -> None:
        for group in self.detached:
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass
            _wait_group_gone(group, self.group_grace_s)
        self.detached.clear()
        for child in reversed(self.children):
            _reap_group(
                child.pid,
                child,
                leader_timeout=self.leader_grace_s,
                group_timeout=self.group_grace_s,
            )
        self.children.clear()
        shutil.rmtree(self.root, ignore_errors=True)

    def outside(self, argv: Sequence[str], timeout: float | None = None) -> tuple[int, str, str]:
        """Run argv detached from this process tree (reparented to the user's init), so
        Relay's CLI resolves the caller as the local user; (rc, stdout, stderr)."""
        tag = uuid.uuid4().hex
        out, err, rc, pidfile = (self.path('run', f'{tag}.{k}') for k in ('out', 'err', 'rc', 'pid'))
        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                pgid = os.getpgid(0)
                with open(pidfile + '.tmp', 'w', encoding='utf-8') as f:
                    f.write(str(pgid))
                os.replace(pidfile + '.tmp', pidfile)
                if os.fork():
                    os._exit(0)
                fd_in = os.open(os.devnull, os.O_RDONLY)
                fd_out = os.open(out, os.O_WRONLY | os.O_CREAT, 0o600)
                fd_err = os.open(err, os.O_WRONLY | os.O_CREAT, 0o600)
                os.dup2(fd_in, 0)
                os.dup2(fd_out, 1)
                os.dup2(fd_err, 2)
                for fd in (fd_in, fd_out, fd_err):
                    if fd > 2:
                        os.close(fd)
                code = subprocess.run(argv, env=self.env).returncode
                with open(rc + '.tmp', 'w', encoding='utf-8') as f:
                    f.write(str(code))
                os.replace(rc + '.tmp', rc)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        limit = self.outside_timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while not os.path.exists(rc) and time.monotonic() <= deadline:
            time.sleep(0.02)
        if not os.path.exists(rc):
            with open(pidfile, encoding='utf-8') as f:
                self.detached.append(int(f.read().strip()))
            return 124, '', 'timed out'
        with (
            open(rc, encoding='utf-8') as f_rc,
            open(out, encoding='utf-8') as f_out,
            open(err, encoding='utf-8') as f_err,
        ):
            return int(f_rc.read()), f_out.read(), f_err.read()

    def guard(self, session: str, event: str, **payload) -> dict | None:
        body = json.dumps({'session_id': session, 'hook_event_name': event, **payload})
        out = subprocess.run(
            [os.path.join(TOOLS_DIR, 'quiet-host-guard'), '--harness', 'claude-code', event],
            input=body,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=10,
        )
        return json.loads(out.stdout) if out.stdout.strip() else None

    def dump_logs(
        self,
        names: Sequence[str] = ('serve.log', 'member.log'),
        *,
        tail: int = 3000,
        stream=None,
    ) -> None:
        target = sys.stderr if stream is None else stream
        for log in names:
            log_path = self.path(log)
            if os.path.exists(log_path):
                with open(log_path, encoding='utf-8', errors='replace') as f:
                    print(f'--- {log} (tail)\n' + f.read()[-tail:], file=target)
