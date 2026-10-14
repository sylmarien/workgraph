"""Tests for the limit computations of a run."""

from typing import Any

import pytest

from workgraph.run import compute_cost_limit, compute_time_limits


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
