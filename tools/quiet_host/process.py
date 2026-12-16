"""Process evidence from /proc: handle liveness, a bounded scan of a member's live
descendants for competing work (ruling 2), and for strong holds the same scan over the
member's cgroup v2 as well (`accounted`) and whether a pid is the member's (`within`).
Linux only; nothing here signals a process."""
import os
import re
import time

from .control import hold_command

__all__ = ['SCAN_LIMIT', 'SCAN_TIME_S', 'accounted', 'alive', 'competing', 'has_wait', 'hold_argv', 'within']

SCAN_LIMIT = 4096
SCAN_TIME_S = 0.3
REF_LIMIT = 4
TOOLS = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOOK_LAUNCHERS = frozenset({'quiet-host-guard', 'turn-pause'})
_INTERPRETER = re.compile(r'python3?(\.[0-9]+)?|node')
# An ancestor of an excluded process is excluded only when it is a plain launcher: a shell
# or an interpreter whose only live child is that process.
_LAUNCHERS = re.compile(r'(ba|z|da)?sh|python3?(\.[0-9]+)?|node|hq|relay|env')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


class ScanBound(Exception):
    pass


def _read(path: str, binary: bool = False):
    with open(path, 'rb' if binary else 'r') as handle:
        return handle.read()


def _stat(proc: str, pid: int):
    """(ppid, starttime, state) from /proc/PID/stat, or None when it is gone or unreadable."""
    try:
        text = _read(os.path.join(proc, str(pid), 'stat'))
    except (OSError, UnicodeDecodeError):
        return None
    close = text.rfind(')')
    fields = text[close + 2:].split()
    if close < 0 or len(fields) < 20:
        return None
    return int(fields[1]), fields[19], fields[0]


def _program(argv: list[str]) -> str:
    """What a busy process runs, without its arguments (they can carry credentials, and
    Relay keeps refs): the executable's name, and for an interpreter its module or script."""
    if not argv:
        return '?'
    name = os.path.basename(argv[0])
    if not _INTERPRETER.fullmatch(name):
        return name
    rest = argv[1:]
    if '-m' in rest and rest.index('-m') + 1 < len(rest):
        return f'{name} -m {rest[rest.index("-m") + 1]}'
    script = next((arg for arg in rest if not arg.startswith('-')), None)
    return f'{name} {os.path.basename(script)}' if script else name


def _argv(proc: str, pid: int) -> list[str]:
    try:
        raw = _read(os.path.join(proc, str(pid), 'cmdline'), binary=True)
    except OSError:
        return []
    return [part.decode('utf-8', 'replace') for part in raw.split(b'\0') if part]


def alive(handle: dict, proc: str = '/proc') -> bool | None:
    """True when the handle's process runs; False when it provably does not; None when this
    host cannot tell (another host, no boot identity, unreadable /proc)."""
    try:
        if handle.get('platform') != 'linux':
            return None
        host = _read(os.path.join(proc, 'sys', 'kernel', 'hostname')).strip()
        boot = _read(os.path.join(proc, 'sys', 'kernel', 'random', 'boot_id')).strip()
    except (OSError, AttributeError):
        return None
    if handle.get('host') != host or not handle.get('bootId'):
        return None
    if handle['bootId'] != boot:
        return False
    pid = handle.get('pid')
    if not isinstance(pid, int):
        return None
    stat = _stat(proc, pid)
    if stat is None:
        return False
    return stat[2] not in ('Z', 'X', 'x') and stat[1] == handle.get('start')


def hold_argv(argv: list[str]) -> tuple[str, str] | None:
    """hold_command on a process argv: an interpreter and the launcher paths are stripped."""
    args = list(argv)
    while args and _INTERPRETER.fullmatch(os.path.basename(args[0])):
        args = args[1:]
        while args and args[0].startswith('-'):
            args = args[1:]
    if not args:
        return None
    name = os.path.basename(args[0])
    if name == 'hq':
        args[0] = 'hq'
    elif name in ('relay', 'relay.js'):
        args[0] = 'relay'
    return hold_command(args)


