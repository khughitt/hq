"""Which root a session's hook events belong to: its own, or the root of the session
whose shell tool launched it (docs/turn-pause.md, "Shell-launched sessions").

Both harnesses export their session id to the commands their shell tools run, so a
session launched there (`claude -p`, `codex exec`) starts with its launcher's id in its
harness process's environment. The decision is made once for a session and the harness
process it runs under, and kept as a link file beside the root records; a session that
another process resumes is decided again. A session links only to a root that has
active state at that moment; otherwise it is its own root.

The hook imports this module on every call: os and the sibling modules only.
"""
from __future__ import annotations

import os
import stat

from .record import Frozen, jencode_compact, jloads_strict
from .state import ENDED_SECONDS, MAX_MAINTENANCE, StateError, write_atomic

__all__ = (
    'TOKENS',
    'VIAS',
    'Link',
    'LinkError',
    'Links',
    'environ_tokens',
    'env_tokens',
    'evaluate',
)

# The variable each harness's shell tool exports with its session id, and that harness.
TOKENS = (('CLAUDE_CODE_SESSION_ID', 'claude-code'), ('CODEX_THREAD_ID', 'codex'))
# How a link was found: in the harness process's initial environment, in the hook's own
# environment (when the former cannot be read), or through the harness process above.
VIAS = ('environ', 'hook-env', 'ancestry')
_FIELDS = frozenset({'version', 'harness', 'session', 'pid', 'root', 'via'})
_MAX_ID = 128


class LinkError(StateError):
    """A link file is unreadable, unparsable or unwritable; the hook refuses the call."""


class Link(Frozen):
    """pid: the harness process the decision was made for (None when it could not be
    found); root: the (harness, session) of the root this session's events belong to,
    or None for a session that is its own root; via: one of VIAS, None without a root."""
    __slots__ = _fields = ('pid', 'root', 'via')


def _plausible(value: str) -> bool:
    """Whether value can name a session: a state file name is built from it."""
    return 0 < len(value) <= _MAX_ID and '/' not in value and '\0' not in value and value not in ('.', '..')


def env_tokens(env: Mapping[str, str]) -> list[tuple[str, str]]:
    """The (harness, session) pairs the session variables in env name, in TOKENS order."""
    found = []
    for name, harness in TOKENS:
        value = env.get(name)
        if isinstance(value, str) and _plausible(value):
            found.append((harness, value))
    return found


