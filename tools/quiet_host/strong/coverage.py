"""Strong-hold qualification: the operator's local/harnesses/strong-hold-coverage.toml,
the declared harness names and the configuration identity a hold pins (plan rulings 10
and 11). Quiet-host qualification is never read as strong evidence."""
import hashlib
import os

from turn_pause.record import Frozen

from ..coverage import GAP_LIMIT, HARNESS_LIMIT, CoverageError, read_toml, text

__all__ = ['CHECKOUT', 'CoverageError', 'Paths', 'StrongEntry', 'configuration', 'declared', 'default_paths',
           'load_strong']

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
_TEXT_KEYS = ('version', 'mode', 'configuration')
_KEYS = frozenset(_TEXT_KEYS + ('sustained', 'shutdown', 'gaps'))


class Paths(Frozen):
    """The quiet-host and strong-hold qualification files and the declared harness list."""
    __slots__ = _fields = ('quiet', 'strong', 'harnesses')


class StrongEntry(Frozen):
    __slots__ = _fields = ('harness', 'version', 'mode', 'configuration', 'sustained', 'shutdown', 'gaps')


def default_paths(checkout: str) -> Paths:
    local = os.path.join(checkout, 'local', 'harnesses')
    return Paths(quiet=os.path.join(local, 'quiet-host-coverage.toml'),
                 strong=os.path.join(local, 'strong-hold-coverage.toml'),
                 harnesses=os.path.join(checkout, 'harnesses.toml'))


def load_strong(path: str) -> dict[str, StrongEntry]:
    data = read_toml(path)
    if not data:
        raise CoverageError(f'{path}: names no harness')
    if len(data) > HARNESS_LIMIT:
        raise CoverageError(f'{path}: more than {HARNESS_LIMIT} harnesses')
    entries = {}
    for harness, table in data.items():
        where = f'{path}: [{harness}]'
        text(harness, where)
        if not isinstance(table, dict) or set(table) != _KEYS:
            raise CoverageError(f'{where} must have exactly {sorted(_KEYS)}')
        for key in ('sustained', 'shutdown'):
            if not isinstance(table[key], bool):
                raise CoverageError(f'{where} {key} must be true or false')
        gaps = table['gaps']
        if not isinstance(gaps, list) or len(gaps) > GAP_LIMIT:
            raise CoverageError(f'{where} gaps must be a list of at most {GAP_LIMIT}')
        entries[harness] = StrongEntry(harness=harness, **{k: text(table[k], f'{where} {k}') for k in _TEXT_KEYS},
                                       sustained=table['sustained'], shutdown=table['shutdown'],
                                       gaps=tuple(text(g, f'{where} gaps') for g in gaps))
    return entries


def declared(path: str) -> tuple[str, ...]:
    """The `[harnesses.<name>]` names of harnesses.toml, sorted."""
    harnesses = read_toml(path).get('harnesses')
    if not isinstance(harnesses, dict) or not harnesses:
        raise CoverageError(f'{path}: declares no [harnesses.<name>] table')
    return tuple(sorted(harnesses))


def _bytes(path: str) -> bytes:
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except OSError as error:
        raise CoverageError(f'{path}: {error.strerror or error}') from None


def configuration(paths: Paths) -> str:
    """`strong:` and 16 hex digits of the SHA-256 over both qualification files (ruling 10)."""
    digest = hashlib.sha256()
    for path in (paths.quiet, paths.strong):
        raw = _bytes(path)
        digest.update(len(raw).to_bytes(8, 'big'))
        digest.update(raw)
    return 'strong:' + digest.hexdigest()[:16]
