"""Tests for the reading of the git state of a directory."""

import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.util.git_repositories import (
    add_linked_worktree,
    add_origin,
    commit_index,
    init_repository,
    read_repository_head,
)
from workgraph.git import (
    read_git_output,
    read_head,
    read_repository_name,
    read_run_git_directory,
    read_working_tree_git_directory,
)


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


@pytest.mark.parametrize(
    ("origin_url", "repository_name"),
    [
        ("https://example.com/owner/workgraph.git", "workgraph"),
        ("git@example.com:owner/workgraph.git", "workgraph"),
        ("git@example.com:workgraph.git", "workgraph"),
        ("https://example.com/owner/workgraph", "workgraph"),
        ("https://example.com/owner/workgraph/", "workgraph"),
        ("https://example.com/owner/workgraph//", "workgraph"),
        ("https://example.com/owner/workgraph.git.git", "workgraph.git"),
    ],
    ids=[
        "https-with-git-suffix",
        "scp-form",
        "scp-form-without-slash",
        "https-without-suffix",
        "https-with-trailing-slash",
        "https-with-several-trailing-slashes",
        "https-with-two-git-suffixes",
    ],
)
def test_read_repository_name_returns_the_last_component_of_the_origin_url_without_one_git_suffix(
    tmp_path: Path, origin_url: str, repository_name: str
) -> None:
    repository = tmp_path / "src"
    repository.mkdir()
    init_repository(repository)
    add_origin(repository, origin_url)

    assert read_repository_name(repository) == repository_name


def test_read_repository_name_of_a_linked_worktree_returns_the_name_of_its_origin(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "src"
    repository.mkdir()
    init_repository(repository)
    commit_index(repository, "init")
    add_origin(repository, "https://example.com/owner/workgraph.git")
    add_linked_worktree(repository, tmp_path / "linked")

    assert read_repository_name(tmp_path / "linked") == "workgraph"


def set_up_no_origin(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)


def set_up_origin_without_git(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_repository(directory)
    add_origin(directory, "https://example.com/owner/workgraph.git")
    empty_directory = directory / "empty"
    empty_directory.mkdir()
    monkeypatch.setenv("PATH", str(empty_directory))


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_origin, set_up_no_repository, set_up_origin_without_git],
    ids=["no-origin", "no-repository", "no-git"],
)
def test_read_repository_name_returns_none_without_an_origin_outside_git_or_without_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_repository_name(tmp_path) is None
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize(
    "origin_url",
    ["..", ".", "https://example.com/owner/.git", "//"],
    ids=["dot-dot", "dot", "only-git-suffix", "only-slashes"],
)
def test_read_repository_name_returns_none_for_an_empty_name_or_a_dot_name(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], origin_url: str
) -> None:
    init_repository(tmp_path)
    add_origin(tmp_path, origin_url)

    assert read_repository_name(tmp_path) is None
    assert capfd.readouterr() == ("", "")


def test_read_git_output_returns_the_stdout_of_the_git_command_without_its_trailing_newline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    init_repository(tmp_path)
    add_origin(tmp_path, "https://example.com/owner/workgraph.git")

    assert read_git_output(tmp_path, "remote", "-v") == (
        "origin\thttps://example.com/owner/workgraph.git (fetch)\n"
        "origin\thttps://example.com/owner/workgraph.git (push)"
    )


@pytest.mark.parametrize(
    "set_up",
    [set_up_no_repository, set_up_no_git],
    ids=lambda set_up_function: set_up_function.__name__,
)
def test_read_git_output_returns_none_outside_a_repository_or_without_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    set_up: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    set_up(tmp_path, monkeypatch)

    assert read_git_output(tmp_path, "rev-parse", "--show-toplevel") is None
    assert capfd.readouterr() == ("", "")