def environ_tokens(pid: int, proc='/proc') -> list[tuple[str, str]] | None:
    """env_tokens of the environment process pid started with; None when it cannot be read."""
    try:
        fd = os.open(os.path.join(os.fspath(proc), str(pid), 'environ'), os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    env = {}
    for entry in b''.join(chunks).split(b'\0'):
        name, sep, value = entry.partition(b'=')
        if sep:
            env[name.decode(errors='replace')] = value.decode(errors='replace')
    return env_tokens(env)


class Links:
    """The link files of one state directory: links/<harness>-<session>.json."""

    def __init__(self, state_dir):
        self.state_dir = os.fspath(state_dir)
        self.dir = os.path.join(self.state_dir, 'links')

    def _path(self, harness: str, session: str) -> str:
        for part in (harness, session):
            if not isinstance(part, str) or not _plausible(part):
                raise LinkError(f'{self.dir}: invalid link name {harness!r}/{session!r}')
        return os.path.join(self.dir, f'{harness}-{session}.json')

    @staticmethod
    def _text(path: str) -> str | None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise LinkError(f'cannot read {path}: {e}') from e
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise LinkError(f'cannot read {path}: not a regular file')
            return os.read(fd, 65536).decode()
        except (OSError, UnicodeDecodeError) as e:
            raise LinkError(f'cannot read {path}: {e}') from e
        finally:
            os.close(fd)

    @staticmethod
    def _parse(text: str, path: str) -> tuple[str, str, Link]:
        try:
            data = jloads_strict(text)
            if not isinstance(data, dict) or set(data) != _FIELDS:
                raise ValueError('link fields differ')
            if type(data['version']) is not int or data['version'] != 1:
                raise ValueError('unsupported link version')
            harness, session, pid, root, via = (data[k] for k in ('harness', 'session', 'pid', 'root', 'via'))
            for value in (harness, session):
                if not isinstance(value, str) or not _plausible(value):
                    raise ValueError('invalid link identity')
            if os.path.basename(path) != f'{harness}-{session}.json':
                raise ValueError('link filename and identity differ')
            if pid is not None and (type(pid) is not int or pid <= 0):
                raise ValueError('invalid link pid')
            if root is None:
                if via is not None:
                    raise ValueError('a link without a root names no route')
            else:
                if (not isinstance(root, list) or len(root) != 2
                        or not all(isinstance(v, str) and _plausible(v) for v in root)):
                    raise ValueError('invalid link root')
                if via not in VIAS:
                    raise ValueError('invalid link route')
                root = (root[0], root[1])
            return harness, session, Link(pid, root, via)
        except Exception as e:  # any malformed content must refuse, never read as no link
            raise LinkError(f'cannot parse {path}: {type(e).__name__}: {e}') from e

    def read(self, harness: str, session: str) -> Link | None:
        path = self._path(harness, session)
        text = self._text(path)
        return None if text is None else self._parse(text, path)[2]

    def write(self, harness: str, session: str, found: Link) -> None:
        path = self._path(harness, session)
        if not os.path.isdir(self.dir):
            try:
                os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
                os.makedirs(self.dir, mode=0o700, exist_ok=True)
            except OSError as e:
                raise LinkError(f'cannot create link directory {self.dir}: {e}') from e
        data = {'version': 1, 'harness': harness, 'session': session, 'pid': found.pid,
                'root': None if found.root is None else list(found.root), 'via': found.via}
        write_atomic(path, jencode_compact(data).encode(), sync_dir=False)

    def _names(self) -> list[str]:
        try:
            names = os.listdir(self.dir)
        except FileNotFoundError:
            return []
        except OSError as e:
            raise LinkError(f'cannot list {self.dir}: {e}') from e
        return sorted(n for n in names if n.endswith('.json') and not n.startswith('.'))

    def session_for_pid(self, pid: int) -> tuple[str, str] | None:
        """The (harness, session) whose link was decided for harness process pid; the
        most recently written when a reused pid left more than one."""
        best = None
        for name in self._names():
            path = os.path.join(self.dir, name)
            text = self._text(path)
            if text is None:
                continue
            harness, session, found = self._parse(text, path)
            if found.pid != pid:
                continue
            try:
                mtime = os.stat(path).st_mtime
            except FileNotFoundError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, harness, session)
        return None if best is None else (best[1], best[2])

    def prune(self, now: float) -> int:
        """Remove links not rewritten for as long as an ended root is kept, a bounded
        number per pass. A session still running is decided again on its next call."""
        removed = 0
        for name in self._names():
            if removed >= MAX_MAINTENANCE:
                break
            path = os.path.join(self.dir, name)
            try:
                if now - os.stat(path).st_mtime <= ENDED_SECONDS:
                    continue
                os.unlink(path)
            except FileNotFoundError:
                continue
            except OSError as e:
                raise LinkError(f'cannot remove {path}: {e}') from e
            removed += 1
        return removed


def _live_root(store, links: Links, candidate: tuple[str, str]) -> tuple[float, tuple[str, str]] | None:
    """(created_at, root) of the root with active state that candidate belongs to: the
    root its own link names, itself, or the root that lists it as a native worker."""
    found = links.read(*candidate)
    root = candidate if found is None or found.root is None else found.root
    record = store.read_record(*root)
    if record is None and root == candidate:
        owner = store.root_for_agent(*candidate)
        if owner is None:
            return None
        root = (candidate[0], owner)
        record = store.read_record(*root)
    if record is None or record.state is None:
        return None
    return record.created_at, root


def _nearest(store, links: Links, candidates: list[tuple[str, str]]) -> tuple[str, str] | None:
    """The live root the candidates belong to. Tokens of both families can sit in one
    environment; when they resolve to different live roots, the most recently created
    is taken as the nearer (a launcher starts before what it launches)."""
    best = None
    for candidate in candidates:
        found = _live_root(store, links, candidate)
        if found is not None and (best is None or found[0] > best[0]):
            best = found
    return None if best is None else best[1]


def evaluate(store, links: Links, harness: str, session: str, pid: int | None, env: Mapping[str, str], *,
             above: Callable[[], int | None], proc='/proc') -> Link:
    """The link of `session`, running under harness process `pid`. Candidates are the
    session tokens in that process's initial environment, or in the hook's own
    environment `env` when the former cannot be read; a token naming the session itself
    is no parent, and neither is a candidate that leads back to the session's own root
    (one of its own children). When no token leads to a live root, the session whose
    link was decided for the harness process above (`above()`) is the candidate: a
    launch with a stripped environment keeps its place in the process tree."""
    own = (harness, session)
    found = None if pid is None else environ_tokens(pid, proc)
    via = 'environ'
    if found is None:
        found, via = env_tokens(env), 'hook-env'
    root = _nearest(store, links, [c for c in found if c != own])
    if root in (None, own) and pid is not None:
        up = above()
        launcher = None if up is None else links.session_for_pid(up)
        root, via = (None if launcher in (None, own) else _nearest(store, links, [launcher])), 'ancestry'
    if root == own:
        root = None
    return Link(pid, root, via if root is not None else None)