def _hook_launcher(argv: list[str]) -> bool:
    for arg in argv[:3]:
        if os.path.basename(arg) in HOOK_LAUNCHERS and os.path.dirname(os.path.realpath(arg)) == TOOLS:
            return True
    return False


def _table(proc: str, limit: int, deadline: float):
    try:
        names = os.listdir(proc)
    except OSError:
        raise ScanBound('cannot list /proc') from None
    pids = [int(n) for n in names if n.isdigit()]
    if len(pids) > limit:
        raise ScanBound(f'process scan over its bound ({len(pids)} > {limit} entries)')
    table = {}
    for pid in pids:
        if time.monotonic() >= deadline:
            raise ScanBound(f'process scan over its bound ({SCAN_TIME_S:.1f} s)')
        stat = _stat(proc, pid)
        if stat is not None:
            table[pid] = stat
    return table


def _descendants(table, root: int) -> dict[int, list[int]]:
    children: dict[int, list[int]] = {}
    for pid, (ppid, _, state) in table.items():
        if state not in ('Z', 'X', 'x'):
            children.setdefault(ppid, []).append(pid)
    return children


def _subtree(children, root: int) -> list[int]:
    out, stack = [], list(children.get(root, ()))
    while stack:
        pid = stack.pop()
        out.append(pid)
        stack.extend(children.get(pid, ()))
    return out


def _refs(table, children, candidates, root: int, waits: list[dict], resident: tuple[str, ...],
          proc: str, deadline: float) -> list[str] | None:
    """Up to four refs naming the competing processes among `candidates`: wait processes, hold
    commands and hook launchers exclude subtrees and launcher-only parents. A resident
    match excludes that PID alone."""
    parent = {pid: table[pid][0] for pid in candidates if pid in table}
    wait_ids = {(w['pid'], w['start']) for w in waits if isinstance(w, dict) and 'pid' in w}
    patterns = [re.compile(p) for p in resident]
    argvs = {}
    for pid in candidates:
        if time.monotonic() >= deadline:
            return None
        argvs[pid] = _argv(proc, pid)
    excluded: set[int] = set()
    for pid in candidates:
        if time.monotonic() >= deadline:
            return None
        argv = argvs[pid]
        command = ' '.join(argv)
        launcher_side = ((pid, table[pid][1]) in wait_ids or hold_argv(argv) is not None or _hook_launcher(argv))
        if not launcher_side and any(p.search(command) for p in patterns):
            excluded.add(pid)
        if launcher_side:
            excluded.add(pid)
            excluded.update(_subtree(children, pid))
            current = pid
            while parent.get(current) not in (None, root):
                up = parent[current]
                up_argv = argvs.get(up) or ['']
                if children.get(up, []) != [current] or not _LAUNCHERS.fullmatch(os.path.basename(up_argv[0])):
                    break
                excluded.add(up)
                current = up
    refs = []
    for pid in sorted(set(candidates) - excluded):
        text = _CONTROL.sub(' ', _program(argvs[pid]))
        refs.append(f'pid {pid}: {text}'.encode()[:200].decode('utf-8', 'ignore'))
        if len(refs) == REF_LIMIT:
            break
    return refs if time.monotonic() < deadline else None


def competing(member: dict, waits: list[dict], resident: tuple[str, ...], proc: str = '/proc',
              limit: int = SCAN_LIMIT) -> list[str] | None:
    """Up to four refs naming the member's competing live descendants; [] when drained;
    None when the scan cannot finish inside its bound."""
    deadline = time.monotonic() + SCAN_TIME_S
    try:
        table = _table(proc, limit, deadline)
    except ScanBound:
        return None
    root = member['pid']
    children = _descendants(table, root)
    return _refs(table, children, _subtree(children, root), root, waits, resident, proc, deadline)


