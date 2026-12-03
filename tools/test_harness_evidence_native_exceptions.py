import json
from pathlib import Path

import pytest

from harness_evidence import _native_exceptions

ROOT = Path(__file__).parent / "fixtures/harness-evidence"
CASES = json.loads((ROOT / "relay-exceptions.json").read_bytes())


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_decoder_against_frozen_native_reader_facts(case):
    assert _native_exceptions.decode(case["reader"], ROOT / case["path"], case["input"]) == case["expected"]
