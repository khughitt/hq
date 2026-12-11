"""The operator's quiet-host qualification file (local/harnesses/quiet-host-coverage.toml):
per harness, what was qualified, its gaps, the Stop backstop switch and resident patterns."""
import re
import tomllib

from turn_pause.record import Frozen

__all__ = ['CoverageError', 'Entry', 'load', 'read_toml', 'text']

FILE_LIMIT = 64 * 1024
TEXT_LIMIT = 256
HARNESS_LIMIT = 16
GAP_LIMIT = 4
RESIDENT_LIMIT = 16
_TEXT_KEYS = ('version', 'mode', 'configuration')
_KEYS = frozenset(_TEXT_KEYS + ('covered', 'gaps', 'stop_backstop', 'resident'))
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


class CoverageError(Exception):
    """The qualification file is missing or invalid; the verifier answers nothing."""


class Entry(Frozen):
    __slots__ = _fields = ('harness', 'version', 'mode', 'configuration', 'covered', 'gaps', 'stop_backstop',
                           'resident')


def text(value, where: str) -> str:
    if not isinstance(value, str) or not value or _CONTROL.search(value) or len(value.encode()) > TEXT_LIMIT:
        raise CoverageError(f'{where} must be 1-{TEXT_LIMIT} bytes of text without control characters')
    return value


def read_toml(path: str) -> dict:
    """A bounded qualification file, parsed; CoverageError when missing or invalid."""
    try:
        with open(path, 'rb') as handle:
            raw = handle.read(FILE_LIMIT + 1)
    except OSError as error:
        raise CoverageError(f'{path}: {error.strerror or error}') from None
    if len(raw) > FILE_LIMIT:
        raise CoverageError(f'{path}: over {FILE_LIMIT} bytes')
    try:
        return tomllib.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CoverageError(f'{path}: {error}') from None


def load(path: str) -> dict[str, Entry]:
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
        for key in ('covered', 'stop_backstop'):
            if not isinstance(table[key], bool):
                raise CoverageError(f'{where} {key} must be true or false')
        gaps, resident = table['gaps'], table['resident']
        if not isinstance(gaps, list) or len(gaps) > GAP_LIMIT:
            raise CoverageError(f'{where} gaps must be a list of at most {GAP_LIMIT}')
        if not isinstance(resident, list) or len(resident) > RESIDENT_LIMIT:
            raise CoverageError(f'{where} resident must be a list of at most {RESIDENT_LIMIT}')
        for pattern in resident:
            try:
                re.compile(text(pattern, f'{where} resident'))
            except re.error as error:
                raise CoverageError(f'{where} resident {pattern!r}: {error}') from None
        entries[harness] = Entry(harness=harness, **{k: text(table[k], f'{where} {k}') for k in _TEXT_KEYS},
                                 covered=table['covered'], gaps=tuple(text(g, f'{where} gaps') for g in gaps),
                                 stop_backstop=table['stop_backstop'], resident=tuple(resident))
    return entries
