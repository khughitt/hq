"""Test doubles for the quiet-host tests: a fake Relay socket that speaks the documented
`quiet-host.lookup` frame, a fake registry, and hook-call helpers. Never imported by the
guard or the verifier."""
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import time

U = '73fc91e0-2c05-45a5-a048-1768fb18099b'
V = '11111111-2222-4333-8444-555555555555'
HANDLE = {'platform': 'linux', 'host': 'test-host', 'bootId': 'boot-1', 'pid': 4242, 'start': '123456'}


BASH_RESPONSE = {'stdout': '', 'stderr': '', 'interrupted': False, 'isImage': False, 'noOutputExpected': False}


class FakeRelay:
    """A Unix-socket server answering `quiet-host.lookup` per `mode`.

    modes: 'answer' (obligations), 'unknown-op', 'silent', 'mismatch', 'oversize', 'push-first'.
    `obligations` is a list of (id, expiresAt). `on_answer(request)` runs before each reply.
    `broadcast.enter` is answered per `enter_mode`: 'ok' (registered), 'refuse' or 'silent'."""

    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, 'serve.sock')
        self.mode = 'answer'
        self.obligations: list[tuple[str, int]] = []
        self.observations = {}
        self.status_mode = self.check_mode = 'ok'
        self.continued = None
        self.withheld = None
        self.ended = False
        self.enter_mode = 'ok'
        self.requests: list[dict] = []
        self.on_answer = None
        self._server: socket.socket | None = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()

    def start(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.path)
        server.listen(16)
        server.settimeout(0.05)
        self._server = server
        thread = threading.Thread(target=self._serve, daemon=True)
        thread.start()
        self._threads.append(thread)
        return self

    def stop(self):
        self._stop.set()
        for thread in self._threads:
            thread.join(2)
        if self._server is not None:
            self._server.close()
            self._server = None
        if os.path.exists(self.path):
            os.unlink(self.path)
        self._stop.clear()
        self._threads = []

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except (TimeoutError, OSError):
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _refresh(self, request):
        check = request['op'] == 'quiet-host.check'
        mode = self.check_mode if check else self.status_mode
        if mode in ('missing', 'pruned', 'registry'):
            message = ('no quiet-host row for this incarnation' if mode == 'missing'
                       else 'quiet-host binding cannot be confirmed')
            return {'ok': False, 'error': {'code': 'NOT_FOUND' if mode == 'pruned' else 'FORBIDDEN',
                                          'message': message}}
        uid = request['id']
        closed = uid not in dict(self.obligations)
        previous = self.observations.get(uid)
        if check and mode not in ('unavailable', 'stale'):
            self.observations[uid] = dict(revision=(previous or {}).get('revision', 0) + 1,
                                          stopped=True, ended=self.ended, discharged=closed,
                                          continued=self.continued, withheld=self.withheld, refs=['fixture'],
                                          configuration='fixture', load='busy', fenced=True, missing=None, root=None)
        row = dict(request['actor'], live='alive', unavailable=mode == 'unavailable', waited=False,
                   observation=self.observations.get(uid), waits=[])
        if mode == 'wrong':
            row['agentId'] = 'other'
        return dict(ok=True, id=uid, revision=2 if closed or mode == 'race' else 1, row=row,
                    close=dict(revision=2, at=100, reason='explicit') if closed else None)

    def _handle(self, conn):
        with conn:
            data = b''
            while b'\n' not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            request = json.loads(data.split(b'\n', 1)[0])
            self.requests.append(request)
            if self.on_answer:
                self.on_answer(request)
            rid = request.get('reqId')
            if request.get('op') in ('quiet-host.check', 'quiet-host.status'):
                reply = self._refresh(request)
                conn.sendall(json.dumps(dict(reply, reqId=rid)).encode() + b'\n')
                return
            if request.get('op') == 'broadcast.enter':
                if self.enter_mode == 'silent':
                    time.sleep(0.5)
                    return
                reply = ({'reqId': rid, 'ok': True, 'id': request.get('id'), 'registered': True,
                          'membershipRevision': 2, 'acquisitionEnded': False} if self.enter_mode == 'ok' else
                         {'reqId': rid, 'ok': False, 'error': {'code': 'STALE_HOLD', 'message': 'stale'}})
                conn.sendall(json.dumps(reply).encode() + b'\n')
                return
            if self.mode == 'silent':
                time.sleep(0.5)
                return
            if self.mode == 'oversize':
                conn.sendall(b'{"pad":"' + b'x' * (65 * 1024) + b'"}\n')
                return
            if self.mode == 'unknown-op':
                reply = {'reqId': rid, 'ok': False, 'error': {'code': 'UNKNOWN_OP', 'message': 'unknown op'}}
            else:
                reply = {'reqId': rid + 1 if self.mode == 'mismatch' else rid, 'ok': True,
                         'obligations': [{'id': i, 'expiresAt': e} for i, e in self.obligations]}
            if self.mode == 'push-first':
                conn.sendall(b'{"type":"quiet-host.status","status":{}}\n')
            conn.sendall(json.dumps(reply).encode() + b'\n')