def _cgroup(proc: str, pid: int) -> str | None:
    """The pid's cgroup v2 path (`0::/path`), or None when unreadable."""
    try:
        for line in _read(os.path.join(proc, str(pid), 'cgroup')).splitlines():
            if line.startswith('0::'):
                return line[3:] or None
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _ancestors(table, pid: int) -> set[int]:
    seen: set[int] = set()
    while pid in table and table[pid][0] not in seen and table[pid][0] > 0:
        pid = table[pid][0]
        seen.add(pid)
    return seen


def _cgroup_pids(directory: str, limit: int) -> list[str] | None:
    """The pids in a cgroup and every cgroup below it (`cgroup.procs` lists only its own);
    None when the top one cannot be read or the walk passes `limit` cgroups."""
    try:
        pids = _read(os.path.join(directory, 'cgroup.procs')).split()
    except (OSError, UnicodeDecodeError):
        return None
    seen = 1
    for parent, children, _ in os.walk(directory):
        for child in children:
            seen += 1
            if seen > limit:
                return None
            try:
                pids += _read(os.path.join(parent, child, 'cgroup.procs')).split()
            except (OSError, UnicodeDecodeError):
                return None
    return pids


def accounted(member: dict, resident: tuple[str, ...], proc: str = '/proc', cgroup_root: str = '/sys/fs/cgroup',
              limit: int = SCAN_LIMIT) -> list[str] | None:
    """Competing processes among the member's descendants and its cgroup's processes (which
    catches reparented children), as up to four refs; [] when none; None when the member is
    not alive by its handle, its cgroup cannot be read or a bound is exceeded (ruling 7)."""
    if alive(member, proc) is not True:
        return None
    root = member['pid']
    path = _cgroup(proc, root)
    if path is None:
        return None
    listed = _cgroup_pids(os.path.join(cgroup_root, path.lstrip('/')), limit)
    if listed is None:
        return None
    deadline = time.monotonic() + SCAN_TIME_S
    try:
        table = _table(proc, limit, deadline)
    except ScanBound:
        return None
    children = _descendants(table, root)
    grouped = {int(p) for p in listed if p.isdigit()}
    candidates = (set(_subtree(children, root)) | grouped) - {root} - _ancestors(table, root)
    candidates = sorted(pid for pid in candidates if pid in table and table[pid][2] not in ('Z', 'X', 'x'))
    return _refs(table, children, candidates, root, [], resident, proc, deadline)


def within(pid: int, member: dict, proc: str = '/proc', cgroup_root: str = '/sys/fs/cgroup') -> bool | None:
    """Whether `pid` is the member, a descendant of it or in its cgroup: True, False when it
    provably is not, None when the member is not alive by its handle or a cgroup cannot be
    read. `cgroup_root` is accepted for symmetry with `accounted`; membership is read from
    /proc."""
    if alive(member, proc) is not True:
        return None
    root = member['pid']
    if pid == root:
        return True
    seen, current = set(), pid
    while current not in seen:
        seen.add(current)
        stat = _stat(proc, current)
        if stat is None:
            break
        if stat[0] == root:
            return True
        if stat[0] <= 1:
            break
        current = stat[0]
    mine, theirs = _cgroup(proc, root), _cgroup(proc, pid)
    if mine is None or theirs is None:
        return None
    return theirs == mine or theirs.startswith(mine.rstrip('/') + '/')


def has_wait(member: dict, request_id: str, proc: str = '/proc', limit: int = SCAN_LIMIT) -> bool:
    """Whether a hold wait for request_id runs under the member process."""
    deadline = time.monotonic() + SCAN_TIME_S
    try:
        table = _table(proc, limit, deadline)
    except ScanBound:
        return False
    for pid in _subtree(_descendants(table, member['pid']), member['pid']):
        if hold_argv(_argv(proc, pid)) == ('wait', request_id):
            return True
    return False
