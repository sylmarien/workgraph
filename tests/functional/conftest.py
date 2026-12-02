"""Fixtures of the functional suite: stdin and git."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.helpers import (
    GIT_PROJECT_GITIGNORE,
    commit_index,
    init_repository,
    stage_paths,
)


@pytest.fixture
def stdin_holding_a_line(tmp_path: Path) -> Iterator[None]:
    """Put a file holding one line on fd 0 of the test process and restore fd 0 at teardown.

    A child process that inherits fd 0 reads the line.
    """
    line_path = tmp_path / "stdin-line.txt"
    line_path.write_text("a line on stdin\n")
    original_stdin = os.dup(0)
    try:
        with line_path.open("rb") as line_file:
            os.dup2(line_file.fileno(), 0)
        yield
    finally:
        os.dup2(original_stdin, 0)
        os.close(original_stdin)


@pytest.fixture
def git_project(project: Path, fake_claude: None, fake_codex: None, fake_uv: None) -> Path:
    """Make the project a git repository, run by fake claude, codex, and uv.

    The one commit holds the `.gitignore` that keeps the fake executables and their records.
    """
    init_repository(project)
    (project / ".gitignore").write_text(GIT_PROJECT_GITIGNORE)
    stage_paths(project, ".gitignore")
    commit_index(project, "init")
    return project