class World:
    """A short temporary root (Unix socket paths are limited to 108 bytes) with HOME,
    XDG_STATE_HOME and RELAY_STATE_DIR, a fake registry and a fake Relay."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix='qh-', dir='/tmp')
        for name in ('home', 'state', 'relay'):
            os.makedirs(os.path.join(self.root, name))
        self.env = {'PATH': os.defpath, 'HOME': os.path.join(self.root, 'home'),
                    'XDG_STATE_HOME': os.path.join(self.root, 'state'),
                    'RELAY_STATE_DIR': os.path.join(self.root, 'relay')}
        self.relay = FakeRelay(self.env['RELAY_STATE_DIR'])
        self.agents: dict[str, dict] = {}

    def register(self, agent_id: str, handle: dict | None = None):
        self.agents[agent_id] = {'id': agent_id, 'process': dict(handle or HANDLE)}
        with open(os.path.join(self.env['RELAY_STATE_DIR'], 'agents.json'), 'w') as f:
            json.dump({'schema': 2, 'generation': U, 'revision': len(self.agents), 'agents': self.agents}, f)

    def install_fence(self, request_id: str = U, state: str = 'active', exemption=None,
                      purpose: str = 'shared-subsystem', scope: str = 'records', configuration: str = 'strong:test'):
        """A strong-hold fence as `hq quiesce request` leaves it."""
        from . import fence
        proposal = {'purpose': purpose, 'deadline': 4_000_000_000_000, 'scope': scope, 'exemption': exemption,
                    'externalGaps': []}
        installed = fence.install(self.env, request_id, proposal, configuration, 1_800_000_000_000)
        return fence.activate(self.env, request_id, 1) if state == 'active' else installed

    def close(self):
        self.relay.stop()
        shutil.rmtree(self.root, ignore_errors=True)


def fire(guard_main, env, harness: str, event: str, payload: dict):
    """Run one hook call through `guard_main`; the parsed output or None, and stderr."""
    out, err = io.StringIO(), io.StringIO()
    code = guard_main(['--harness', harness, event], io.BytesIO(json.dumps(payload).encode()), out, err, env)
    assert code == 0
    text = out.getvalue().strip()
    return (json.loads(text) if text else None), err.getvalue()


def denied(output) -> bool:
    return bool(output) and output.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


class FakeProc:
    """A /proc tree: hostname, boot id, and per-pid stat and cmdline files."""

    def __init__(self, root: str, host: str = 'test-host', boot: str = 'boot-1'):
        self.root = root
        os.makedirs(os.path.join(root, 'sys', 'kernel', 'random'), exist_ok=True)
        with open(os.path.join(root, 'sys', 'kernel', 'hostname'), 'w') as f:
            f.write(host + '\n')
        with open(os.path.join(root, 'sys', 'kernel', 'random', 'boot_id'), 'w') as f:
            f.write(boot + '\n')

    def add(self, pid: int, ppid: int, argv: list[str], start: str = '1000', state: str = 'S',
            cgroup: str | None = None) -> dict:
        directory = os.path.join(self.root, str(pid))
        os.makedirs(directory, exist_ok=True)
        if cgroup is not None:
            with open(os.path.join(directory, 'cgroup'), 'w') as f:
                f.write(f'0::{cgroup}\n')
        comm = os.path.basename(argv[0])[:15] if argv else 'x'
        fields = [state, str(ppid)] + ['0'] * 17 + [start] + ['0'] * 30
        with open(os.path.join(directory, 'stat'), 'w') as f:
            f.write(f'{pid} ({comm}) ' + ' '.join(fields) + '\n')
        with open(os.path.join(directory, 'cmdline'), 'wb') as f:
            f.write(b''.join(a.encode() + b'\0' for a in argv))
        return {'platform': 'linux', 'host': 'test-host', 'bootId': 'boot-1', 'pid': pid, 'start': start}

    def remove(self, pid: int) -> None:
        shutil.rmtree(os.path.join(self.root, str(pid)))


QUIET_COVERAGE = '''
[claude-code]
version = "2.1.0"
mode = "interactive"
configuration = "hq-route-1"
covered = true
gaps = []
stop_backstop = false
resident = ["mcp-server"]

[codex]
version = "0.166.0"
mode = "interactive"
configuration = "hq-route-1"
covered = true
gaps = []
stop_backstop = false
resident = []
'''


def strong_text(harnesses=('claude-code', 'codex'), sustained=False, shutdown=False, gaps=None) -> str:
    """A strong qualification file: every named harness with the same flags."""
    if gaps is None:
        gaps = [] if sustained else ['no qualified strong-hold route']
    listed = ', '.join(json.dumps(g) for g in gaps)
    return ''.join(f'[{h}]\nversion = "1"\nmode = "interactive"\nconfiguration = "strong-route-1"\n'
                   f'sustained = {str(sustained).lower()}\nshutdown = {str(shutdown).lower()}\ngaps = [{listed}]\n\n'
                   for h in harnesses)


def strong_paths(directory: str, harnesses=('claude-code', 'codex'), quiet: str = QUIET_COVERAGE, **strong):
    """Qualification files and a harnesses.toml under `directory`; the strong file from strong_text."""
    from .strong.coverage import Paths
    os.makedirs(directory, exist_ok=True)
    paths = Paths(quiet=os.path.join(directory, 'quiet-host-coverage.toml'),
                  strong=os.path.join(directory, 'strong-hold-coverage.toml'),
                  harnesses=os.path.join(directory, 'harnesses.toml'))
    with open(paths.quiet, 'w') as f:
        f.write(quiet)
    with open(paths.strong, 'w') as f:
        f.write(strong_text(harnesses, **strong))
    with open(paths.harnesses, 'w') as f:
        f.write(''.join(f'[harnesses.{h}]\ncommand = "{h}"\n\n' for h in harnesses))
    return paths


def with_boot(request: dict, boot_id: str) -> dict:
    """A copy of a verifier request with `recipient.process.bootId` replaced: Relay's fixture
    handles carry no boot identity, which this host's /proc evidence needs."""
    copy = json.loads(json.dumps(request))
    copy['recipient']['process']['bootId'] = boot_id
    return copy


class FakeCgroup:
    """A cgroup v2 tree: `cgroup.procs` per cgroup path."""

    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def set(self, path: str, pids) -> None:
        directory = os.path.join(self.root, path.lstrip('/'))
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, 'cgroup.procs'), 'w') as f:
            f.write(''.join(f'{pid}\n' for pid in pids))
