"""A privacy denylist the session-log fixtures must not match.

Generic patterns (home and mount paths, Dropbox, email addresses, real tool-use ids and
UUIDs) always apply. An operator adds their own names (user, hosts) one per line in
local/private-terms.txt; without that file only the generic patterns apply.
"""
from pathlib import Path
import re

TERMS = Path(__file__).resolve().parents[1] / "local" / "private-terms.txt"
GENERIC = (r"/home/|/mnt/|/Users/|Dropbox|@[a-z]+\.(com|org)|toolu_01"
           r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def private_pattern(terms: Path = TERMS) -> re.Pattern:
    try:
        lines = terms.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    words = [re.escape(line.strip()) for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return re.compile("|".join([GENERIC, *words]))


PRIVATE = private_pattern()
