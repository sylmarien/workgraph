"""Tests for the reading of the git state of a directory."""

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import add_linked_worktree, commit_index, init_repository, read_repository_head
from workgraph.git import read_head, read_run_git_directory, read_working_tree_git_directory


def test_read_head_returns_the_commit_of_the_work_tree(tmp_path: Path) -> None:
    init_repository(tmp_path)
    commit_index(tmp_path, "init")

    head = read_head(tmp_path)

    assert head is not None
    assert re.fullmatch("[0-9a-f]{40}", head)
    assert head == read_repository_head(tmp_path)


def set_up_no_repository(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pass


def set_up_no_commit(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)


def set_up_no_git(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)
    commit_index(directory, "init")
    empty_directory = directory / "empty"
    empty_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_directory))


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_no_commit, set_up_no_git],
    ids=lambda set_up_function: set_up_function.__name__,
)
def test_read_head_returns_none_without_a_commit_or_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_head(tmp_path) is None
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize(
    "case_directory_name",
    ["repo", "repo/sub", "linked"],
    ids=["top-level", "subdirectory", "linked-worktree"],
)
def test_read_run_git_directory_returns_the_common_git_directory(
    tmp_path: Path, case_directory_name: str
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    init_repository(repository)
    commit_index(repository, "init")
    (repository / "sub").mkdir()
    add_linked_worktree(repository, tmp_path / "linked")

    assert read_run_git_directory(tmp_path / case_directory_name) == repository / ".git"


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_no_git],
    ids=lambda set_up_function: set_up_function.__name__,
)
def test_read_run_git_directory_returns_none_outside_a_repository_or_without_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_run_git_directory(tmp_path) is None
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize(
    ("case_directory_name", "git_directory_name"),
    [
        ("repo", ".git"),
        ("repo/sub", ".git"),
        ("linked", ".git/worktrees/linked"),
        ("linked/sub", ".git/worktrees/linked"),
    ],
    ids=["main-top-level", "main-subdirectory", "linked-top-level", "linked-subdirectory"],
)
def test_read_working_tree_git_directory_returns_the_git_directory_of_the_working_tree(
    tmp_path: Path, case_directory_name: str, git_directory_name: str
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    init_repository(repository)
    commit_index(repository, "init")
    (repository / "sub").mkdir()
    add_linked_worktree(repository, tmp_path / "linked")
    (tmp_path / "linked" / "sub").mkdir()

    assert (
        read_working_tree_git_directory(tmp_path / case_directory_name)
        == repository / git_directory_name
    )


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_no_git],
    ids=lambda set_up_function: set_up_function.__name__,
)
def test_read_working_tree_git_directory_returns_none_outside_a_repository_or_without_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_working_tree_git_directory(tmp_path) is None
    assert capfd.readouterr() == ("", "")
