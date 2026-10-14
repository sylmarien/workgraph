"""Tests for the workflows bundled with the package."""

from pathlib import Path

import pytest

from workgraph.cli import main


@pytest.mark.parametrize("workflow_name", ["wg", "wg-eco", "wg_codex"])
def test_bundled_workflow_renders_through_viz(
    project: Path, home: Path, workflow_name: str
) -> None:
    assert main(["viz", workflow_name]) == 0
