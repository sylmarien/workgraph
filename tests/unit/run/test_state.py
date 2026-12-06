"""Tests for the run state."""

from pathlib import Path

import pytest

from tests.util.paths import RUN_STATE_DIR, STATE_FILE
from workgraph.run import (
    RecordError,
    read_state,
)

SHAPE_REASON = 'expected a JSON object with string "workflow", "node", and "run_record"'


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"", "Expecting value: line 1 column 1 (char 0)"),
        (
            b'{"workflow": "loop", "no',
            "Unterminated string starting at: line 1 column 22 (char 21)",
        ),
        (b"\xff", "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"),
        (b'["loop", "check"]', SHAPE_REASON),
        (b'{"workflow": "loop", "run_record": "/records/default/first"}', SHAPE_REASON),
        (
            b'{"workflow": 7, "node": "check", "run_record": "/records/default/first"}',
            SHAPE_REASON,
        ),
        (b'{"workflow": "loop", "node": "check"}', SHAPE_REASON),
        (b'{"workflow": "loop", "node": "check", "run_record": 3}', SHAPE_REASON),
    ],
    ids=[
        "empty",
        "truncated",
        "not-utf-8",
        "array",
        "no-node",
        "numeric-workflow",
        "no-run-record",
        "run-record-not-a-string",
    ],
)
def test_read_state_rejects_a_malformed_state_file(
    tmp_path: Path, content: bytes, reason: str
) -> None:
    (tmp_path / RUN_STATE_DIR).mkdir(parents=True)
    (tmp_path / STATE_FILE).write_bytes(content)

    with pytest.raises(RecordError) as error_info:
        read_state(tmp_path)

    assert str(error_info.value) == (f"malformed run state at {tmp_path / STATE_FILE}: {reason}")


def test_read_state_returns_none_without_a_state_file(tmp_path: Path) -> None:
    assert read_state(tmp_path) is None
