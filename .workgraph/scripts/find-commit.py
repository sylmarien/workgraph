#!/usr/bin/env python3
"""Check whether implement made a commit since the review: the HEAD that review-loop recorded against HEAD."""

import subprocess
import sys
from pathlib import Path

REVIEWED_HEAD_FILE = Path(".workgraph/run-state/reviewed-head")


def main() -> int:
    """Print one line and return 1 when the recorded HEAD equals HEAD, and return 0 otherwise."""
    if not REVIEWED_HEAD_FILE.is_file():
        return 0
    completed = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    if completed.returncode != 0 or completed.stdout != REVIEWED_HEAD_FILE.read_text(
        encoding="utf-8"
    ):
        return 0
    print(f"implement made no commit since the review of {completed.stdout.strip()}")
    return 1


sys.exit(main())
