"""Tests for the limit computations of a run and the commit of its directory."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import commit_empty, init_repository, read_repository_head
from workgraph.run import compute_cost_limit, compute_time_limits, read_head


@pytest.mark.parametrize(
    ("workflow", "state", "time_limits"),
    [
        ({}, {}, {}),
        ({"budget": {"time_soft": 10, "time_hard": 60}}, {}, {"soft": 10, "hard": 60}),
        (
            {"budget": {"time_soft": 10, "time_hard": 60}},
            {"added_time": 5},
            {"soft": 15, "hard": 65},
        ),
    ],
    ids=["undeclared", "declared", "granted"],
)
def test_time_limits_add_the_granted_time_to_each_declared_limit(
    workflow: dict[str, Any], state: dict[str, Any], time_limits: dict[str, float]
) -> None:
    assert compute_time_limits(workflow, state) == time_limits


@pytest.mark.parametrize(
    ("workflow", "state", "cost_limit"),
    [
        ({}, {}, None),
        ({"budget": {"cost": 2}}, {}, 2),
        ({"budget": {"cost": 2}}, {"added_cost": 0.5}, 2.5),
    ],
    ids=["undeclared", "declared", "granted"],
)
def test_the_cost_limit_adds_the_granted_cost_to_the_declared_limit(
    workflow: dict[str, Any], state: dict[str, Any], cost_limit: float | None
) -> None:
    assert compute_cost_limit(workflow, state) == cost_limit


def test_read_head_returns_the_commit_of_the_work_tree(tmp_path: Path) -> None:
    init_repository(tmp_path)
    commit_empty(tmp_path, "init")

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
    commit_empty(directory, "init")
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
