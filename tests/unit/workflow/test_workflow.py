"""Tests for workflow discovery, loading, and validation."""

import math
from dataclasses import astuple
from pathlib import Path
from typing import Any, cast

import pytest
import tomlkit

from tests.util.paths import WORKFLOW_CONFIGS_DIR
from tests.util.workflow_files import (
    MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
    PASS_AND_FAIL_OUTCOME_ENTRIES,
    PLANNER_DEFINITION,
    build_missing_agent_definition_message,
    map_levels_to_base_directories,
    remove_agent,
    write_agent,
    write_script,
    write_workflow,
    write_workflow_text,
)
from workgraph.workflow import (
    NodeDefinition,
    OutcomeEntry,
    TransitionEntry,
    WorkflowError,
    find_agent_definition_file,
    find_node_kind,
    list_levels,
    list_workflows,
    load_workflow,
    parse_duration,
    parse_value_change,
    render_mermaid,
    resolve_access,
    resolve_agent_settings,
    split_value_name,
)

VALID_MERMAID = """\
flowchart TD
    implement([implement])
    implement -->|done| test
    implement -.->|budget.visits| END
    test -->|pass| review
    test -->|fail| implement
    review -->|approved| END
    review -->|changes_requested| implement"""

LEVELS_MESSAGE = "of the target directory, the invocation directory, or the home directory"
# The mermaid lines of the nodes of budget_transitions up to the transition lines of test.
BUDGET_TRANSITIONS_LINES_THROUGH_TEST = """\
flowchart TD
    implement([implement])
    approve-more{{approve-more}}
    approve-more -->|accept: otherwise| CONTINUE
    approve-more -->|reject| summary
    implement -->|pass| find-commit
    implement -->|fail| END
    find-commit -->|pass| test
    find-commit -->|fail| END
    test -->|pass: otherwise| acceptance
    test -->|fail| implement"""
# The mermaid lines of the nodes of budget_transitions after test.
BUDGET_TRANSITIONS_LINES_AFTER_TEST = """\
    acceptance -->|pass| END
    acceptance -->|fail| END
    summary -->|pass| END
    summary -->|fail| END
"""
BUDGET_TRANSITIONS_NODE_LINES = (
    f"{BUDGET_TRANSITIONS_LINES_THROUGH_TEST}\n"
    "    test -.->|budget.visits| summary\n"
    f"{BUDGET_TRANSITIONS_LINES_AFTER_TEST}"
)
PASS_AND_FAIL_LOADED_ENTRIES = (
    OutcomeEntry("pass", "success", (0,), "forward"),
    OutcomeEntry("fail", "failure", "catchall", "output"),
)
COST_TRANSITION_LIST = [
    {"when": "spent_cost < 50", "to": "approve-more"},
    {"to": "summary"},
]


def test_valid_workflow_renders_expected_mermaid(project: Path) -> None:
    write_workflow(project, "valid")
    assert render_mermaid(load_workflow("valid", Path())) == VALID_MERMAID


@pytest.mark.parametrize("harness_name", ["claude", "codex", "pi", "copilot", "amp", "antigravity"])
def test_every_accepted_harness_loads(project: Path, harness_name: str) -> None:
    write_workflow(project, "valid", {"defaults.harness": harness_name})
    assert load_workflow("valid", Path())["defaults"]["harness"] == harness_name


def test_a_workflow_loads_with_a_harness_table_for_each_harness(project: Path) -> None:
    write_workflow(project, "harness_tables")
    workflow = load_workflow("harness_tables", Path())
    assert workflow["defaults"] == {
        "harness": "claude",
        "access": ["cache"],
        "claude": {
            "model": "opus",
            "effort": "high",
            "arguments": ["--model", "sonnet", "", '{"a": 1} {other}'],
            "resume_arguments": [],
        },
        "codex": {
            "model": "gpt-6.2-sol",
            "effort": "medium",
            "arguments": ["--skip-git-repo-check"],
            "resume_arguments": ["-c", 'sandbox_mode="workspace-write"'],
        },
        "pi": {
            "model": "pi-model",
            "effort": "low",
            "arguments": ["--no-tools"],
            "resume_arguments": ["--tools", "bash"],
        },
        "copilot": {
            "model": "copilot-model",
            "effort": "xhigh",
            "arguments": ["--no-ask-user"],
            "resume_arguments": ["--no-auto-update"],
        },
        "amp": {
            "model": "smart",
            "effort": "high",
            "arguments": ["--no-ide"],
            "resume_arguments": ["--no-ide", "--mcp-config", "{}"],
        },
        "antigravity": {
            "model": "gemini-4-neon",
            "effort": "high",
            "arguments": ["--dangerously-skip-permissions"],
            "resume_arguments": ["--dangerously-skip-permissions", "--sandbox"],
        },
    }
    assert workflow["nodes"]["build"]["arguments"] == ["", '{"b": 2}']
    assert workflow["nodes"]["build"]["resume_arguments"] == []


def test_a_node_selects_a_harness_over_the_default(project: Path) -> None:
    write_workflow(project, "mixed_harnesses")
    workflow = load_workflow("mixed_harnesses", Path())
    assert workflow["defaults"]["harness"] == "claude"
    assert {
        node_name: node_definition.get("harness")
        for node_name, node_definition in workflow["nodes"].items()
    } == {
        "plan": None,
        "build": "codex",
        "review": "pi",
        "document": "copilot",
        "ship": "amp",
        "publish": "antigravity",
    }


FAN_MERMAID = """\
flowchart TD
    checks([checks])
    checks --> lint
    checks --> typecheck
    checks -->|pass| END
    checks -->|fail| END"""


ROUTED_REVIEW_MERMAID = """\
flowchart TD
    review([review])
    review -->|approve| pr
    review -->|changes: implement.visits < 3| implement
    review -->|changes: spent_cost < review_cost and spent_time < review_time| implement
    review -->|changes: otherwise| summary
    implement -->|pass| review
    implement -->|fail| END
    pr -->|pass| END
    pr -->|fail| END
    summary -->|pass| END
    summary -->|fail| END"""


def test_render_mermaid_draws_a_steer_node_as_a_circle_without_an_outgoing_edge(
    project: Path,
) -> None:
    write_workflow(project, "steer")
    assert render_mermaid(load_workflow("steer", Path())) == (
        "flowchart TD\n"
        "    first([first])\n"
        "    first -->|pass| END\n"
        "    first -->|fail| check\n"
        "    check -->|pass| END\n"
        "    check -->|fail| ask-human\n"
        "    ask-human((ask-human))"
    )


@pytest.mark.parametrize(
    ("name", "overrides", "node_name", "expected_outcomes"),
    [
        pytest.param(
            "agents",
            {
                "nodes.plan.outcomes": ["done", "blocked"],
                "nodes.plan.transitions": {"done": "END", "blocked": "END"},
            },
            "plan",
            (OutcomeEntry("done", "neutral"), OutcomeEntry("blocked", "neutral")),
            id="strings",
        ),
        pytest.param(
            "toned",
            None,
            "implement",
            (
                OutcomeEntry("done", "neutral"),
                OutcomeEntry("blocked", "failure"),
                OutcomeEntry("stale", "attention"),
                OutcomeEntry("skip", "neutral"),
            ),
            id="strings-and-tables",
        ),
        pytest.param(
            "fan_agents",
            None,
            "lint",
            (OutcomeEntry("pass", "neutral"), OutcomeEntry("fail", "neutral")),
            id="fanned-out-agent-node-with-pass-and-fail",
        ),
    ],
)
def test_an_agent_node_loads_the_name_and_the_tone_of_each_outcome_entry(
    project: Path,
    name: str,
    overrides: dict[str, object] | None,
    node_name: str,
    expected_outcomes: tuple[OutcomeEntry, ...],
) -> None:
    write_workflow(project, name, overrides)
    assert load_workflow(name, Path())["nodes"][node_name]["outcomes"] == expected_outcomes


@pytest.mark.parametrize(
    ("overrides", "expected_entries"),
    [
        pytest.param(
            {
                "nodes.checks.outcomes": [
                    {"name": "broken", "any": ["FAILURE", "fail"], "tone": "attention"},
                    {"name": "pass", "all": "pass"},
                    {"name": "fail"},
                ],
                "nodes.checks.transitions": {"broken": "END", "pass": "END", "fail": "END"},
            },
            [
                ("broken", "attention", (), None, False, ("any", ("FAILURE", "fail"))),
                ("pass", "neutral", (), None, False, ("all", ("pass",))),
                ("fail", "neutral", (), None, False, None),
            ],
            id="conditions-in-declaration-order",
        ),
        pytest.param(
            {
                "nodes.checks.outcomes": [{"name": "done"}],
                "nodes.checks.transitions": {"done": "END"},
            },
            [("done", "neutral", (), None, False, None)],
            id="single-outcome-entry",
        ),
    ],
)
def test_a_map_node_loads_its_declared_outcome_entries(
    project: Path, overrides: dict[str, object], expected_entries: list[tuple[object, ...]]
) -> None:
    write_workflow(project, "fan", overrides)
    outcome_entries = load_workflow("fan", Path())["nodes"]["checks"]["outcomes"]
    assert [astuple(entry) for entry in outcome_entries] == expected_entries


def test_a_gate_node_without_declared_outcomes_loads_the_default_outcome_entries(
    project: Path,
) -> None:
    write_workflow(project, "gated")
    outcome_entries = load_workflow("gated", Path())["nodes"]["approve"]["outcomes"]
    assert [astuple(entry) for entry in outcome_entries] == [
        ("accept", "success", (), None, False, None),
        ("reject", "attention", (), None, True, None),
    ]


def test_a_fanned_out_node_without_the_outcome_pass_loads(project: Path) -> None:
    write_workflow(
        project,
        "handoff_into_fan",
        {
            "nodes.lint.outcomes": ["done", "skip"],
            "nodes.checks.outcomes": [{"name": "pass", "any": "done"}, {"name": "fail"}],
        },
    )
    nodes = load_workflow("handoff_into_fan", Path())["nodes"]
    assert [entry.name for entry in nodes["lint"]["outcomes"]] == ["done", "skip"]


def test_an_outcome_named_failure_loads(project: Path) -> None:
    write_workflow(
        project,
        "agents",
        {
            "nodes.plan.outcomes": ["done", "failure"],
            "nodes.plan.transitions": {"done": "END", "failure": "END"},
        },
    )
    outcome_entries = load_workflow("agents", Path())["nodes"]["plan"]["outcomes"]
    assert [entry.name for entry in outcome_entries] == ["done", "failure"]


@pytest.mark.parametrize(
    ("overrides", "expected_outcomes"),
    [
        pytest.param(
            None,
            (
                OutcomeEntry("plan", "success"),
                OutcomeEntry("revise", "attention", requires_feedback=True),
                OutcomeEntry("drop", "neutral"),
            ),
            id="names-tones-and-feedback",
        ),
        pytest.param(
            {
                "nodes.approve-design.outcomes": [{"name": "accept", "feedback": False}, "reject"],
                "nodes.approve-design.transitions": {"accept": "plan", "reject": "design"},
            },
            (OutcomeEntry("accept", "neutral"), OutcomeEntry("reject", "neutral")),
            id="feedback-false-and-reject-without-feedback",
        ),
    ],
)
def test_a_gate_node_loads_its_declared_outcome_entries(
    project: Path, overrides: dict[str, object] | None, expected_outcomes: tuple[OutcomeEntry, ...]
) -> None:
    write_workflow(project, "named_decisions", overrides)
    workflow = load_workflow("named_decisions", Path())
    assert workflow["nodes"]["approve-design"]["outcomes"] == expected_outcomes


def test_a_steer_node_loads_with_its_text(project: Path) -> None:
    write_workflow(project, "steer")
    expected_node: dict[str, object] = {
        "steer": "Fix it, then resume.",
        "transitions": {},
        "budget": {},
        "outcomes": (),
    }
    assert load_workflow("steer", Path())["nodes"]["ask-human"] == expected_node


@pytest.mark.parametrize(
    ("name", "overrides", "node_name", "expected_outcomes"),
    [
        pytest.param(
            "review_tier",
            None,
            "review-tier",
            (
                OutcomeEntry("low", "neutral", (0,), "output"),
                OutcomeEntry("standard", "neutral", (10,), "output"),
                OutcomeEntry("high", "attention", (11,), "output"),
                OutcomeEntry("error", "failure", "catchall", "output"),
            ),
            id="script-node-with-four-outcome-entries",
        ),
        pytest.param(
            "minimal",
            None,
            "check",
            (
                OutcomeEntry("pass", "success", (0,), "forward"),
                OutcomeEntry("fail", "failure", "catchall", "output"),
            ),
            id="command-node-with-tone-and-handoff",
        ),
        pytest.param(
            "minimal",
            {
                "nodes.check.outcomes": [
                    {"name": "pass", "exit": [3, 1], "handoff": "none"},
                    {"name": "fail", "exit": "catchall"},
                ]
            },
            "check",
            (
                OutcomeEntry("pass", "neutral", (3, 1), "none"),
                OutcomeEntry("fail", "neutral", "catchall", "output"),
            ),
            id="exit-list-and-handoff-none",
        ),
    ],
)
def test_a_command_node_loads_its_outcome_entries(
    project: Path,
    name: str,
    overrides: dict[str, object] | None,
    node_name: str,
    expected_outcomes: tuple[OutcomeEntry, ...],
) -> None:
    write_script(project, "tier.py", "#!/bin/sh\n")
    write_workflow(project, name, overrides)
    assert load_workflow(name, Path())["nodes"][node_name]["outcomes"] == expected_outcomes


@pytest.mark.parametrize(
    ("name", "overrides", "node_name", "transition_key", "expected_transition"),
    [
        pytest.param("steer", None, "check", "fail", "ask-human", id="target-string"),
        pytest.param(
            "steer",
            {"nodes.check.transitions.fail": [{"to": "ask-human"}]},
            "check",
            "fail",
            [TransitionEntry("ask-human", None, (), ())],
            id="transition-entry",
        ),
        pytest.param("steer_gate", None, "approve", "reject", "ask-human", id="decision"),
    ],
)
def test_an_outcome_and_a_decision_may_target_a_steer_node(
    project: Path,
    name: str,
    overrides: dict[str, object] | None,
    node_name: str,
    transition_key: str,
    expected_transition: str | list[TransitionEntry],
) -> None:
    write_workflow(project, name, overrides)
    node_definition = load_workflow(name, Path())["nodes"][node_name]
    assert node_definition["transitions"][transition_key] == expected_transition


def test_find_node_kind_returns_steer_for_a_steer_node(project: Path) -> None:
    write_workflow(project, "steer")
    assert find_node_kind(load_workflow("steer", Path())["nodes"]["ask-human"]) == "steer"


def test_render_mermaid_draws_one_edge_per_transition_entry(project: Path) -> None:
    write_workflow(project, "routed_review")
    assert render_mermaid(load_workflow("routed_review", Path())) == ROUTED_REVIEW_MERMAID


def test_a_transition_list_loads_its_transition_entries_in_file_order(project: Path) -> None:
    write_workflow(project, "routed_review")
    transition = load_workflow("routed_review", Path())["nodes"]["review"]["transitions"]["changes"]
    assert [
        (entry.target, entry.condition, [astuple(comparison) for comparison in entry.comparisons])
        for entry in cast(list[TransitionEntry], transition)
    ] == [
        ("implement", "implement.visits < 3", [("implement.visits", "<", 3.0)]),
        (
            "implement",
            "spent_cost < review_cost and spent_time < review_time",
            [("spent_cost", "<", "review_cost"), ("spent_time", "<", "review_time")],
        ),
        ("summary", None, []),
    ]


def test_a_transition_entry_loads_its_value_changes_in_the_order_add_sub_set(
    project: Path,
) -> None:
    transition_entry = {
        "to": "END",
        "set": {"implement": {"visits": 0}},
        "add": {"budget": {"cost": 1}},
        "sub": {"max_rounds": 1},
    }
    write_workflow(project, "routed", {"nodes.review.transitions.fail": [transition_entry]})
    transition = load_workflow("routed", Path())["nodes"]["review"]["transitions"]["fail"]
    first_entry = cast(list[TransitionEntry], transition)[0]
    assert [astuple(value_change) for value_change in first_entry.value_changes] == [
        ("add", "budget.cost", 1.0),
        ("sub", "max_rounds", 1.0),
        ("set", "implement.visits", 0),
    ]


@pytest.mark.parametrize(
    ("overrides", "cost_transition"),
    [
        pytest.param({}, "approve-more", id="target-string"),
        pytest.param(
            {"budget.transitions.cost": COST_TRANSITION_LIST},
            [
                ("approve-more", "spent_cost < 50", (("spent_cost", "<", 50.0),), ()),
                ("summary", None, (), ()),
            ],
            id="transition-entries",
        ),
    ],
)
def test_the_budget_transitions_load_as_a_target_string_or_a_list_of_transition_entries(
    project: Path, overrides: dict[str, object], cost_transition: object
) -> None:
    write_workflow(project, "budget_transitions", overrides)
    workflow = load_workflow("budget_transitions", Path())
    [(limit_key, transition)] = workflow["budget_transitions"].items()
    assert limit_key == "cost"
    assert (
        transition if isinstance(transition, str) else [astuple(entry) for entry in transition]
    ) == cost_transition
    assert workflow["budget"] == {"cost": 30.0}


def test_a_workflow_without_budget_transitions_loads_no_budget_transition(project: Path) -> None:
    write_workflow(project, "minimal")
    assert load_workflow("minimal", Path())["budget_transitions"] == {}


def test_render_mermaid_draws_each_budget_transition_of_the_budget_table_as_a_dotted_edge_after_the_lines_of_the_nodes(
    project: Path,
) -> None:
    write_workflow(project, "budget_transitions")
    assert render_mermaid(load_workflow("budget_transitions", Path())) == (
        BUDGET_TRANSITIONS_NODE_LINES + "    budget.cost -.-> approve-more"
    )


def test_render_mermaid_labels_each_transition_entry_of_a_budget_transition_with_its_condition_or_otherwise(
    project: Path,
) -> None:
    write_workflow(project, "budget_transitions", {"budget.transitions.cost": COST_TRANSITION_LIST})
    assert render_mermaid(load_workflow("budget_transitions", Path())) == (
        BUDGET_TRANSITIONS_NODE_LINES
        + "    budget.cost -.->|spent_cost < 50| approve-more\n"
        + "    budget.cost -.->|otherwise| summary"
    )


def test_render_mermaid_gives_the_box_of_a_budget_an_id_that_no_node_has_and_labels_it_with_the_budget(
    project: Path,
) -> None:
    write_workflow(project, "nodes_named_after_budget")
    assert render_mermaid(load_workflow("nodes_named_after_budget", Path())) == (
        "flowchart TD\n"
        "    budget.cost([budget.cost])\n"
        "    budget.cost -->|pass| budget.cost_\n"
        "    budget.cost -->|fail| END\n"
        "    budget.cost_ -->|pass| END\n"
        "    budget.cost_ -->|fail| END\n"
        '    budget.cost__["budget.cost"]\n'
        "    budget.cost__ -.-> END"
    )


@pytest.mark.parametrize(
    ("overrides", "budget_lines"),
    [
        pytest.param({}, "    test -.->|budget.visits| summary", id="target-string"),
        pytest.param(
            {
                "nodes.test.budget.transitions.visits": [
                    {"when": "test.visits < 5", "to": "summary"},
                    {"to": "END"},
                ]
            },
            "    test -.->|budget.visits: test.visits < 5| summary\n"
            "    test -.->|budget.visits: otherwise| END",
            id="transition-entries",
        ),
    ],
)
def test_render_mermaid_draws_the_budget_transition_of_a_visit_budget_after_the_transition_lines_of_its_node(
    project: Path, overrides: dict[str, object], budget_lines: str
) -> None:
    write_workflow(project, "budget_transitions", overrides)
    assert render_mermaid(load_workflow("budget_transitions", Path())) == (
        f"{BUDGET_TRANSITIONS_LINES_THROUGH_TEST}\n{budget_lines}\n"
        f"{BUDGET_TRANSITIONS_LINES_AFTER_TEST}    budget.cost -.-> approve-more"
    )


def test_render_mermaid_labels_a_list_of_one_transition_entry_otherwise(project: Path) -> None:
    write_workflow(
        project,
        "variables",
        {
            "variables": {"rounds": 1},
            "nodes.check.transitions.pass": [{"to": "END", "set": {"rounds": 0}}],
        },
    )
    assert render_mermaid(load_workflow("variables", Path())) == (
        "flowchart TD\n"
        "    check([check])\n"
        "    check -->|fail| END\n"
        "    check -->|pass: otherwise| END"
    )


@pytest.mark.parametrize(
    ("condition", "comparison"),
    [
        ("implement.visits <= 2", ("implement.visits", "<=", 2.0)),
        ("spent_time > 30m", ("spent_time", ">", 1800.0)),
        ("spent_time >= 90", ("spent_time", ">=", 90.0)),
        ("spent_cost < 0.5", ("spent_cost", "<", 0.5)),
        ("spent_cost < budget.cost", ("spent_cost", "<", "budget.cost")),
        ("implement.visits < max_rounds", ("implement.visits", "<", "max_rounds")),
    ],
)
def test_a_condition_converts_a_literal_and_keeps_a_limit_name_or_a_variable(
    project: Path, condition: str, comparison: tuple[str, str, float | str]
) -> None:
    write_workflow(
        project,
        "routed",
        {"nodes.review.transitions.fail": [{"when": condition, "to": "END"}, {"to": "fix"}]},
    )
    transition = load_workflow("routed", Path())["nodes"]["review"]["transitions"]["fail"]
    first_entry = cast(list[TransitionEntry], transition)[0]
    assert [astuple(loaded) for loaded in first_entry.comparisons] == [comparison]


@pytest.mark.parametrize("variable_name", ["or", "not"])
def test_a_condition_takes_a_variable_named_or_or_not_as_a_threshold(
    project: Path, variable_name: str
) -> None:
    condition = f"spent_cost < 1 and implement.visits < {variable_name}"
    write_workflow(
        project,
        "routed",
        {
            "variables": {variable_name: 3},
            "nodes.review.transitions.fail": [{"when": condition, "to": "END"}, {"to": "fix"}],
        },
    )
    transition = load_workflow("routed", Path())["nodes"]["review"]["transitions"]["fail"]
    first_entry = cast(list[TransitionEntry], transition)[0]
    assert astuple(first_entry.comparisons[1]) == ("implement.visits", "<", variable_name)


def test_a_condition_names_the_visit_count_of_a_node_with_a_hyphen(project: Path) -> None:
    write_workflow(
        project,
        "routed",
        {
            "nodes": {
                "implement": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {
                        "pass": [{"when": "validate-plan.visits < 1", "to": "END"}, {"to": "END"}],
                        "fail": "END",
                    },
                },
                "validate-plan": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "END"},
                },
            }
        },
    )
    transition = load_workflow("routed", Path())["nodes"]["implement"]["transitions"]["pass"]
    first_entry = cast(list[TransitionEntry], transition)[0]
    assert [astuple(comparison) for comparison in first_entry.comparisons] == [
        ("validate-plan.visits", "<", 1)
    ]


@pytest.mark.parametrize(
    ("workflow_name", "overrides", "node_name", "outcome", "targets"),
    [
        pytest.param(
            "routed_review",
            {},
            "review",
            "changes",
            ["implement", "implement", "summary"],
            id="agent-node",
        ),
        pytest.param(
            "routed", {}, "review", "fail", ["END", "implement", "fix"], id="command-node"
        ),
        pytest.param(
            "fan",
            {"nodes.checks.transitions.fail": [{"to": "END"}]},
            "checks",
            "fail",
            ["END"],
            id="map-node",
        ),
        pytest.param(
            "gated",
            {
                "nodes.approve.transitions.accept": [
                    {"when": "approve.visits < 1", "to": "check"},
                    {"to": "END"},
                ]
            },
            "approve",
            "accept",
            ["check", "END"],
            id="gate",
        ),
    ],
)
def test_every_node_kind_loads_a_transition_list(
    project: Path,
    workflow_name: str,
    overrides: dict[str, object],
    node_name: str,
    outcome: str,
    targets: list[str],
) -> None:
    write_workflow(project, workflow_name, overrides)
    transition = load_workflow(workflow_name, Path())["nodes"][node_name]["transitions"][outcome]
    assert [entry.target for entry in cast(list[TransitionEntry], transition)] == targets


def test_map_workflow_renders_fan_out_edges(project: Path) -> None:
    write_workflow(project, "fan")
    assert render_mermaid(load_workflow("fan", Path())) == FAN_MERMAID


def test_a_map_node_loads_the_nodes_of_each_branch_by_first_node(project: Path) -> None:
    write_workflow(project, "branched_review")
    assert load_workflow("branched_review", Path())["nodes"]["review"]["branches"] == {
        "spec-review": ["spec-review", "validate-spec-review"],
        "test-review": ["test-review"],
    }


def test_a_workflow_with_a_visit_budget_on_a_fanned_out_node_loads(project: Path) -> None:
    write_workflow(project, "budgeted_review")
    nodes = load_workflow("budgeted_review", Path())["nodes"]
    assert nodes["review"]["branches"] == {
        "spec-review": ["spec-review", "validate-spec-review"],
        "test-review": ["test-review"],
    }
    assert nodes["validate-spec-review"]["budget"] == {
        "visits": 3,
        "transitions": {"visits": "END"},
    }


@pytest.mark.parametrize(
    "budget_transition",
    [
        pytest.param("END", id="target"),
        pytest.param(
            [{"when": "spent_cost < 1", "to": "spec-review"}, {"to": "END"}], id="list-entry"
        ),
    ],
)
def test_a_condition_names_an_outcome_that_only_a_budget_transition_to_end_gives_the_branch(
    project: Path, budget_transition: object
) -> None:
    write_workflow(
        project,
        "budgeted_review",
        {
            "nodes.validate-spec-review.budget.transitions.visits": budget_transition,
            "nodes.spec-review.outcomes": ["pass", "reject"],
            "nodes.spec-review.transitions": {"pass": "validate-spec-review", "reject": "END"},
            "nodes.test-review.outcomes": ["pass", "reject"],
            "nodes.review.outcomes": [
                {"name": "refused", "any": "fail"},
                {"name": "pass", "all": "pass"},
                {"name": "other"},
            ],
            "nodes.review.transitions": {"refused": "END", "pass": "summary", "other": "END"},
        },
    )
    outcome_entries = load_workflow("budgeted_review", Path())["nodes"]["review"]["outcomes"]
    assert [entry.name for entry in outcome_entries] == ["refused", "pass", "other"]


def test_a_node_that_only_a_budget_transition_reaches_belongs_to_the_branch(project: Path) -> None:
    write_workflow(
        project,
        "budgeted_review",
        {
            "nodes.validate-spec-review.budget.transitions.visits": "summary",
            "nodes.review.transitions.pass": "END",
        },
    )
    assert load_workflow("budgeted_review", Path())["nodes"]["review"]["branches"] == {
        "spec-review": ["spec-review", "validate-spec-review", "summary"],
        "test-review": ["test-review"],
    }


def test_a_branch_of_one_node_with_a_visit_budget_and_without_transitions_loads(
    project: Path,
) -> None:
    write_workflow(project, "budget_on_fanned_out_node")
    nodes = load_workflow("budget_on_fanned_out_node", Path())["nodes"]
    assert nodes["checks"]["branches"] == {"lint": ["lint"], "typecheck": ["typecheck"]}
    assert nodes["lint"]["budget"] == {"visits": 2}


GATED_MERMAID = """\
flowchart TD
    check([check])
    check -->|pass| approve
    check -->|fail| END
    approve{{approve}}
    approve -->|accept| END
    approve -->|reject| check"""


def test_gate_workflow_renders_a_hexagon(project: Path) -> None:
    write_workflow(project, "gated")
    assert render_mermaid(load_workflow("gated", Path())) == GATED_MERMAID


BRANCHED_REVIEW_MERMAID = """\
flowchart TD
    review([review])
    review --> spec-review
    review --> test-review
    review -->|stale| END
    review -->|broken| END
    review -->|pass| END
    review -->|fail| END
    spec-review -->|pass| validate-spec-review
    spec-review -->|fail| END
    spec-review -->|stale| END
    validate-spec-review -->|pass| END
    validate-spec-review -->|fail| spec-review"""


def test_render_mermaid_draws_the_transitions_of_the_nodes_of_a_branch(project: Path) -> None:
    write_workflow(project, "branched_review")
    assert render_mermaid(load_workflow("branched_review", Path())) == BRANCHED_REVIEW_MERMAID


@pytest.mark.parametrize(
    "targets",
    [
        pytest.param(["validate-spec-review", "END"], id="the-last-entry"),
        pytest.param(["END", "validate-spec-review"], id="an-entry-before-the-last"),
    ],
)
def test_an_outcome_with_a_transition_entry_that_targets_end_counts_as_an_outcome_of_the_branch(
    project: Path, targets: list[str]
) -> None:
    conditional_target, last_target = targets
    write_workflow(
        project,
        "branched_review",
        {
            "nodes.spec-review.transitions.stale": [
                {"when": "spent_cost < 1", "to": conditional_target},
                {"to": last_target},
            ]
        },
    )
    nodes = load_workflow("branched_review", Path())["nodes"]
    transition = nodes["spec-review"]["transitions"]["stale"]
    assert [entry.target for entry in cast(list[TransitionEntry], transition)] == targets


TOOL_PERMISSION_AND_SANDBOX_VALUES = {
    "tools": "read",
    "allowed_tools": "Read",
    "sandbox": "read-only",
    "web_search": False,
    "trust": False,
}
# The table of the agents workflow: its label in the message, its override path, and its keys.
AGENTS_WORKFLOW_TABLES: dict[str, tuple[str, dict[str, Any]]] = {
    "[defaults]": (
        "defaults",
        {"harness": "claude", "access": [], "claude": {"model": "opus", "effort": "high"}},
    ),
    **{
        f"[defaults.{harness_name}]": (
            f"defaults.{harness_name}",
            {"model": "opus", "effort": "high"},
        )
        for harness_name in ("claude", "codex", "pi", "copilot", "amp", "antigravity")
    },
    "node 'plan'": (
        "nodes.plan",
        {"agent": "planner", "outcomes": ["done"], "transitions": {"done": "END"}},
    ),
}


@pytest.mark.parametrize("key", TOOL_PERMISSION_AND_SANDBOX_VALUES)
@pytest.mark.parametrize("table_label", AGENTS_WORKFLOW_TABLES)
def test_load_rejects_a_tool_permission_or_sandbox_key_in_defaults_a_harness_table_and_an_agent_node(
    project: Path, table_label: str, key: str
) -> None:
    table_path, table_keys = AGENTS_WORKFLOW_TABLES[table_label]
    table_with_key = {**table_keys, key: TOOL_PERMISSION_AND_SANDBOX_VALUES[key]}
    write_workflow(project, "agents", {table_path: table_with_key})
    with pytest.raises(WorkflowError) as error:
        load_workflow("agents", Path())
    assert str(error.value) == f"agents: {table_label}: unknown key '{key}'"


AGENT_KEYS = ("outcomes", "harness", "model", "effort", "arguments", "resume_arguments")
COMMAND_REFUSED_KEYS = tuple(key for key in AGENT_KEYS if key != "outcomes")
GATE_REFUSED_KEYS = (*COMMAND_REFUSED_KEYS, "budget")
STEER_REFUSED_KEYS = (*AGENT_KEYS, "budget", "transitions", "store", "read", "access")


@pytest.mark.parametrize(
    ("name", "node_name", "kind", "key"),
    [
        *(
            ("command_node_with_agent_keys", "check", "command", key)
            for key in COMMAND_REFUSED_KEYS
        ),
        *(("script_node_with_agent_keys", "check", "command", key) for key in COMMAND_REFUSED_KEYS),
        *(("map_node_with_agent_keys", "checks", "map", key) for key in COMMAND_REFUSED_KEYS),
        *(("gate_node_with_agent_keys", "approve", "gate", key) for key in GATE_REFUSED_KEYS),
        *(
            ("steer_node_with_refused_keys", "ask-human", "steer", key)
            for key in STEER_REFUSED_KEYS
        ),
    ],
)
def test_non_agent_node_rejects_agent_keys(
    project: Path, name: str, node_name: str, kind: str, key: str
) -> None:
    node_keys = {
        "command": COMMAND_REFUSED_KEYS,
        "map": COMMAND_REFUSED_KEYS,
        "gate": GATE_REFUSED_KEYS,
        "steer": STEER_REFUSED_KEYS,
    }[kind]
    write_workflow(
        project, name, {f"nodes.{node_name}.{other}": None for other in node_keys if other != key}
    )
    with pytest.raises(WorkflowError) as error:
        load_workflow(name, Path())
    assert str(error.value) == f"{name}: node '{node_name}': a {kind} node cannot declare '{key}'"


@pytest.mark.parametrize(
    ("name", "node_name", "store", "read"),
    [
        ("store", "design", "brief", None),
        ("store", "plan", "plan", None),
        ("store", "build", None, ["plan", "brief"]),
        ("store", "check", None, ["brief"]),
        ("store_fan", "critique", "critique", None),
        ("store_fan", "audit", None, ["brief", "critique"]),
        ("store_fan", "probe", None, ["brief"]),
        ("command_store", "probe", "result", None),
    ],
)
def test_store_and_read_load_on_agent_and_command_nodes(
    project: Path, name: str, node_name: str, store: str | None, read: list[str] | None
) -> None:
    write_workflow(project, name)
    node_definition = load_workflow(name, Path())["nodes"][node_name]
    assert node_definition.get("store") == store
    assert node_definition.get("read") == read


@pytest.mark.parametrize(
    ("name", "overrides", "stores"),
    [
        pytest.param(
            "store",
            {"nodes.plan.store": "brief", "nodes.build.read": ["brief"]},
            {"design": "brief", "plan": "brief"},
            id="two-nodes-that-are-not-fanned-out",
        ),
        pytest.param(
            "store_fan",
            {
                "nodes.review.map": ["critique", "probe"],
                "nodes.summarize": {
                    "map": ["audit"],
                    "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "END"},
                },
                "nodes.audit": {
                    "agent": "auditor",
                    "outcomes": ["pass", "fail"],
                    "store": "critique",
                },
            },
            {"critique": "critique", "audit": "critique"},
            id="two-nodes-of-two-map-nodes",
        ),
        pytest.param(
            "store_fan",
            {
                "nodes.design.store": "critique",
                "nodes.audit.read": ["critique"],
                "nodes.probe.read": ["critique"],
            },
            {"critique": "critique", "design": "critique"},
            id="a-fanned-out-node-and-a-node-that-is-not-fanned-out",
        ),
        pytest.param(
            "branched_review",
            {
                "nodes.spec-review": {
                    "agent": "spec-review",
                    "outcomes": ["pass", "fail"],
                    "transitions": {"pass": "validate-spec-review", "fail": "END"},
                    "store": "report",
                },
                "nodes.validate-spec-review": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "spec-review"},
                    "store": "report",
                },
                "nodes.review.outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                "nodes.review.transitions": {"pass": "END", "fail": "END"},
            },
            {"spec-review": "report", "validate-spec-review": "report"},
            id="two-nodes-of-one-branch",
        ),
    ],
)
def test_two_nodes_that_no_map_node_runs_in_parallel_load_with_the_same_slot(
    project: Path, name: str, overrides: dict[str, object], stores: dict[str, str]
) -> None:
    write_workflow(project, name, overrides)
    nodes = load_workflow(name, Path())["nodes"]
    assert {node_name: nodes[node_name].get("store") for node_name in stores} == stores


def test_a_workflow_loads_with_shared_settings_that_no_node_uses(project: Path) -> None:
    shared_tables = {
        "missing-agent": {"agent": "ghost"},
        "missing-script": {"script": "ghost"},
        "two-kinds": {"agent": "ghost", "command": "true"},
        "no-kind": {"outcomes": [{"name": "pass", "exit": 0, "feedback": True}]},
        "empty": {},
    }
    write_workflow(project, "minimal_shared_settings", {"shared": shared_tables})
    workflow = load_workflow("minimal_shared_settings", Path())
    assert workflow["nodes"] == {
        "check": {
            "command": "true",
            "outcomes": PASS_AND_FAIL_LOADED_ENTRIES,
            "transitions": {"pass": "END", "fail": "END"},
            "budget": {},
        }
    }
    assert "shared" not in workflow


def test_two_nodes_with_the_same_shared_settings_load_with_each_key_of_the_table(
    project: Path,
) -> None:
    write_script(project, "validate-review.py", "#!/bin/sh\n")
    write_workflow(project, "shared_settings")
    nodes = load_workflow("shared_settings", Path())["nodes"]
    review_settings: dict[str, object] = {
        "arguments": ["--permission-mode", "dontAsk", "--allowedTools", "Bash, Read, Glob, Grep"],
        "read": ["design", "reply"],
        "outcomes": (
            OutcomeEntry("pass", "neutral"),
            OutcomeEntry("fail", "neutral"),
            OutcomeEntry("stale", "neutral"),
        ),
        "access": ["system", "claude", "tree-ro", "git-ro", "github-read"],
        "budget": {},
    }
    validate_review_settings: dict[str, object] = {
        "script": "validate-review.py",
        "script_path": str(project / ".workgraph" / "scripts" / "validate-review.py"),
        "access": ["system", "github-read"],
        "outcomes": PASS_AND_FAIL_LOADED_ENTRIES,
        "budget": {},
    }
    assert nodes["spec-review"] == {
        **review_settings,
        "agent": "spec-review",
        "store": "spec-review",
        "transitions": {"pass": "validate-spec-review", "fail": "END", "stale": "END"},
    }
    assert nodes["test-review"] == {
        **review_settings,
        "agent": "test-review",
        "store": "test-review",
        "transitions": {"pass": "validate-test-review", "fail": "END", "stale": "END"},
    }
    assert nodes["validate-spec-review"] == {
        **validate_review_settings,
        "read": ["design", "spec-review"],
        "transitions": {"pass": "test-review", "fail": "spec-review"},
    }
    assert nodes["validate-test-review"] == {
        **validate_review_settings,
        "read": ["design", "test-review"],
        "transitions": {"pass": "END", "fail": "test-review"},
    }


@pytest.mark.parametrize(
    ("table", "transitions", "expected_outcomes"),
    [
        pytest.param(
            {
                "agent": "planner",
                "harness": "codex",
                "model": "table-model",
                "effort": "table-effort",
                "arguments": ["--fresh"],
                "resume_arguments": ["--resumed"],
                "outcomes": ["done"],
                "access": ["cache"],
                "read": ["result"],
                "store": "result",
            },
            {"done": "END"},
            (OutcomeEntry("done", "neutral"),),
            id="agent-node",
        ),
        pytest.param(
            {
                "command": "false",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "access": ["cache"],
                "read": ["result"],
                "store": "result",
            },
            {"pass": "END", "fail": "END"},
            PASS_AND_FAIL_LOADED_ENTRIES,
            id="command-node",
        ),
    ],
)
def test_a_node_takes_every_key_that_its_shared_settings_hold(
    project: Path,
    table: dict[str, object],
    transitions: dict[str, str],
    expected_outcomes: tuple[OutcomeEntry, ...],
) -> None:
    write_agent(project, "planner", PLANNER_DEFINITION)
    write_workflow(
        project,
        "minimal_shared_settings",
        {"shared.verdict": table, "nodes.check": {"use": "verdict", "transitions": transitions}},
    )
    assert load_workflow("minimal_shared_settings", Path())["nodes"]["check"] == {
        **table,
        "outcomes": expected_outcomes,
        "transitions": transitions,
        "budget": {},
    }


def test_a_key_of_a_node_replaces_the_whole_value_of_the_same_key_of_its_shared_settings(
    project: Path,
) -> None:
    table = {
        "agent": "planner",
        "harness": "codex",
        "model": "table-model",
        "effort": "table-effort",
        "arguments": ["--table-fresh"],
        "resume_arguments": ["--table-resumed"],
        "outcomes": ["done"],
        "access": ["table-cache"],
        "read": ["a"],
        "store": "a",
    }
    node: dict[str, object] = {
        "agent": "builder",
        "harness": "pi",
        "model": "node-model",
        "effort": "node-effort",
        "arguments": ["--node-fresh"],
        "resume_arguments": ["--node-resumed"],
        "outcomes": ["built"],
        "access": ["node-cache"],
        "read": ["b"],
        "store": "b",
        "transitions": {"built": "END"},
    }
    write_workflow(
        project,
        "minimal_shared_settings",
        {"shared.verdict": table, "nodes.check": {"use": "verdict", **node}},
    )
    assert load_workflow("minimal_shared_settings", Path())["nodes"]["check"] == {
        **node,
        "outcomes": (OutcomeEntry("built", "neutral"),),
        "budget": {},
    }


BOTH_SHARED_LISTS = {"arguments": ["--shared"], "resume_arguments": ["--shared-resumed"]}


@pytest.mark.parametrize(
    ("node_lists", "shared_lists", "expected_lists"),
    [
        pytest.param(
            {"arguments": ["--node"]},
            BOTH_SHARED_LISTS,
            {"arguments": ["--node"]},
            id="node-arguments",
        ),
        pytest.param(
            {"arguments": []},
            BOTH_SHARED_LISTS,
            {"arguments": []},
            id="empty-node-arguments",
        ),
        pytest.param(
            {},
            {"arguments": ["--shared"]},
            {"arguments": ["--shared"]},
            id="shared-arguments-alone",
        ),
        pytest.param({}, BOTH_SHARED_LISTS, BOTH_SHARED_LISTS, id="both-shared-lists"),
        pytest.param(
            {"resume_arguments": ["--node-resumed"]},
            BOTH_SHARED_LISTS,
            {"arguments": ["--shared"], "resume_arguments": ["--node-resumed"]},
            id="node-resume-arguments",
        ),
        pytest.param(
            {"arguments": ["--node"], "resume_arguments": ["--node-resumed"]},
            BOTH_SHARED_LISTS,
            {"arguments": ["--node"], "resume_arguments": ["--node-resumed"]},
            id="both-node-lists",
        ),
    ],
)
def test_a_node_takes_the_argument_lists_of_its_shared_settings_that_its_own_lists_do_not_replace(
    project: Path,
    node_lists: dict[str, list[str]],
    shared_lists: dict[str, list[str]],
    expected_lists: dict[str, list[str]],
) -> None:
    harness_table = {
        "model": "opus",
        "effort": "high",
        "arguments": ["--harness"],
        "resume_arguments": ["--harness-resumed"],
    }
    node = {"use": "verdict", "agent": "planner", "transitions": {"pass": "END", "fail": "END"}}
    write_workflow(
        project,
        "minimal_shared_settings",
        {
            "defaults.claude": harness_table,
            "shared.verdict": {"outcomes": ["pass", "fail"], **shared_lists},
            "nodes.check": {**node, **node_lists},
        },
    )
    node_definition = load_workflow("minimal_shared_settings", Path())["nodes"]["check"]
    assert {
        key: value
        for key, value in node_definition.items()
        if key in ("arguments", "resume_arguments")
    } == expected_lists


@pytest.mark.parametrize(
    ("table_outcomes", "node", "expected_outcomes"),
    [
        pytest.param(
            ["pass", "fail"],
            {"agent": "planner"},
            (OutcomeEntry("pass", "neutral"), OutcomeEntry("fail", "neutral")),
            id="string-entries-for-an-agent-node",
        ),
        pytest.param(
            PASS_AND_FAIL_OUTCOME_ENTRIES,
            {"command": "true"},
            PASS_AND_FAIL_LOADED_ENTRIES,
            id="entries-with-exit-for-a-command-node",
        ),
    ],
)
def test_shared_settings_without_a_kind_give_their_outcomes_to_an_agent_node_and_to_a_command_node(
    project: Path,
    table_outcomes: list[object],
    node: dict[str, str],
    expected_outcomes: tuple[OutcomeEntry, ...],
) -> None:
    write_workflow(
        project,
        "minimal_shared_settings",
        {
            "shared.verdict": {"outcomes": table_outcomes},
            "nodes.check": {
                "use": "verdict",
                **node,
                "transitions": {"pass": "END", "fail": "END"},
            },
        },
    )
    nodes = load_workflow("minimal_shared_settings", Path())["nodes"]
    assert nodes["check"]["outcomes"] == expected_outcomes


def test_access_loads_empty_or_with_a_repeated_name_on_command_and_agent_nodes_and_in_defaults(
    project: Path,
) -> None:
    write_workflow(project, "accessing")
    workflow = load_workflow("accessing", Path())
    assert workflow["defaults"]["access"] == ["cache", "cache", "data"]
    nodes = workflow["nodes"]
    assert nodes["plan"]["access"] == ["source", "scratch"]
    assert nodes["empty_access"]["access"] == []
    assert nodes["repeated_access"]["access"] == ["source", "source"]
    assert nodes["no_access"].get("access") is None


@pytest.mark.parametrize(
    ("node_access", "defaults_access", "expected_access"),
    [
        pytest.param(
            ["source", "scratch"], ["cache"], ["source", "scratch"], id="node-over-defaults"
        ),
        pytest.param(None, ["cache", "data"], ["cache", "data"], id="defaults-without-node-value"),
        pytest.param(None, None, [], id="neither-set"),
        pytest.param(
            ["scratch", "source", "scratch", "data", "source"],
            None,
            ["scratch", "source", "data"],
            id="repeated-node-name-once-in-first-order",
        ),
        pytest.param(
            None, ["data", "cache", "data"], ["data", "cache"], id="repeated-defaults-name-once"
        ),
        pytest.param([], ["cache", "data"], [], id="empty-node-list-replaces-defaults"),
    ],
)
def test_resolve_access_takes_the_node_value_over_the_defaults_and_lists_each_name_once(
    node_access: list[str] | None,
    defaults_access: list[str] | None,
    expected_access: list[str],
) -> None:
    node_definition = NodeDefinition(command="true", transitions={}, budget={}, outcomes=())
    if node_access is not None:
        node_definition["access"] = node_access
    assert (
        resolve_access(
            node_definition, {} if defaults_access is None else {"access": defaults_access}
        )
        == expected_access
    )


@pytest.mark.parametrize(
    ("node_settings", "defaults", "expected_settings"),
    [
        pytest.param(
            {"harness": "claude", "model": "node-model", "effort": "node-effort"},
            {
                "harness": "claude",
                "claude": {"model": "table-model", "effort": "table-effort"},
            },
            {
                "harness": "claude",
                "model": "node-model",
                "effort": "node-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="node-values",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "claude": {"model": "table-model", "effort": "table-effort"},
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "table-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="harness-table-values",
        ),
        pytest.param(
            {"model": "node-model"},
            {
                "harness": "claude",
                "claude": {"model": "table-model", "effort": "table-effort"},
            },
            {
                "harness": "claude",
                "model": "node-model",
                "effort": "table-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="node-model-takes-the-effort-of-the-harness-table",
        ),
        pytest.param(
            {"harness": "codex"},
            {
                "harness": "claude",
                "claude": {"model": "claude-table-model", "effort": "claude-table-effort"},
                "codex": {"model": "codex-table-model", "effort": "codex-table-effort"},
            },
            {
                "harness": "codex",
                "model": "codex-table-model",
                "effort": "codex-table-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="node-harness-selects-its-harness-table",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "codex": {"model": "codex-table-model", "effort": "codex-table-effort"},
            },
            {
                "harness": "claude",
                "model": None,
                "effort": None,
                "arguments": [],
                "resume_arguments": [],
            },
            id="harness-table-of-another-harness-does-not-apply",
        ),
        pytest.param(
            {"harness": "access"},
            {
                "harness": "claude",
                "access": ["cache"],
                "claude": {"model": "table-model", "effort": "table-effort"},
            },
            {
                "harness": "access",
                "model": None,
                "effort": None,
                "arguments": [],
                "resume_arguments": [],
            },
            id="unsupported-harness-resolves-no-harness-table",
        ),
    ],
)
def test_resolve_agent_settings_takes_each_key_from_the_node_else_from_the_harness_table_of_its_harness(
    node_settings: Any, defaults: Any, expected_settings: dict[str, Any]
) -> None:
    node_definition = NodeDefinition(
        agent="planner",
        outcomes=(OutcomeEntry("done", "neutral"),),
        transitions={},
        budget={},
    )
    node_definition.update(node_settings)
    assert resolve_agent_settings(node_definition, defaults) == expected_settings


@pytest.mark.parametrize(
    ("node_settings", "defaults", "expected_settings"),
    [
        pytest.param(
            {
                "arguments": ["--node-first", "node-value"],
                "model": "node-model",
                "effort": "node-effort",
            },
            {
                "harness": "claude",
                "claude": {
                    "model": "table-model",
                    "effort": "table-effort",
                    "arguments": ["--table-first", "table-value"],
                },
            },
            {
                "harness": "claude",
                "model": "node-model",
                "effort": "node-effort",
                "arguments": ["--node-first", "node-value"],
                "resume_arguments": ["--node-first", "node-value"],
            },
            id="node-list",
        ),
        pytest.param(
            {"arguments": []},
            {
                "harness": "claude",
                "claude": {
                    "model": "table-model",
                    "effort": "table-effort",
                    "arguments": ["--table-first", "table-value"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "table-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="empty-node-list",
        ),
        pytest.param(
            {"resume_arguments": ["--node-resume"], "model": "node-model"},
            {
                "harness": "claude",
                "claude": {
                    "effort": "table-effort",
                    "arguments": ["--table-first", "table-value"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "node-model",
                "effort": "table-effort",
                "arguments": ["--table-first", "table-value"],
                "resume_arguments": ["--node-resume"],
            },
            id="node-resume-list-alone",
        ),
        pytest.param(
            {
                "arguments": ["--node-fresh"],
                "resume_arguments": ["--node-resume"],
                "effort": "node-effort",
            },
            {
                "harness": "claude",
                "claude": {
                    "model": "table-model",
                    "effort": "table-effort",
                    "arguments": ["--table-fresh"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "node-effort",
                "arguments": ["--node-fresh"],
                "resume_arguments": ["--node-resume"],
            },
            id="node-resume-list",
        ),
        pytest.param(
            {"arguments": ["--node-fresh"]},
            {
                "harness": "claude",
                "claude": {
                    "arguments": ["--table-fresh"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": None,
                "effort": None,
                "arguments": ["--node-fresh"],
                "resume_arguments": ["--node-fresh"],
            },
            id="node-fresh-list-over-harness-table-resume-list",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "claude": {
                    "model": "table-model",
                    "effort": "table-effort",
                    "arguments": ["--table-fresh"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "table-effort",
                "arguments": ["--table-fresh"],
                "resume_arguments": ["--table-resume"],
            },
            id="harness-table-resume-list",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "claude": {"model": "table-model", "arguments": ["--table-fresh"]},
                "codex": {
                    "model": "codex-table-model",
                    "effort": "codex-table-effort",
                    "arguments": ["--codex-fresh"],
                    "resume_arguments": ["--codex-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": None,
                "arguments": ["--table-fresh"],
                "resume_arguments": ["--table-fresh"],
            },
            id="harness-table-fresh-list",
        ),
        pytest.param(
            {
                "arguments": ["--node-fresh"],
                "resume_arguments": [],
                "effort": "node-effort",
            },
            {
                "harness": "claude",
                "claude": {
                    "model": "table-model",
                    "arguments": ["--table-fresh"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "node-effort",
                "arguments": ["--node-fresh"],
                "resume_arguments": [],
            },
            id="empty-node-resume-list",
        ),
        pytest.param(
            {"arguments": []},
            {
                "harness": "claude",
                "claude": {
                    "arguments": ["--table-fresh"],
                    "resume_arguments": ["--table-resume"],
                },
            },
            {
                "harness": "claude",
                "model": None,
                "effort": None,
                "arguments": [],
                "resume_arguments": [],
            },
            id="empty-node-fresh-list-over-harness-table-resume-list",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "claude": {
                    "effort": "table-effort",
                    "arguments": ["--table-fresh"],
                    "resume_arguments": [],
                },
            },
            {
                "harness": "claude",
                "model": None,
                "effort": "table-effort",
                "arguments": ["--table-fresh"],
                "resume_arguments": [],
            },
            id="empty-harness-table-resume-list",
        ),
        pytest.param(
            {},
            {
                "harness": "claude",
                "claude": {"model": "table-model", "effort": "table-effort"},
                "codex": {
                    "model": "codex-table-model",
                    "effort": "codex-table-effort",
                    "arguments": ["--codex-fresh"],
                    "resume_arguments": ["--codex-resume"],
                },
            },
            {
                "harness": "claude",
                "model": "table-model",
                "effort": "table-effort",
                "arguments": [],
                "resume_arguments": [],
            },
            id="no-list",
        ),
    ],
)
def test_resolve_agent_settings_takes_the_fresh_and_the_resume_argument_list_from_the_first_list_that_is_set(
    node_settings: Any, defaults: Any, expected_settings: dict[str, Any]
) -> None:
    node_definition = NodeDefinition(
        agent="planner",
        outcomes=(OutcomeEntry("done", "neutral"),),
        transitions={},
        budget={},
    )
    node_definition.update(node_settings)
    assert resolve_agent_settings(node_definition, defaults) == expected_settings


START_DECLARED_SECOND_MERMAID = """\
flowchart TD
    second([second])
    first -->|pass| END
    first -->|fail| END
    second -->|pass| END
    second -->|fail| END"""


def test_start_node_is_marked_even_when_declared_second(
    project: Path,
) -> None:
    write_workflow(project, "start_declared_second")
    assert (
        render_mermaid(load_workflow("start_declared_second", Path()))
        == START_DECLARED_SECOND_MERMAID
    )


def test_list_levels_returns_the_target_the_invocation_and_the_home_level(
    tmp_path: Path, project: Path, home: Path
) -> None:
    assert list_levels(tmp_path / "target") == [
        ("target", tmp_path / "target" / ".workgraph"),
        ("invocation", project / ".workgraph"),
        ("home", home / ".workgraph"),
    ]


def test_list_levels_counts_the_current_directory_once_without_a_target_directory(
    project: Path, home: Path
) -> None:
    assert list_levels(Path(".")) == [
        ("target", project / ".workgraph"),
        ("home", home / ".workgraph"),
    ]


def test_list_levels_counts_the_home_directory_once_when_it_is_the_current_directory(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(home)
    assert list_levels(tmp_path / "target") == [
        ("target", tmp_path / "target" / ".workgraph"),
        ("invocation", home / ".workgraph"),
    ]


def test_list_levels_counts_a_symlink_of_the_current_directory_once(
    tmp_path: Path, project: Path, home: Path
) -> None:
    link = tmp_path / "link"
    link.symlink_to(project)
    assert list_levels(link) == [
        ("target", link / ".workgraph"),
        ("home", home / ".workgraph"),
    ]


def test_project_workflow_shadows_global(project: Path, home: Path) -> None:
    write_workflow(project, "minimal")
    write_workflow(home, "spin", workflow_name="minimal")
    assert load_workflow("minimal", Path())["start"] == "check"


def test_a_script_node_loads_with_the_path_of_its_script(project: Path) -> None:
    write_script(project, "probe.sh", "#!/bin/sh\n")
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "script": "probe.sh",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "check"},
            }
        },
    )
    node_definition = load_workflow("minimal", Path())["nodes"]["check"]
    assert node_definition == {
        "script": "probe.sh",
        "script_path": str(project / ".workgraph" / "scripts" / "probe.sh"),
        "budget": {},
        "transitions": {"pass": "END", "fail": "check"},
        "outcomes": PASS_AND_FAIL_LOADED_ENTRIES,
    }
    assert find_node_kind(node_definition) == "command"


def test_a_fanned_out_script_node_loads_with_the_path_of_its_script(project: Path) -> None:
    write_script(project, "probe.sh", "#!/bin/sh\n")
    write_workflow(
        project,
        "fan",
        {"nodes.lint": {"script": "probe.sh", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES}},
    )
    node_definition = load_workflow("fan", Path())["nodes"]["lint"]
    assert node_definition["script_path"] == str(project / ".workgraph" / "scripts" / "probe.sh")


@pytest.mark.parametrize(
    ("levels_with_script", "level_of_found_script"),
    [
        (("target", "invocation"), "target"),
        (("invocation", "home"), "invocation"),
        (("home",), "home"),
    ],
)
def test_script_lookup_takes_the_strongest_level_that_holds_it(
    tmp_path: Path,
    project: Path,
    home: Path,
    levels_with_script: tuple[str, ...],
    level_of_found_script: str,
) -> None:
    target_directory = tmp_path / "target"
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "script": "check.sh",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
    )
    base_directories = map_levels_to_base_directories(target_directory, project, home)
    for level in levels_with_script:
        write_script(base_directories[level], "check.sh", "#!/bin/sh\n")
    expected = base_directories[level_of_found_script] / ".workgraph" / "scripts" / "check.sh"
    node_definition = load_workflow("minimal", target_directory)["nodes"]["check"]
    assert node_definition["script_path"] == str(expected)


@pytest.mark.parametrize(
    "description",
    ["Builds the project.", "", "Builds the project.\nRuns the checks.\n"],
    ids=["one-line", "empty", "multi-line"],
)
def test_workflow_description_loads(project: Path, description: str) -> None:
    write_workflow(project, "described", {"description": description})
    assert load_workflow("described", Path())["description"] == description


def test_workflow_without_description_loads_without_one(project: Path) -> None:
    write_workflow(project, "minimal")
    assert "description" not in load_workflow("minimal", Path())


@pytest.mark.parametrize("description", [3, True, ["text"], {"text": "text"}])
def test_non_string_description_is_an_error(project: Path, description: object) -> None:
    write_workflow(project, "described", {"description": description})
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow("described", Path())
    assert str(excinfo.value) == "described: 'description' must be a string"


@pytest.mark.parametrize("level", ["target", "home"], ids=["target-level", "home-level"])
def test_load_workflow_returns_the_absolute_path_of_the_workflow_file(
    project: Path, home: Path, level: str
) -> None:
    base_directory = {"target": project, "home": home}[level]
    write_workflow(base_directory, "minimal")
    workflow = load_workflow("minimal", Path())
    assert workflow["path"] == str(base_directory / ".workgraph" / "workflows" / "minimal.toml")


def test_workflow_is_not_searched_in_parent_directories(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_workflow(project, "minimal")
    subdirectory = project / "src" / "deep"
    subdirectory.mkdir(parents=True)
    monkeypatch.chdir(subdirectory)
    with pytest.raises(WorkflowError) as error:
        load_workflow("minimal", Path())
    assert str(error.value) == (
        f"workflow 'minimal' not found in a .workgraph/workflows directory {LEVELS_MESSAGE}"
    )


def test_unknown_workflow_is_an_error(project: Path) -> None:
    with pytest.raises(WorkflowError) as error:
        load_workflow("ghost", Path())
    assert str(error.value) == (
        f"workflow 'ghost' not found in a .workgraph/workflows directory {LEVELS_MESSAGE}"
    )


def build_workflow_path(base_directory: Path, workflow_name: str) -> Path:
    """Return the real path of a workflow file under .workgraph/workflows of the base directory."""
    return (base_directory / ".workgraph" / "workflows" / f"{workflow_name}.toml").resolve()


def test_list_workflows_lists_nothing_when_no_level_holds_a_workflow(
    project: Path, home: Path
) -> None:
    assert list_workflows(Path()) == []


def list_labels_by_name() -> dict[str, str]:
    """Return the label of each listed workflow, keyed by its name, in listing order."""
    return {
        listed_workflow.name: listed_workflow.label for listed_workflow in list_workflows(Path())
    }


def test_list_workflows_names_the_target_and_home_labels(project: Path, home: Path) -> None:
    write_workflow(project, "minimal", workflow_name="zeta")
    write_workflow(home, "minimal", workflow_name="alpha")
    assert list(list_labels_by_name().items()) == [("alpha", "home"), ("zeta", "target")]


def test_list_workflows_describes_the_file_run_uses(project: Path, home: Path) -> None:
    write_workflow(project, "described", {"description": "project"}, workflow_name="wg")
    write_workflow(home, "described", {"description": "home"}, workflow_name="wg")
    assert [astuple(listed_workflow) for listed_workflow in list_workflows(Path())] == [
        ("wg", "target", build_workflow_path(project, "wg"), "project", None)
    ]


def test_list_workflows_without_description_has_neither_description_nor_error(
    project: Path, home: Path
) -> None:
    write_workflow(project, "minimal")
    assert astuple(list_workflows(Path())[0]) == (
        "minimal",
        "target",
        build_workflow_path(project, "minimal"),
        None,
        None,
    )


def test_list_workflows_reports_invalid_toml(project: Path, home: Path) -> None:
    write_workflow_text(project, "build", "start = \n")
    assert [astuple(listed_workflow) for listed_workflow in list_workflows(Path())] == [
        (
            "build",
            "target",
            build_workflow_path(project, "build"),
            None,
            "build: invalid TOML: Invalid value (at line 1, column 9)",
        )
    ]


def test_list_workflows_reports_a_failed_validation_rule(project: Path, home: Path) -> None:
    write_workflow(project, "minimal", {"start": None})
    assert astuple(list_workflows(Path())[0]) == (
        "minimal",
        "target",
        build_workflow_path(project, "minimal"),
        None,
        "minimal: missing top-level 'start'",
    )


def test_list_workflows_ignores_directories_other_extensions_and_a_bare_extension(
    project: Path, home: Path
) -> None:
    write_workflow(project, "minimal")
    minimal_toml = (WORKFLOW_CONFIGS_DIR / "minimal.toml").read_text()
    workflows_directory = project / ".workgraph" / "workflows"
    (workflows_directory / "nested").mkdir()
    (workflows_directory / "nested" / "inner.toml").write_text(minimal_toml)
    (workflows_directory / "folder.toml").mkdir()
    (workflows_directory / "notes.txt").write_text(minimal_toml)
    (workflows_directory / ".toml").write_text(minimal_toml)
    assert list(list_labels_by_name()) == ["minimal"]


def test_variables_load_as_numbers_and_durations_in_seconds(project: Path) -> None:
    write_workflow(
        project,
        "variables",
        {"variables": {"max_rounds": 3, "review_time": "1h", "zero": 0, "ratio": 0.5}},
    )
    assert load_workflow("variables", Path())["variables"] == {
        "max_rounds": 3.0,
        "review_time": 3600.0,
        "zero": 0.0,
        "ratio": 0.5,
    }


def test_loaded_workflow_holds_empty_optional_tables(project: Path) -> None:
    write_workflow(project, "fan")
    workflow = load_workflow("fan", Path())
    assert workflow["defaults"] == {}
    assert workflow["budget"] == {}
    assert workflow["variables"] == {}
    assert workflow["nodes"]["lint"] == {
        "command": "true",
        "budget": {},
        "transitions": {},
        "outcomes": PASS_AND_FAIL_LOADED_ENTRIES,
    }


def test_budget_limits_load_as_seconds(project: Path) -> None:
    write_workflow(project, "budgeted", {"budget.cost": None})
    assert load_workflow("budgeted", Path())["budget"] == {"time_soft": 1800.0, "time_hard": 2700.0}


@pytest.mark.parametrize(
    ("overrides", "expected_budget"),
    [
        pytest.param(
            None, {"time_soft": 1800.0, "time_hard": 2700.0, "cost": 5.0}, id="with-time-limits"
        ),
        pytest.param(
            {"budget.time_soft": None, "budget.time_hard": None, "budget.cost": 0.5},
            {"cost": 0.5},
            id="without-time-limits",
        ),
    ],
)
def test_cost_limit_loads_as_usd_with_or_without_time_limits(
    project: Path, overrides: dict[str, object] | None, expected_budget: dict[str, float]
) -> None:
    write_workflow(project, "budgeted", overrides)
    assert load_workflow("budgeted", Path())["budget"] == expected_budget


def test_one_budget_limit_loads_alone(project: Path) -> None:
    write_workflow(
        project,
        "budgeted",
        {"budget.time_soft": None, "budget.time_hard": "1h", "budget.cost": None},
    )
    assert load_workflow("budgeted", Path())["budget"] == {"time_hard": 3600.0}


def test_a_time_limit_in_days_loads_as_seconds(project: Path) -> None:
    write_workflow(
        project,
        "budgeted",
        {"budget.time_soft": "1d", "budget.time_hard": None, "budget.cost": None},
    )
    assert load_workflow("budgeted", Path())["budget"] == {"time_soft": 86400.0}


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (90, 90.0),
        (1.5, 1.5),
        ("90", 90.0),
        ("90s", 90.0),
        ("1.5m", 90.0),
        ("2h", 7200.0),
        ("1d", 86400.0),
        ("1.5d", 129600.0),
        ("30d", 2592000.0),
    ],
)
def test_parse_duration_accepts_seconds_and_units(value: object, seconds: float) -> None:
    assert parse_duration(value) == seconds


FORM_REASON = "expected seconds or a number with unit s, m, h, or d"


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("30x", FORM_REASON),
        ("", FORM_REASON),
        ("-5", FORM_REASON),
        ("m", FORM_REASON),
        (True, FORM_REASON),
        (None, FORM_REASON),
        (0, "must be positive"),
        ("0s", "must be positive"),
        (-1, "must be positive"),
        (float("nan"), "must be finite"),
        (math.inf, "must be finite"),
        pytest.param("9" * 400, "must be finite", id="digit-string-overflow"),
        pytest.param(10**400, "must be finite", id="integer-overflow"),
        pytest.param(-(10**400), "must be positive", id="negative-integer-overflow"),
        ("inf", FORM_REASON),
    ],
)
def test_parse_duration_rejects_other_input(value: object, reason: str) -> None:
    with pytest.raises(ValueError) as error:
        parse_duration(value)
    assert str(error.value) == f"invalid duration {value!r}: {reason}"


@pytest.mark.parametrize(
    ("value_name", "table_and_key"),
    [
        ("validate-plan.visits", ("visits", "validate-plan")),
        ("test.budget.visits", ("visit_budgets", "test")),
        ("budget.visits", ("visits", "budget")),
        ("budget.cost", ("budget", "cost")),
        ("max_rounds", ("variables", "max_rounds")),
        ("spent_time", (None, "spent_time")),
        ("spent_cost", (None, "spent_cost")),
    ],
)
def test_split_value_name_returns_the_run_state_table_of_the_name_and_its_key_there(
    value_name: str, table_and_key: tuple[str | None, str]
) -> None:
    assert split_value_name(value_name) == table_and_key


@pytest.mark.parametrize(
    ("operation", "name", "amount", "parsed_amount"),
    [
        ("add", "budget.cost", "10", 10.0),
        ("add", "budget.cost", 1, 1.0),
        ("set", "check.visits", "0", 0),
        ("set", "check.visits", 2, 2),
        ("add", "budget.time_soft", "30m", 1800.0),
        ("sub", "max_rounds", "30m", 1800.0),
        ("sub", "max_rounds", 1, 1.0),
        ("add", "check.budget.visits", "2", 2),
        ("set", "lint.visits", "0", 0),
    ],
)
def test_parse_value_change_returns_the_amount_in_visits_usd_or_seconds(
    project: Path, operation: str, name: str, amount: object, parsed_amount: float
) -> None:
    write_workflow(project, "value_names")
    value_change = parse_value_change(load_workflow("value_names", Path()), operation, name, amount)
    assert astuple(value_change) == (operation, name, parsed_amount)


@pytest.mark.parametrize(
    ("overrides", "name", "message"),
    [
        (None, "ghost.visits", "the workflow declares no node 'ghost'"),
        (
            None,
            "lint.budget.visits",
            "the workflow declares no visit budget 'lint.budget.visits'",
        ),
        (None, "budget.time_hard", "the workflow declares no limit 'budget.time_hard'"),
        ({"budget.cost": None}, "budget.cost", "the workflow declares no limit 'budget.cost'"),
        (None, "budget.tokens", "the workflow declares no limit 'budget.tokens'"),
        (None, "missing", "the workflow declares no variable 'missing'"),
        (None, "foo.bar", "unknown name 'foo.bar'"),
    ],
)
def test_parse_value_change_refuses_a_name_that_the_workflow_does_not_declare(
    project: Path, overrides: dict[str, object] | None, name: str, message: str
) -> None:
    write_workflow(project, "value_names", overrides)
    workflow = load_workflow("value_names", Path())
    with pytest.raises(ValueError) as error:
        parse_value_change(workflow, "add", name, 1)
    assert str(error.value) == message


VISIT_COUNT_REASON = "expected a whole number of at least 0"


@pytest.mark.parametrize(
    ("name", "amount", "message"),
    [
        ("check.visits", 1.5, f"invalid visit count 1.5: {VISIT_COUNT_REASON}"),
        ("check.visits", "1.5", f"invalid visit count '1.5': {VISIT_COUNT_REASON}"),
        ("check.visits", -1, f"invalid visit count -1: {VISIT_COUNT_REASON}"),
        ("check.budget.visits", 1.5, f"invalid visit count 1.5: {VISIT_COUNT_REASON}"),
        ("check.visits", True, f"invalid visit count True: {VISIT_COUNT_REASON}"),
        pytest.param(
            "check.visits",
            10**400,
            "invalid visit count 1" + "0" * 400 + ": must be finite",
            id="visit-count-overflow",
        ),
        ("budget.cost", "1h", "invalid cost '1h': expected a USD number of at least 0"),
        ("budget.cost", -0.5, "invalid cost -0.5: expected a USD number of at least 0"),
        ("budget.cost", math.inf, "invalid cost inf: must be finite"),
        ("budget.time_soft", "1x", f"invalid duration '1x': {FORM_REASON}"),
        ("max_rounds", -1, "invalid duration -1: must not be negative"),
        ("max_rounds", True, f"invalid duration True: {FORM_REASON}"),
    ],
)
def test_parse_value_change_refuses_an_amount_of_the_wrong_kind(
    project: Path, name: str, amount: object, message: str
) -> None:
    write_workflow(project, "value_names")
    workflow = load_workflow("value_names", Path())
    with pytest.raises(ValueError) as error:
        parse_value_change(workflow, "set", name, amount)
    assert str(error.value) == message


SLOT_SHAPE = "a non-empty string of ASCII letters, digits, '_', and '-'"
ACCESS_SHAPE = "a list of non-empty strings of ASCII letters, digits, '_', and '-'"
SLOT_LIST_SHAPE = (
    "a non-empty list of distinct non-empty strings of ASCII letters, digits, '_', and '-'"
)

EXACTLY_ONE_KIND_MESSAGE = (
    "declare exactly one of 'agent', 'command', 'script', 'map', 'gate', or 'steer'"
)
PASS_AND_FAIL_TO_END = {"pass": "END", "fail": "END"}
RESOLVE_MESSAGE = "'resolve': declare 'outcomes' with the conditions 'any' and 'all'"
CONDITION_VALUE_SHAPE = "a non-empty string or a non-empty list of non-empty strings"
MISSING_SCRIPT_MESSAGE = (
    f"'script': script 'ghost' not found in .workgraph/scripts {LEVELS_MESSAGE}"
)
CLAUDE_TABLE = {"model": "opus", "effort": "high"}
PLAN_NODE = {"agent": "planner", "outcomes": ["done"], "transitions": {"done": "END"}}
VALUES_THAT_ARE_NOT_A_LIST_OF_STRINGS = ("--x", ["--x", 1], [["--x"]])
VARIABLE_NAME_SHAPE = (
    "a non-empty string of ASCII letters, digits, and '_' that does not start with a digit"
)

INVALID_WORKFLOWS = [
    pytest.param(
        "steer",
        {"nodes.ask-human.steer": ""},
        "node 'ask-human': 'steer' must be a non-empty string",
        id="empty-steer",
    ),
    pytest.param(
        "steer",
        {"nodes.ask-human": {"gate": "Ship?", "steer": "Fix it, then resume."}},
        f"node 'ask-human': {EXACTLY_ONE_KIND_MESSAGE}",
        id="gate-and-steer",
    ),
    pytest.param(
        "steer",
        {"start": "ask-human"},
        "start node 'ask-human' is a steer node",
        id="steer-start-node",
    ),
    pytest.param(
        "steer",
        {
            "nodes.first": {
                "map": ["ask-human"],
                "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "check"},
            }
        },
        "node 'first': fanned-out node 'ask-human' is a steer node",
        id="fanned-out-steer-node",
    ),
    pytest.param(
        "steer_soft_limit",
        {"budget.transitions.time_soft": "ask-human"},
        "[budget.transitions]: 'time_soft': a budget transition cannot target steer node"
        " 'ask-human'",
        id="budget-transition-to-a-steer-node",
    ),
    pytest.param(
        "steer_soft_limit",
        {"budget.transitions.time_soft": [{"to": "ask-human"}]},
        "[budget.transitions]: 'time_soft': transition entry 1: a budget transition cannot"
        " target steer node 'ask-human'",
        id="budget-transition-entry-to-a-steer-node",
    ),
    pytest.param(
        "steer_soft_limit",
        {"nodes.slow.budget.transitions.visits": "ask-human"},
        "node 'slow': 'budget.transitions.visits': a budget transition cannot target steer node"
        " 'ask-human'",
        id="visit-budget-transition-to-a-steer-node",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": 1700},
        "[budget]: time_hard is below time_soft",
        id="hard-below-soft",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": 0},
        "[budget]: time_hard: invalid duration 0: must be positive",
        id="non-positive-limit",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_soft": "30x"},
        f"[budget]: time_soft: invalid duration '30x': {FORM_REASON}",
        id="unparsable-limit",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_soft": True},
        f"[budget]: time_soft: invalid duration True: {FORM_REASON}",
        id="boolean-limit",
    ),
    pytest.param(
        "unknown_budget_key", None, "[budget]: unknown key 'tokens'", id="unknown-budget-key"
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": 0},
        "[budget]: cost: invalid cost 0: expected a positive USD number",
        id="zero-cost",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": -1.5},
        "[budget]: cost: invalid cost -1.5: expected a positive USD number",
        id="negative-cost",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": "5 USD"},
        "[budget]: cost: invalid cost '5 USD': expected a positive USD number",
        id="cost-not-a-number",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": True},
        "[budget]: cost: invalid cost True: expected a positive USD number",
        id="cost-bool",
    ),
    *(
        pytest.param(
            "budgeted",
            {"budget.cost": cost},
            f"[budget]: cost: invalid cost {cost_text}: {reason}",
            id=f"cost-{case_name}",
        )
        for case_name, cost, cost_text, reason in (
            ("nan", tomlkit.value("nan"), "nan", "expected a positive USD number"),
            (
                "negative-overflow",
                -(10**400),
                "-1" + "0" * 400,
                "expected a positive USD number",
            ),
            ("zero-string", "0", "'0'", "expected a positive USD number"),
            ("negative-string", "-1", "'-1'", "expected a positive USD number"),
            ("word-string", "abc", "'abc'", "expected a positive USD number"),
            ("infinity", tomlkit.value("inf"), "inf", "must be finite"),
            ("infinity-string", "inf", "'inf'", "must be finite"),
            ("overflow-string", "1e400", "'1e400'", "must be finite"),
            ("integer-overflow", 10**400, "1" + "0" * 400, "must be finite"),
        )
    ),
    pytest.param("budgeted", {"budget": 5}, "[budget] must be a table", id="budget-not-a-table"),
    pytest.param(
        "budgeted",
        {"budget.time_soft": tomlkit.value("nan")},
        "[budget]: time_soft: invalid duration nan: must be finite",
        id="time-soft-nan",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_soft": tomlkit.value("inf")},
        "[budget]: time_soft: invalid duration inf: must be finite",
        id="time-soft-inf",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_soft": tomlkit.value('"inf"')},
        f"[budget]: time_soft: invalid duration 'inf': {FORM_REASON}",
        id="time-soft-inf-string",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_soft": tomlkit.value("1e400")},
        "[budget]: time_soft: invalid duration inf: must be finite",
        id="time-soft-overflow",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": tomlkit.value("nan")},
        "[budget]: time_hard: invalid duration nan: must be finite",
        id="time-hard-nan",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": tomlkit.value("inf")},
        "[budget]: time_hard: invalid duration inf: must be finite",
        id="time-hard-inf",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": tomlkit.value('"inf"')},
        f"[budget]: time_hard: invalid duration 'inf': {FORM_REASON}",
        id="time-hard-inf-string",
    ),
    pytest.param(
        "budgeted",
        {"budget.time_hard": tomlkit.value("1e400")},
        "[budget]: time_hard: invalid duration inf: must be finite",
        id="time-hard-overflow",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": tomlkit.value("nan")},
        "[budget]: cost: invalid cost nan: expected a positive USD number",
        id="cost-nan",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": tomlkit.value("inf")},
        "[budget]: cost: invalid cost inf: must be finite",
        id="cost-inf",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": tomlkit.value('"inf"')},
        "[budget]: cost: invalid cost 'inf': must be finite",
        id="cost-inf-string",
    ),
    pytest.param(
        "budgeted",
        {"budget.cost": tomlkit.value("1e400")},
        "[budget]: cost: invalid cost inf: must be finite",
        id="cost-overflow",
    ),
    pytest.param("minimal", {"start": None}, "missing top-level 'start'", id="missing-start"),
    pytest.param(
        "minimal",
        {"start": "ghost"},
        "start node 'ghost' does not exist",
        id="start-node-missing",
    ),
    pytest.param(
        "node_named_end",
        None,
        "node 'END': 'END' is reserved and cannot name a node",
        id="end-as-node-name",
    ),
    pytest.param(
        "node_name_ending_with_hash",
        None,
        "node 'check#': a node name cannot end with '#'",
        id="hash-at-end-of-node-name",
    ),
    pytest.param(
        "agent_and_command",
        None,
        f"node 'check': {EXACTLY_ONE_KIND_MESSAGE}",
        id="agent-and-command",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.command": None},
        f"node 'check': {EXACTLY_ONE_KIND_MESSAGE}",
        id="neither-agent-nor-command",
    ),
    pytest.param(
        "agents",
        {"nodes.plan.outcomes": None},
        "node 'plan': an agent node must declare a non-empty 'outcomes' list",
        id="missing-outcomes",
    ),
    pytest.param(
        "agents",
        {"nodes.plan.outcomes": ["END"]},
        "node 'plan': 'END' is reserved and cannot name an outcome",
        id="end-as-outcome-name",
    ),
    pytest.param(
        "agents",
        {"defaults.claude.model": None},
        "node 'plan': 'model' is set neither on the node nor in [defaults.claude]",
        id="unresolved-model",
    ),
    pytest.param(
        "agents",
        {"defaults.claude.effort": None},
        "node 'plan': 'effort' is set neither on the node nor in [defaults.claude]",
        id="unresolved-effort",
    ),
    pytest.param(
        "agent_then_command",
        {"defaults.harness": "codex"},
        "node 'review': 'model' is set neither on the node nor in [defaults.codex]",
        id="model-only-in-another-harness-table",
    ),
    pytest.param(
        "agents",
        {"defaults.harness": None},
        "node 'plan': 'harness' is set neither on the node nor in [defaults]",
        id="unresolved-harness",
    ),
    pytest.param(
        "agents",
        {"defaults.harness": "bogus"},
        "node 'plan': harness 'bogus' is not supported; accepted: "
        "'claude', 'codex', 'pi', 'copilot', 'amp', 'antigravity'",
        id="unsupported-harness",
    ),
    pytest.param(
        "agents",
        {"defaults.harness": "access"},
        "node 'plan': harness 'access' is not supported; accepted: "
        "'claude', 'codex', 'pi', 'copilot', 'amp', 'antigravity'",
        id="harness-named-like-a-defaults-key",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions.fail": None},
        "node 'check': missing a transition for outcome 'fail'",
        id="transitions-not-total",
    ),
    pytest.param(
        "unknown_transition_key",
        None,
        "node 'check': transition key 'bogus' is not an outcome of the node",
        id="unknown-transition-key",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions.fail": "ghost"},
        "node 'check': transition target 'ghost' does not exist",
        id="transition-target-missing",
    ),
    pytest.param(
        "end_as_transition_key",
        None,
        "node 'check': transition key 'END' is not an outcome of the node",
        id="end-as-transition-key",
    ),
    pytest.param(
        "map_and_command",
        None,
        f"node 'checks': {EXACTLY_ONE_KIND_MESSAGE}",
        id="map-and-command",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.map": []},
        "node 'checks': 'map' must be a non-empty list of distinct non-empty strings",
        id="empty-map",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.map": ["lint", "ghost"]},
        "node 'checks': fanned-out node 'ghost' does not exist",
        id="fanned-out-node-missing",
    ),
    pytest.param(
        "map_node_fanned_out",
        None,
        "node 'checks': fanned-out node 'typecheck' is a map node",
        id="map-node-fanned-out",
    ),
    pytest.param(
        "fanned_out_twice",
        None,
        "node 'rechecks': fanned-out node 'lint' is already fanned out by map node 'checks'",
        id="fanned-out-twice",
    ),
    *(
        pytest.param("branched_review", overrides, message, id=case_id)
        for case_id, overrides, message in (
            (
                "map-node-in-a-branch",
                {
                    "nodes.validate-spec-review": {
                        "map": ["test-review"],
                        "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                    }
                },
                "node 'review': fanned-out node 'validate-spec-review' is a map node",
            ),
            (
                "gate-node-in-a-branch",
                {
                    "nodes.validate-spec-review": {
                        "gate": "Ship it?",
                        "transitions": {"accept": "END", "reject": "spec-review"},
                    }
                },
                "node 'review': fanned-out node 'validate-spec-review' is a gate node",
            ),
            (
                "steer-node-in-a-branch",
                {"nodes.validate-spec-review": {"steer": "Fix it, then resume."}},
                "node 'review': fanned-out node 'validate-spec-review' is a steer node",
            ),
            (
                "node-in-two-branches-of-one-map-node",
                {
                    "nodes.test-review": {
                        "agent": "test-review",
                        "outcomes": ["pass", "fail"],
                        "transitions": {"pass": "validate-spec-review", "fail": "END"},
                    }
                },
                "node 'review': fanned-out node 'validate-spec-review' is in the branches"
                " 'spec-review' and 'test-review'",
            ),
            (
                "later-node-in-a-branch-of-a-second-map-node",
                {
                    "nodes.review.map": ["spec-review"],
                    "nodes.test-review": {
                        "map": ["validate-spec-review"],
                        "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                    },
                },
                "node 'test-review': fanned-out node 'validate-spec-review' is already fanned out"
                " by map node 'review'",
            ),
            (
                "transition-to-a-later-node-of-a-branch",
                {"nodes.review.transitions.fail": "validate-spec-review"},
                "node 'review': transition target 'validate-spec-review' is fanned out by map node"
                " 'review'",
            ),
            (
                "budget-transition-to-a-later-node-of-a-branch",
                {
                    "nodes.review": {
                        "map": ["spec-review", "test-review"],
                        "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                        "budget": {
                            "visits": 2,
                            "transitions": {"visits": "validate-spec-review"},
                        },
                    }
                },
                "node 'review': 'budget.transitions.visits': transition target"
                " 'validate-spec-review' is fanned out by map node 'review'",
            ),
            (
                "later-node-of-a-branch-as-start",
                {"start": "validate-spec-review"},
                "start node 'validate-spec-review' is fanned out by map node 'review'",
            ),
            (
                "slot-in-two-branches-of-one-map-node",
                {
                    "nodes.validate-spec-review": {
                        "command": "true",
                        "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "spec-review"},
                        "store": "report",
                    },
                    "nodes.test-review": {
                        "agent": "test-review",
                        "outcomes": ["pass", "fail"],
                        "store": "report",
                    },
                },
                "node 'test-review': 'store': slot 'report' is already declared by node"
                " 'validate-spec-review', and map node 'review' runs both in parallel",
            ),
            (
                "later-node-without-transitions",
                {"nodes.validate-spec-review.transitions": None},
                "node 'validate-spec-review': missing a transition for outcome 'pass'",
            ),
            (
                "first-node-with-a-missing-transition",
                {"nodes.spec-review.transitions.stale": None},
                "node 'spec-review': missing a transition for outcome 'stale'",
            ),
            (
                "first-node-with-an-empty-transitions-table",
                {"nodes.spec-review.transitions": {}},
                "node 'spec-review': missing a transition for outcome 'pass'",
            ),
            (
                "any-of-an-outcome-that-does-not-end-a-branch",
                {"nodes.spec-review.transitions.stale": "validate-spec-review"},
                "node 'review': 'outcomes': outcome entry 1: 'any': no branch gives the outcome"
                " 'stale'",
            ),
            (
                "all-that-a-branch-of-two-nodes-cannot-meet",
                {
                    "nodes.review.outcomes": [{"name": "holds", "all": "fail"}, {"name": "else"}],
                    "nodes.review.transitions": {"holds": "END", "else": "END"},
                    "nodes.spec-review.transitions.fail": "validate-spec-review",
                },
                "node 'review': 'outcomes': outcome entry 1: 'all': the branch 'spec-review' gives"
                " none of the names",
            ),
            (
                "fanned-out-transition-entry-without-to",
                {
                    "nodes.spec-review.transitions.fail": [
                        {"when": "spent_cost < 1"},
                        {"to": "END"},
                    ]
                },
                "node 'spec-review': 'transitions.fail': transition entry 1: missing 'to'",
            ),
            (
                "fanned-out-node-with-an-unknown-target",
                {"nodes.spec-review.transitions.fail": "ghost"},
                "node 'spec-review': transition target 'ghost' does not exist",
            ),
            (
                "fanned-out-node-that-targets-continue",
                {"nodes.spec-review.transitions.fail": "CONTINUE"},
                "node 'spec-review': 'transitions.fail': a fanned-out node cannot transition"
                " to 'CONTINUE'",
            ),
            (
                "later-node-of-a-branch-that-targets-continue",
                {"nodes.validate-spec-review.transitions.fail": "CONTINUE"},
                "node 'validate-spec-review': 'transitions.fail': a fanned-out node cannot"
                " transition to 'CONTINUE'",
            ),
            (
                "fanned-out-transition-entry-that-targets-continue",
                {
                    "nodes.spec-review.transitions.fail": [
                        {"when": "spent_cost < 1", "to": "CONTINUE"},
                        {"to": "END"},
                    ]
                },
                "node 'spec-review': 'transitions.fail': transition entry 1: a fanned-out node"
                " cannot transition to 'CONTINUE'",
            ),
        )
    ),
    *(
        pytest.param("budgeted_review", overrides, message, id=case_id)
        for case_id, overrides, message in (
            (
                "budget-transition-of-a-fanned-out-node-that-targets-continue",
                {"nodes.validate-spec-review.budget.transitions.visits": "CONTINUE"},
                "node 'validate-spec-review': 'budget.transitions.visits': a budget transition"
                " cannot target 'CONTINUE'",
            ),
            (
                "budget-transition-entry-of-a-fanned-out-node-that-targets-continue",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": [
                        {"when": "spent_cost < 1", "to": "END"},
                        {"to": "CONTINUE"},
                    ]
                },
                "node 'validate-spec-review': 'budget.transitions.visits': transition entry 2:"
                " a budget transition cannot target 'CONTINUE'",
            ),
            (
                "transition-from-outside-to-a-node-that-a-budget-transition-of-a-branch-reaches",
                {"nodes.validate-spec-review.budget.transitions.visits": "summary"},
                "node 'review': transition target 'summary' is fanned out by map node 'review'",
            ),
            (
                "first-node-without-transitions-whose-budget-transition-targets-another-node",
                {
                    "nodes.review.transitions.pass": "END",
                    "nodes.test-review": {
                        "agent": "test-review",
                        "outcomes": ["pass", "fail"],
                        "budget": {"visits": 2, "transitions": {"visits": "summary"}},
                    },
                },
                "node 'test-review': missing a transition for outcome 'pass'",
            ),
            (
                "any-of-an-outcome-that-only-a-budget-transition-without-end-gives",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": "spec-review",
                    "nodes.spec-review.outcomes": ["pass", "reject"],
                    "nodes.spec-review.transitions": {
                        "pass": "validate-spec-review",
                        "reject": "END",
                    },
                    "nodes.test-review.outcomes": ["pass", "reject"],
                    "nodes.review.outcomes": [
                        {"name": "refused", "any": "fail"},
                        {"name": "other"},
                    ],
                    "nodes.review.transitions": {"refused": "END", "other": "END"},
                },
                "node 'review': 'outcomes': outcome entry 1: 'any': no branch gives the outcome"
                " 'fail'",
            ),
            (
                "budget-transition-that-reaches-a-gate-node",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": "summary",
                    "nodes.review.transitions.pass": "END",
                    "nodes.summary": {
                        "gate": "Ship it?",
                        "transitions": {"accept": "END", "reject": "spec-review"},
                    },
                },
                "node 'review': fanned-out node 'summary' is a gate node",
            ),
            (
                "budget-transition-that-reaches-a-steer-node",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": "summary",
                    "nodes.review.transitions.pass": "END",
                    "nodes.summary": {"steer": "Fix it, then resume."},
                },
                "node 'review': fanned-out node 'summary' is a steer node",
            ),
            (
                "budget-transition-that-reaches-a-map-node",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": "summary",
                    "nodes.review.transitions.pass": "END",
                    "nodes.summary": {
                        "map": ["test-review"],
                        "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                    },
                },
                "node 'review': fanned-out node 'summary' is a map node",
            ),
            (
                "budget-transition-that-reaches-a-node-of-a-second-branch",
                {"nodes.validate-spec-review.budget.transitions.visits": "test-review"},
                "node 'review': fanned-out node 'test-review' is in the branches 'spec-review'"
                " and 'test-review'",
            ),
            (
                "budget-transition-that-reaches-a-node-of-a-branch-of-a-second-map-node",
                {
                    "nodes.validate-spec-review.budget.transitions.visits": "summary",
                    "nodes.review.map": ["spec-review"],
                    "nodes.review.transitions.pass": "END",
                    "nodes.test-review": {
                        "map": ["summary"],
                        "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                    },
                },
                "node 'test-review': fanned-out node 'summary' is already fanned out by map node"
                " 'review'",
            ),
            *(
                (
                    f"{operation}-of-a-limit-in-the-budget-transition-of-a-fanned-out-node",
                    {
                        "nodes.validate-spec-review.budget.transitions.visits": [
                            {"to": "END", operation: {"budget": {"cost": 1}}}
                        ]
                    },
                    "node 'validate-spec-review': 'budget.transitions.visits': transition entry"
                    f" 1: '{operation}.budget.cost': a fanned-out node cannot change a limit",
                )
                for operation in ("add", "sub", "set")
            ),
        )
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions.fail": "ESCALATE"},
        "node 'check': transition target 'ESCALATE' does not exist;"
        " declare a steer node and target it",
        id="escalate-target",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.transitions.fail": "lint"},
        "node 'checks': transition target 'lint' is fanned out by map node 'checks'",
        id="fanned-out-node-as-transition-target",
    ),
    pytest.param(
        "fan",
        {"start": "lint"},
        "start node 'lint' is fanned out by map node 'checks'",
        id="fanned-out-node-as-start",
    ),
    pytest.param(
        "gate_and_command",
        None,
        f"node 'approve': {EXACTLY_ONE_KIND_MESSAGE}",
        id="gate-and-command",
    ),
    pytest.param(
        "gated",
        {"nodes.approve.gate": ""},
        "node 'approve': 'gate' must be a non-empty question",
        id="empty-gate-question",
    ),
    pytest.param(
        "gated",
        {"nodes.approve.gate": True},
        "node 'approve': 'gate' must be a non-empty question",
        id="non-string-gate-question",
    ),
    pytest.param(
        "gated",
        {"nodes.approve.transitions.reject": None},
        "node 'approve': missing a transition for outcome 'reject'",
        id="gate-transitions-not-total",
    ),
    pytest.param(
        "unknown_transition_key_on_gate",
        None,
        "node 'approve': transition key 'pass' is not an outcome of the node",
        id="unknown-transition-key-on-gate",
    ),
    pytest.param(
        "gate_fanned_out",
        None,
        "node 'checks': fanned-out node 'typecheck' is a gate node",
        id="gate-fanned-out",
    ),
    pytest.param(
        "minimal",
        {"nodes": 1},
        "'nodes' must be a table",
        id="scalar-nodes",
    ),
    pytest.param(
        "minimal",
        {"nodes.check": 1},
        "'nodes.check' must be a table",
        id="scalar-node",
    ),
    pytest.param(
        "unknown_top_level_key",
        None,
        "unknown key 'retries'",
        id="unknown-top-level-key",
    ),
    *(
        pytest.param(
            "minimal",
            {"start": start},
            "'start' must be a non-empty string",
            id=f"start-{start!r}",
        )
        for start in (1, "")
    ),
    pytest.param("agents", {"defaults": 5}, "'defaults' must be a table", id="scalar-defaults"),
    pytest.param(
        "agents",
        {"defaults": {"timeout": 5}},
        "[defaults]: unknown key 'timeout'",
        id="unknown-defaults-key",
    ),
    *(
        pytest.param(
            "agents",
            {"defaults": {"harness": "claude", key: "opus", "claude": CLAUDE_TABLE}},
            f"[defaults]: unknown key '{key}'",
            id=f"{key}-in-defaults",
        )
        for key in ("model", "effort")
    ),
    pytest.param(
        "agents",
        {"defaults": {"harness": "claude", "claude": CLAUDE_TABLE, "bogus": CLAUDE_TABLE}},
        "[defaults]: unknown key 'bogus'",
        id="unknown-harness-table",
    ),
    pytest.param(
        "agents",
        {"defaults.claude": "opus"},
        "[defaults]: 'claude' must be a table",
        id="scalar-harness-table",
    ),
    pytest.param(
        "agents",
        {"defaults.claude": {**CLAUDE_TABLE, "timeout": 5}},
        "[defaults.claude]: unknown key 'timeout'",
        id="unknown-harness-table-key",
    ),
    pytest.param(
        "agents",
        {"defaults.claude.model": 1},
        "[defaults.claude]: 'model' must be a string",
        id="non-string-harness-table-model",
    ),
    *(
        pytest.param(
            "agents",
            {"defaults.claude": {**CLAUDE_TABLE, key: value}},
            f"[defaults.claude]: '{key}' must be a list of strings",
            id=f"{key}-{value!r}-in-harness-table",
        )
        for key in ("arguments", "resume_arguments")
        for value in VALUES_THAT_ARE_NOT_A_LIST_OF_STRINGS
    ),
    *(
        pytest.param(
            "agents",
            {"nodes.plan": {**PLAN_NODE, key: value}},
            f"node 'plan': '{key}' must be a list of strings",
            id=f"{key}-{value!r}-on-node",
        )
        for key in ("arguments", "resume_arguments")
        for value in VALUES_THAT_ARE_NOT_A_LIST_OF_STRINGS
    ),
    pytest.param(
        "agents",
        {"nodes.plan.agent": ""},
        "node 'plan': 'agent' must be a non-empty string",
        id="empty-agent",
    ),
    *(
        pytest.param(
            "agents",
            {"nodes.plan.outcomes": outcomes},
            "node 'plan': 'outcomes' must be a non-empty list of non-empty strings and tables",
            id=f"outcomes-{outcomes!r}",
        )
        for outcomes in ("done", [], ["done", 1], ["done", ""], [["done"]])
    ),
    *(
        pytest.param(
            "agents",
            {"nodes.plan.outcomes": outcomes},
            f"node 'plan': 'outcomes': outcome entry {entry_number}: {rule}",
            id=f"outcome-entry-{outcomes!r}",
        )
        for outcomes, entry_number, rule in (
            ([{"name": "done", "exit": 0}], 1, "an agent node cannot declare 'exit'"),
            ([{"name": "done", "handoff": "none"}], 1, "an agent node cannot declare 'handoff'"),
            (
                [{"name": "done", "exit": 0, "handoff": "none"}],
                1,
                "an agent node cannot declare 'exit'",
            ),
            ([{"tone": "success"}], 1, "missing 'name'"),
            ([{}], 1, "missing 'name'"),
            (
                ["done", {"name": "done", "tone": "success"}],
                2,
                "outcome 'done' is already declared",
            ),
            (["done", "done"], 2, "outcome 'done' is already declared"),
            (
                [{"name": "done", "tone": "warning"}],
                1,
                '\'tone\' must be "success", "attention", "failure", or "neutral"',
            ),
            (
                [{"name": "done", "tone": 1}],
                1,
                '\'tone\' must be "success", "attention", "failure", or "neutral"',
            ),
            ([{"name": ""}], 1, "'name' must be a non-empty string"),
            ([{"name": 1}], 1, "'name' must be a non-empty string"),
        )
    ),
    *(
        pytest.param(
            name,
            {f"nodes.{node_name}.outcomes": [{**outcome_entry, "feedback": feedback}]},
            f"node '{node_name}': 'outcomes': outcome entry 1: {kind} node cannot declare"
            " 'feedback'",
            id=f"feedback-{feedback}-on-{node_name}",
        )
        for name, node_name, kind, outcome_entry, feedback in (
            ("agents", "plan", "an agent", {"name": "done"}, True),
            ("agents", "plan", "an agent", {"name": "done"}, False),
            ("minimal", "check", "a command", {"name": "pass"}, True),
            ("minimal", "check", "a command", {"name": "pass"}, False),
            ("review_tier", "review-tier", "a command", {"name": "low", "exit": 0}, True),
            ("review_tier", "review-tier", "a command", {"name": "low", "exit": 0}, False),
        )
    ),
    *(
        pytest.param(
            "named_decisions",
            {"nodes.approve-design.outcomes": outcomes},
            "node 'approve-design': 'outcomes' must be a non-empty list of non-empty strings and"
            " tables",
            id=f"gate-outcomes-{outcomes!r}",
        )
        for outcomes in ("plan", [], ["plan", 1])
    ),
    *(
        pytest.param(
            "named_decisions",
            {"nodes.approve-design.outcomes": outcomes},
            f"node 'approve-design': 'outcomes': outcome entry {entry_number}: {rule}",
            id=f"gate-outcome-entry-{outcomes!r}",
        )
        for outcomes, entry_number, rule in (
            ([{"name": "plan", "exit": 0}], 1, "a gate node cannot declare 'exit'"),
            ([{"name": "plan", "handoff": "none"}], 1, "a gate node cannot declare 'handoff'"),
            ([{"name": "plan", "feedback": "yes"}], 1, "'feedback' must be a boolean"),
            (["plan", "plan"], 2, "outcome 'plan' is already declared"),
        )
    ),
    *(
        pytest.param(
            "named_decisions",
            {"nodes.approve-design.outcomes": [reserved_name]},
            f"node 'approve-design': '{reserved_name}' is reserved and cannot name an outcome",
            id=f"gate-outcome-named-{reserved_name}",
        )
        for reserved_name in ("END", "CONTINUE")
    ),
    pytest.param(
        "named_decisions",
        {"nodes.approve-design.outcomes": ["plan", "revise", "drop", "hold"]},
        "node 'approve-design': missing a transition for outcome 'hold'",
        id="gate-decision-without-a-transition",
    ),
    pytest.param(
        "named_decisions",
        {"nodes.approve-design.outcomes": ["plan", "revise"]},
        "node 'approve-design': transition key 'drop' is not an outcome of the node",
        id="gate-transition-key-that-names-no-decision",
    ),
    *(
        pytest.param(
            "minimal",
            {"nodes.check.outcomes": outcomes},
            f"node 'check': 'outcomes': outcome entry {entry_number}: {rule}",
            id=f"command-outcomes-{outcomes!r}",
        )
        for outcomes, entry_number, rule in (
            (
                ["pass", {"name": "fail", "exit": "catchall"}],
                1,
                "a command node declares each outcome entry as a table",
            ),
            (
                [{"name": "pass", "tone": "success"}, {"name": "fail", "exit": "catchall"}],
                1,
                "missing 'exit'",
            ),
            (
                [{"name": "pass", "exit": [0, 1]}, {"name": "retry", "exit": 1}],
                2,
                "exit code 1 is already declared",
            ),
            (
                [{"name": "pass", "exit": [0, 0]}, {"name": "fail", "exit": "catchall"}],
                1,
                "exit code 0 is already declared",
            ),
            (
                [{"name": "pass", "exit": 0}, {"name": "retry", "exit": 0}],
                2,
                "exit code 0 is already declared",
            ),
            (
                [{"name": "low", "exit": "catchall"}, {"name": "high", "exit": "catchall"}],
                2,
                'exit = "catchall" is already declared',
            ),
            (
                [
                    {"name": "pass", "exit": 0, "handoff": "all"},
                    {"name": "fail", "exit": "catchall"},
                ],
                1,
                '\'handoff\' must be "output", "stdout", "stderr", "forward", or "none"',
            ),
            (
                [{"name": "pass", "exit": 0, "code": 1}, {"name": "fail", "exit": "catchall"}],
                1,
                "unknown key 'code'",
            ),
            (
                [{"name": "pass", "exit": 0}, {"name": "pass", "exit": "catchall"}],
                2,
                "outcome 'pass' is already declared",
            ),
        )
    ),
    *(
        pytest.param(
            "minimal",
            {"nodes.check.outcomes": [{"name": "pass", "exit": exit_value}]},
            "node 'check': 'outcomes': outcome entry 1: 'exit' must be an integer from 0 to 255,"
            ' a non-empty list of integers from 0 to 255, or "catchall"',
            id=f"command-exit-{exit_value!r}",
        )
        for exit_value in (256, -1, [], "other", [0, "catchall"], True, [True], 1.0)
    ),
    pytest.param(
        "minimal",
        {"nodes.check.outcomes": [{"name": "pass", "exit": 0}]},
        "node 'check': 'outcomes': no outcome entry declares exit = \"catchall\"",
        id="command-outcomes-without-a-catch-all-entry",
    ),
    *(
        pytest.param(
            "minimal",
            {
                "nodes.check.outcomes": [
                    {"name": reserved_name, "exit": 0},
                    {"name": "fail", "exit": "catchall"},
                ]
            },
            f"node 'check': '{reserved_name}' is reserved and cannot name an outcome",
            id=f"command-outcome-named-{reserved_name}",
        )
        for reserved_name in ("END", "CONTINUE")
    ),
    pytest.param(
        "minimal",
        {"nodes.check.outcomes": None},
        "node 'check': a command node must declare a non-empty 'outcomes' list",
        id="command-node-without-outcomes",
    ),
    pytest.param(
        "minimal",
        {"nodes.check": {"script": "probe.sh", "transitions": PASS_AND_FAIL_TO_END}},
        "node 'check': a command node must declare a non-empty 'outcomes' list",
        id="script-node-without-outcomes",
    ),
    pytest.param(
        "agents",
        {"nodes.plan.outcomes": [{"name": "END"}]},
        "node 'plan': 'END' is reserved and cannot name an outcome",
        id="end-as-outcome-entry-name",
    ),
    pytest.param(
        "agents",
        {"nodes.plan": {**PLAN_NODE, "model": 1}},
        "node 'plan': 'model' must be a string",
        id="non-string-node-model",
    ),
    *(
        pytest.param(
            "fan",
            {"nodes.checks.map": fanned_out},
            "node 'checks': 'map' must be a non-empty list of distinct non-empty strings",
            id=f"map-{fanned_out!r}",
        )
        for fanned_out in ("lint", ["lint", 1], ["lint", ""], ["lint", "lint"])
    ),
    pytest.param(
        "minimal",
        {
            "nodes.check": {
                "command": "true",
                "script": "probe.sh",
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
        "node 'check': 'script': a node cannot declare both 'command' and 'script'",
        id="script-and-command",
    ),
    pytest.param(
        "agents",
        {
            "nodes.plan": {
                "agent": "planner",
                "script": "probe.sh",
                "outcomes": ["done"],
                "transitions": {"done": "END"},
            }
        },
        f"node 'plan': {EXACTLY_ONE_KIND_MESSAGE}",
        id="agent-and-script",
    ),
    pytest.param(
        "fan",
        {
            "nodes.checks": {
                "map": ["lint", "typecheck"],
                "script": "probe.sh",
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
        f"node 'checks': {EXACTLY_ONE_KIND_MESSAGE}",
        id="map-and-script",
    ),
    pytest.param(
        "gated",
        {
            "nodes.approve": {
                "gate": "Ship it?",
                "script": "probe.sh",
                "transitions": {"accept": "END", "reject": "check"},
            }
        },
        f"node 'approve': {EXACTLY_ONE_KIND_MESSAGE}",
        id="gate-and-script",
    ),
    *(
        pytest.param(
            "minimal",
            {
                "nodes.check": {
                    "script": script,
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": PASS_AND_FAIL_TO_END,
                }
            },
            "node 'check': 'script' must be a non-empty string",
            id=f"script-{script!r}",
        )
        for script in ("", 1)
    ),
    pytest.param(
        "minimal",
        {
            "nodes.check": {
                "script": "ghost",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
        f"node 'check': {MISSING_SCRIPT_MESSAGE}",
        id="missing-script",
    ),
    pytest.param(
        "minimal",
        {"nodes.check": {"command": "true", "script_path": "/probe.py"}},
        "node 'check': unknown key 'script_path'",
        id="script-path-in-file",
    ),
    pytest.param(
        "minimal",
        {"nodes.check": {"command": "true", "retries": 2}},
        "node 'check': unknown key 'retries'",
        id="unknown-node-key",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.command": ""},
        "node 'check': 'command' must be a non-empty string",
        id="empty-command",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions": "END"},
        "node 'check': 'transitions' must be a table",
        id="scalar-transitions",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions.fail": 1},
        "node 'check': 'transitions.fail' must be a target string or a non-empty list of"
        " transition entries",
        id="non-string-transition-target",
    ),
    *(
        pytest.param(
            "routed",
            {"nodes.review.transitions.fail": transition},
            "node 'review': 'transitions.fail' must be a target string or a non-empty list of"
            " transition entries",
            id=case_id,
        )
        for case_id, transition in (
            ("empty-transition-list", []),
            ("transition-list-with-an-item-that-is-no-table", ["END"]),
        )
    ),
    *(
        pytest.param(
            "routed",
            {"nodes.review.transitions.fail": transition_entries},
            f"node 'review': 'transitions.fail': transition entry {rule}",
            id=case_id,
        )
        for case_id, transition_entries, rule in (
            (
                "transition-entry-before-the-last-without-when",
                [{"to": "END"}, {"to": "fix"}],
                "1: every transition entry but the last holds 'when'",
            ),
            (
                "last-transition-entry-with-when",
                [
                    {"when": "spent_cost < 1", "to": "END"},
                    {"when": "spent_cost < 2", "to": "fix"},
                ],
                "2: the last transition entry holds no 'when'",
            ),
            ("transition-entry-without-to", [{}], "1: missing 'to'"),
            (
                "transition-entry-with-an-unknown-key",
                [{"to": "END", "if": "x"}],
                "1: unknown key 'if'",
            ),
            (
                "transition-entry-with-an-empty-to",
                [{"to": ""}],
                "1: 'to' must be a non-empty string",
            ),
            (
                "transition-entry-with-a-number-as-when",
                [{"when": 1, "to": "END"}, {"to": "fix"}],
                "1: 'when' must be a non-empty string",
            ),
            (
                "transition-entry-to-no-node",
                [{"to": "ghost"}],
                "1: transition target 'ghost' does not exist",
            ),
        )
    ),
    *(
        pytest.param(
            "routed",
            {"nodes.review.transitions.fail": [{"when": condition, "to": "END"}, {"to": "fix"}]},
            f"node 'review': 'transitions.fail': transition entry 1: 'when': {reason}",
            id=case_id,
        )
        for case_id, condition, reason in (
            (
                "condition-with-or",
                "implement.visits < 3 or spent_cost < 1",
                "'or': a condition holds no 'or', 'not', or parentheses",
            ),
            (
                "condition-with-not",
                "not implement.visits < 3",
                "'not': a condition holds no 'or', 'not', or parentheses",
            ),
            (
                "condition-with-parentheses",
                "(implement.visits < 3)",
                "'(implement.visits': a condition holds no 'or', 'not', or parentheses",
            ),
            (
                "condition-of-whitespace",
                " ",
                "' ': expected '<value> <operator> <threshold>' comparisons joined by 'and'",
            ),
            (
                "condition-without-a-threshold",
                "implement.visits <",
                "'implement.visits <': expected '<value> <operator> <threshold>' comparisons"
                " joined by 'and'",
            ),
            (
                "comparisons-without-and",
                "implement.visits < 3 xor spent_cost < 1",
                "'xor': expected 'and'",
            ),
            ("unknown-value", "foo.bar < 3", "unknown value 'foo.bar'"),
            (
                "literal-on-the-left",
                "3 > implement.visits",
                "'3': a threshold cannot stand on the left side",
            ),
            (
                "limit-name-on-the-left",
                "budget.cost > spent_cost",
                "'budget.cost': a threshold cannot stand on the left side",
            ),
            (
                "variable-on-the-left",
                "max_rounds > implement.visits",
                "'max_rounds': a threshold cannot stand on the left side",
            ),
            (
                "unknown-operator",
                "implement.visits == 3",
                "'==': expected '<', '<=', '>', or '>='",
            ),
            (
                "visit-count-of-no-node",
                "ghost.visits < 3",
                "'ghost.visits': the workflow declares no node 'ghost'",
            ),
            (
                "duration-for-a-visit-count",
                "implement.visits < 1h",
                "invalid visit count '1h': expected a whole number of at least 0",
            ),
            (
                "duration-for-the-spent-cost",
                "spent_cost < 1h",
                "invalid cost '1h': expected a USD number of at least 0",
            ),
            (
                "text-for-the-spent-time",
                "spent_time < 1x",
                f"invalid duration '1x': {FORM_REASON}",
            ),
            (
                "cost-limit-for-the-spent-time",
                "spent_time < budget.cost",
                "'budget.cost': this limit does not compare with 'spent_time'",
            ),
            (
                "undeclared-variable",
                "spent_cost < missing",
                "the workflow declares no variable 'missing'",
            ),
        )
    ),
    pytest.param(
        "routed",
        {
            "nodes": {
                "implement": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {
                        "pass": [
                            {"when": "implement.visits < budget.visits", "to": "budget"},
                            {"to": "END"},
                        ],
                        "fail": "END",
                    },
                },
                "budget": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "END"},
                },
            }
        },
        "node 'implement': 'transitions.pass': transition entry 1: 'when':"
        " invalid visit count 'budget.visits': expected a whole number of at least 0",
        id="visit-count-of-a-node-named-budget-as-threshold",
    ),
    pytest.param(
        "routed",
        {
            "budget": {"cost": 5, "time_soft": "1h"},
            "nodes.review.transitions.fail": [
                {"when": "implement.visits < budget.time_soft", "to": "END"},
                {"to": "fix"},
            ],
        },
        "node 'review': 'transitions.fail': transition entry 1: 'when': 'budget.time_soft':"
        " this limit does not compare with 'implement.visits'",
        id="time-limit-for-a-visit-count",
    ),
    pytest.param(
        "routed",
        {
            "budget.cost": None,
            "nodes.review.transitions.fail": [
                {"when": "spent_cost < budget.cost", "to": "END"},
                {"to": "fix"},
            ],
        },
        "node 'review': 'transitions.fail': transition entry 1: 'when':"
        " the workflow declares no limit 'budget.cost'",
        id="undeclared-limit",
    ),
    pytest.param(
        "value_names",
        {"nodes.check.transitions.pass": [{"to": "lint"}]},
        "node 'check': 'transitions.pass': transition entry 1:"
        " transition target 'lint' is fanned out by map node 'checks'",
        id="transition-entry-to-a-fanned-out-node",
    ),
    *(
        pytest.param(
            "routed",
            {"nodes.review.transitions.fail": [{"to": "END", **value_changes}]},
            f"node 'review': 'transitions.fail': transition entry 1: {rule}",
            id=case_id,
        )
        for case_id, value_changes, rule in (
            (
                "value-change-of-no-node",
                {"set": {"ghost": {"visits": 0}}},
                "'set.ghost.visits': the workflow declares no node 'ghost'",
            ),
            (
                "value-change-of-an-undeclared-variable",
                {"add": {"missing": 1}},
                "'add.missing': the workflow declares no variable 'missing'",
            ),
            (
                "value-change-of-half-a-visit",
                {"set": {"implement": {"visits": 1.5}}},
                "'set.implement.visits': invalid visit count 1.5:"
                " expected a whole number of at least 0",
            ),
            (
                "value-change-by-a-negative-amount",
                {"add": {"max_rounds": -1}},
                "'add.max_rounds': invalid duration -1: must not be negative",
            ),
            (
                "value-change-by-an-empty-table",
                {"sub": {"max_rounds": {}}},
                f"'sub.max_rounds': invalid duration {{}}: {FORM_REASON}",
            ),
            (
                "name-in-add-and-set",
                {"add": {"max_rounds": 1}, "set": {"max_rounds": 2}},
                "'set.max_rounds': the transition entry names max_rounds twice",
            ),
            (
                "name-in-both-key-forms",
                {"set": {"implement.visits": 0, "implement": {"visits": 1}}},
                "'set.implement.visits': the transition entry names implement.visits twice",
            ),
            ("add-that-is-no-table", {"add": 1}, "'add' must be a table"),
        )
    ),
    pytest.param(
        "routed",
        {
            "budget.cost": None,
            "nodes.review.transitions.fail": [{"to": "END", "add": {"budget": {"cost": 1}}}],
        },
        "node 'review': 'transitions.fail': transition entry 1: 'add.budget.cost':"
        " the workflow declares no limit 'budget.cost'",
        id="value-change-of-an-undeclared-limit",
    ),
    pytest.param(
        "gated",
        {"nodes.approve.transitions.reject": [{"to": "ESCALATE"}]},
        "node 'approve': 'transitions.reject': transition entry 1:"
        " transition target 'ESCALATE' does not exist; declare a steer node and target it",
        id="transition-entry-of-a-gate-to-escalate",
    ),
    *(
        pytest.param(
            "spin",
            {"nodes.spin.budget.visits": visits},
            "node 'spin': 'budget.visits' must be an integer of at least 1",
            id=f"visits-{visits!r}",
        )
        for visits in ("3", True, 0, 2.5)
    ),
    pytest.param(
        "gated",
        {
            "nodes.approve": {
                "gate": "Ship it?",
                "budget": {"visits": 2},
                "transitions": {"accept": "END", "reject": "check"},
            }
        },
        "node 'approve': a gate node cannot declare 'budget'",
        id="budget-on-a-gate",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget": 1},
        "node 'spin': 'budget' must be a table",
        id="scalar-node-budget",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget": {"cost": 1}},
        "node 'spin': unknown key 'budget.cost'",
        id="unknown-node-budget-key",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.transitions": 1},
        "node 'spin': 'budget.transitions' must be a table",
        id="scalar-node-budget-transitions",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.transitions": {"cost": "END"}},
        "node 'spin': unknown key 'budget.transitions.cost'",
        id="unknown-node-budget-transition-key",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.transitions.visits": 1},
        "node 'spin': 'budget.transitions.visits' must be a target string or a non-empty list of"
        " transition entries",
        id="scalar-visit-budget-transition",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.visits": None},
        "node 'spin': 'budget.transitions.visits': the node declares no visit budget",
        id="visit-budget-transition-without-its-budget",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.transitions.visits": "ghost"},
        "node 'spin': 'budget.transitions.visits': transition target 'ghost' does not exist",
        id="visit-budget-transition-to-a-missing-node",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.budget.transitions.visits": [{"to": "END", "from": "spin"}]},
        "node 'spin': 'budget.transitions.visits': transition entry 1: unknown key 'from'",
        id="visit-budget-transition-entry-with-an-unknown-key",
    ),
    pytest.param(
        "spin",
        {
            "nodes.spin.budget.transitions.visits": [
                {"when": "ghost < 1", "to": "END"},
                {"to": "spin"},
            ]
        },
        "node 'spin': 'budget.transitions.visits': transition entry 1: 'when':"
        " unknown value 'ghost'",
        id="visit-budget-transition-entry-with-a-refused-condition",
    ),
    pytest.param(
        "minimal",
        {
            "nodes.check": {
                "command": "true",
                "limits": {"visits": 2},
                "transitions": {"pass": "END", "fail": "END"},
            }
        },
        "node 'check': 'limits': declare [nodes.check.budget] visits, and set = { check.visits = 0 }"
        " on the reset outcome",
        id="limits-table",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions": {"pass": "END", "fail": "END", "LIMIT": "END"}},
        "node 'check': 'transitions.LIMIT': declare [nodes.check.budget.transitions] visits",
        id="limit-transition",
    ),
    pytest.param(
        "fan",
        {
            "nodes.lint": {
                "command": "true",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"LIMIT": "END"},
            }
        },
        "node 'lint': 'transitions.LIMIT': declare [nodes.lint.budget.transitions] visits",
        id="limit-transition-on-a-fanned-out-node",
    ),
    *(
        pytest.param(
            "value_names",
            {"nodes.check.transitions.pass": [{"when": condition, "to": "END"}, {"to": "END"}]},
            f"node 'check': 'transitions.pass': transition entry 1: 'when': {reason}",
            id=case_id,
        )
        for case_id, condition, reason in (
            (
                "visit-budget-for-the-spent-cost",
                "spent_cost < check.budget.visits",
                "'check.budget.visits': this limit does not compare with 'spent_cost'",
            ),
            (
                "visit-budget-on-the-left",
                "check.budget.visits < 3",
                "'check.budget.visits': a threshold cannot stand on the left side",
            ),
            (
                "undeclared-visit-budget-as-threshold",
                "check.visits < checks.budget.visits",
                "the workflow declares no visit budget 'checks.budget.visits'",
            ),
        )
    ),
    *(
        pytest.param(
            "value_names",
            {"nodes.check.transitions.pass": [{"to": "END", **value_changes}]},
            f"node 'check': 'transitions.pass': transition entry 1: {rule}",
            id=case_id,
        )
        for case_id, value_changes, rule in (
            (
                "value-change-of-an-undeclared-visit-budget",
                {"set": {"checks": {"budget": {"visits": 1}}}},
                "'set.checks.budget.visits': the workflow declares no visit budget"
                " 'checks.budget.visits'",
            ),
            (
                "value-change-of-a-visit-budget-by-half-a-visit",
                {"add": {"check": {"budget": {"visits": 1.5}}}},
                "'add.check.budget.visits': invalid visit count 1.5:"
                " expected a whole number of at least 0",
            ),
        )
    ),
    *(
        pytest.param(
            "store",
            {"nodes.design.store": store},
            f"node 'design': 'store' must be {SLOT_SHAPE}",
            id=f"store-{store!r}",
        )
        for store in (True, "", "a/b", "brïef")
    ),
    *(
        pytest.param(
            "store",
            {"nodes.build.read": read},
            f"node 'build': 'read' must be {SLOT_LIST_SHAPE}",
            id=f"read-{read!r}",
        )
        for read in ("brief", [], ["brief", "brief"], ["a/b"], [""], [1])
    ),
    *(
        pytest.param(
            "store_fan",
            {
                "nodes.review": {
                    "map": ["critique", "audit", "probe"],
                    "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                    key: value,
                }
            },
            f"node 'review': a map node cannot declare '{key}'",
            id=f"{key}-on-map-node",
        )
        for key, value in (("store", "review"), ("read", ["brief"]))
    ),
    *(
        pytest.param(
            "gated",
            {"nodes.approve": {"gate": "Ship it?", key: value}},
            f"node 'approve': a gate node cannot declare '{key}'",
            id=f"{key}-on-gate-node",
        )
        for key, value in (("store", "approval"), ("read", ["approval"]))
    ),
    pytest.param(
        "store_fan",
        {
            "nodes.review.map": ["audit", "critique", "probe"],
            "nodes.audit": {"agent": "auditor", "outcomes": ["pass", "fail"], "store": "critique"},
        },
        "node 'audit': 'store': slot 'critique' is already declared by node 'critique', and map"
        " node 'review' runs both in parallel",
        id="slot-declared-twice-in-one-fan-out",
    ),
    pytest.param(
        "store",
        {"nodes.build.read": ["plan", "notes"]},
        "node 'build': 'read': slot 'notes' is declared by no node's 'store'",
        id="read-of-undeclared-slot",
    ),
    pytest.param(
        "command_with_access",
        {"nodes.check.access": "cache"},
        f"node 'check': 'access' must be {ACCESS_SHAPE}",
        id="access-node-string",
    ),
    pytest.param(
        "command_with_access",
        {"nodes.check.access": ["bad name"]},
        f"node 'check': 'access' must be {ACCESS_SHAPE}",
        id="access-node-bad-name",
    ),
    pytest.param(
        "defaults_access",
        {"defaults.access": [""], "nodes.check.access": None},
        f"[defaults]: 'access' must be {ACCESS_SHAPE}",
        id="access-defaults-empty-name",
    ),
    pytest.param(
        "fan_of_one_with_access",
        {"nodes.checks.access": ["cache"], "nodes.lint.access": None},
        "node 'checks': a map node cannot declare 'access'",
        id="access-map-node",
    ),
    pytest.param(
        "gate_with_access",
        None,
        "node 'approve': a gate node cannot declare 'access'",
        id="access-gate-node",
    ),
    pytest.param(
        "variables",
        {"variables": {"1x": 1}},
        f"[variables]: invalid name '1x': expected {VARIABLE_NAME_SHAPE}",
        id="variable-name-shape",
    ),
    *(
        pytest.param(
            "variables",
            {"variables": {name: 1}},
            f"[variables]: invalid name '{name}': a condition reserves this name",
            id=f"variable-named-{name}",
        )
        for name in ("spent_time", "spent_cost", "and")
    ),
    pytest.param(
        "variables",
        {"variables": {"flag": True}},
        f"[variables]: flag: invalid duration True: {FORM_REASON}",
        id="boolean-variable",
    ),
    pytest.param(
        "variables",
        {"variables": {"low": -1}},
        "[variables]: low: invalid duration -1: must not be negative",
        id="negative-variable",
    ),
    pytest.param(
        "variables",
        {"variables": {"bad": "1x"}},
        f"[variables]: bad: invalid duration '1x': {FORM_REASON}",
        id="unparsable-variable",
    ),
    pytest.param(
        "variables",
        {"variables": {"far": math.inf}},
        "[variables]: far: invalid duration inf: must be finite",
        id="infinite-variable",
    ),
    pytest.param(
        "variables",
        {"variables": 3},
        "[variables]: must be a table",
        id="variables-not-a-table",
    ),
    pytest.param(
        "variables",
        {"nodes.check": {"command": "true", "variables": {"rounds": 1}}},
        "node 'check': unknown key 'variables'",
        id="variables-on-a-node",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions": {"visits": "END"}},
        "[budget.transitions]: unknown key 'visits'",
        id="unknown-budget-transition-key",
    ),
    pytest.param(
        "budget_transitions",
        {"budget": {"transitions": {"cost": "END"}}},
        "[budget.transitions]: 'cost': the workflow declares no limit 'budget.cost'",
        id="budget-transition-without-its-limit",
    ),
    pytest.param(
        "budget_transitions",
        {"budget": {"time_soft": 60, "transitions": {"time_soft": "ESCALATE"}}},
        "[budget.transitions]: 'time_soft': transition target 'ESCALATE' does not exist",
        id="budget-transition-to-escalate",
    ),
    pytest.param(
        "budget_transitions",
        {"budget": {"time_soft": 60, "transitions": {"time_soft": "CONTINUE"}}},
        "[budget.transitions]: 'time_soft': a budget transition cannot target 'CONTINUE'",
        id="budget-transition-to-continue",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions.cost": [{"to": "ghost"}]},
        "[budget.transitions]: 'cost': transition entry 1: transition target 'ghost' does not exist",
        id="budget-transition-entry-to-a-missing-node",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions.cost": [{"when": "ghost < 1", "to": "approve-more"}, {"to": "END"}]},
        "[budget.transitions]: 'cost': transition entry 1: 'when': unknown value 'ghost'",
        id="budget-transition-entry-with-a-refused-condition",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions.cost": [{"to": "END", "from": "test"}]},
        "[budget.transitions]: 'cost': transition entry 1: unknown key 'from'",
        id="budget-transition-entry-with-an-unknown-key",
    ),
    pytest.param(
        "budget_transitions",
        {
            "budget.transitions.cost": "summary",
            "nodes.approve-more.transitions.reject": "END",
            "nodes.test.budget.transitions.visits": "END",
            "nodes.acceptance": {
                "map": ["summary"],
                "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": {"pass": "END", "fail": "END"},
            },
            "nodes.summary": {"command": "true", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES},
        },
        "[budget.transitions]: 'cost': transition target 'summary' is fanned out by map node 'acceptance'",
        id="budget-transition-to-a-fanned-out-node",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions": 1},
        "[budget]: 'transitions' must be a table",
        id="scalar-budget-transitions",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions.cost": 1},
        "[budget.transitions]: 'cost' must be a target string or a non-empty list of transition entries",
        id="scalar-budget-transition",
    ),
    pytest.param(
        "budget_transitions",
        {"budget.transitions.cost": "summary"},
        "node 'approve-more': 'transitions.accept': only the target of a budget transition can"
        " transition to 'CONTINUE'",
        id="continue-without-a-budget-transition",
    ),
    pytest.param(
        "budget_transitions",
        {"nodes.implement.transitions.pass": "approve-more"},
        "node 'implement': 'transitions.pass': node 'approve-more' transitions to 'CONTINUE', so"
        " only a budget transition can target it",
        id="outcome-to-a-node-that-names-continue",
    ),
    pytest.param(
        "budget_transitions",
        {
            "nodes.acceptance": {
                "gate": "Ok?",
                "transitions": {"accept": "approve-more", "reject": "END"},
            }
        },
        "node 'acceptance': 'transitions.accept': node 'approve-more' transitions to 'CONTINUE', so"
        " only a budget transition can target it",
        id="decision-to-a-node-that-names-continue",
    ),
    pytest.param(
        "budget_transitions",
        {"start": "approve-more"},
        "start node 'approve-more' transitions to 'CONTINUE'",
        id="start-node-that-names-continue",
    ),
    pytest.param(
        "minimal",
        {"start": "CONTINUE", "nodes": {"CONTINUE": {"command": "true"}}},
        "node 'CONTINUE': 'CONTINUE' is reserved and cannot name a node",
        id="continue-as-node-name",
    ),
    pytest.param(
        "agents",
        {"nodes.plan.outcomes": ["CONTINUE"]},
        "node 'plan': 'CONTINUE' is reserved and cannot name an outcome",
        id="continue-as-outcome-name",
    ),
    pytest.param(
        "minimal_shared_settings",
        {"shared": 1},
        "'shared' must be a table",
        id="shared-not-a-table",
    ),
    pytest.param(
        "minimal_shared_settings",
        {"shared": {"verdict": 1}},
        "'shared.verdict' must be a table",
        id="shared-settings-not-a-table",
    ),
    *(
        pytest.param(
            "minimal_shared_settings",
            {"shared.verdict": {key: value}},
            f"[shared.verdict]: unknown key '{key}'",
            id=f"{key}-in-shared-settings",
        )
        for key, value in (
            ("use", "verdict"),
            ("transitions", {"pass": "END"}),
            ("budget", {"visits": 1}),
            ("map", ["check"]),
            ("limits", 1),
        )
    ),
    *(
        pytest.param(
            "minimal_shared_settings",
            {"shared.verdict": {key: value}},
            f"[shared.verdict]: '{key}' must be {shape}",
            id=f"{key}-of-the-wrong-shape-in-shared-settings",
        )
        for key, value, shape in (
            ("agent", "", "a non-empty string"),
            ("command", "", "a non-empty string"),
            ("script", "", "a non-empty string"),
            ("harness", 1, "a string"),
            ("model", 1, "a string"),
            ("effort", 1, "a string"),
            ("arguments", "--x", "a list of strings"),
            ("resume_arguments", "--x", "a list of strings"),
            ("outcomes", [], "a non-empty list of non-empty strings and tables"),
            ("read", [], SLOT_LIST_SHAPE),
            ("access", "cache", ACCESS_SHAPE),
            ("store", "a/b", SLOT_SHAPE),
        )
    ),
    *(
        pytest.param(
            "minimal_shared_settings",
            {"shared.verdict": table},
            f"[shared.verdict]: {rule}",
            id=case_id,
        )
        for case_id, table, rule in (
            (
                "exit-in-shared-settings-with-agent",
                {"agent": "planner", "outcomes": ["done", {"name": "fail", "exit": 1}]},
                "'outcomes': outcome entry 2: an agent node cannot declare 'exit'",
            ),
            (
                "string-entry-in-shared-settings-with-command",
                {"command": "true", "outcomes": ["pass"]},
                "'outcomes': outcome entry 1: a command node declares each outcome entry as a"
                " table",
            ),
            (
                "string-entry-in-shared-settings-with-script",
                {"script": "ghost", "outcomes": ["pass"]},
                "'outcomes': outcome entry 1: a command node declares each outcome entry as a"
                " table",
            ),
            (
                "reserved-outcome-in-shared-settings",
                {"outcomes": ["END"]},
                "'END' is reserved and cannot name an outcome",
            ),
            (
                "outcome-twice-in-shared-settings-without-a-kind",
                {"outcomes": ["pass", "pass"]},
                "'outcomes': outcome entry 2: outcome 'pass' is already declared",
            ),
            (
                "any-in-shared-settings-with-agent",
                {"agent": "planner", "outcomes": [{"name": "done", "any": "pass"}]},
                "'outcomes': outcome entry 1: an agent node cannot declare 'any'",
            ),
            (
                "all-in-shared-settings-with-command",
                {"command": "true", "outcomes": [{"name": "done", "exit": 0, "all": "pass"}]},
                "'outcomes': outcome entry 1: a command node cannot declare 'all'",
            ),
        )
    ),
    pytest.param(
        "minimal_shared_settings",
        {"nodes.check": {"use": "", "command": "true"}},
        "node 'check': 'use' must be a non-empty string",
        id="empty-use",
    ),
    pytest.param(
        "minimal_shared_settings",
        {"nodes.check": {"use": "ghost", "command": "true"}},
        "node 'check': 'use': the workflow declares no table [shared.ghost]",
        id="use-that-names-no-table",
    ),
    pytest.param(
        "agents",
        {
            "nodes.plan": {
                "use": "verdict",
                "agent": "planner",
                "outcomes": ["done"],
                "transitions": {"done": "END"},
            }
        },
        "node 'plan': 'use': the workflow declares no table [shared.verdict]",
        id="use-in-a-workflow-without-shared",
    ),
    *(
        pytest.param(
            "minimal_shared_settings",
            {"nodes.check": {"use": "verdict", **node}},
            f"node 'check': a {kind} node cannot declare 'use'",
            id=f"use-on-{kind}-node",
        )
        for kind, node in (
            ("map", {"map": ["lint"]}),
            ("gate", {"gate": "Ship it?"}),
            ("steer", {"steer": "Fix it, then resume."}),
        )
    ),
    *(
        pytest.param(
            "minimal_shared_settings",
            {"shared.verdict": table, "nodes.check": {"use": "verdict", **node}},
            f"node 'check': {rule}",
            id=case_id,
        )
        for case_id, table, node, rule in (
            (
                "command-node-with-string-entries-of-shared-settings",
                {"outcomes": ["pass", "fail"]},
                {"command": "true"},
                "'outcomes': outcome entry 1: a command node declares each outcome entry as a"
                " table",
            ),
            (
                "command-node-with-shared-settings-that-hold-agent",
                {"agent": "planner"},
                {"command": "true", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES},
                EXACTLY_ONE_KIND_MESSAGE,
            ),
            (
                "command-node-with-shared-settings-that-hold-agent-and-string-entries",
                {"agent": "planner", "outcomes": ["pass", "fail"]},
                {"command": "true"},
                EXACTLY_ONE_KIND_MESSAGE,
            ),
            (
                "agent-node-with-shared-settings-that-hold-command-and-exit-entries",
                {"command": "true", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES},
                {"agent": "planner"},
                EXACTLY_ONE_KIND_MESSAGE,
            ),
            (
                "script-node-with-shared-settings-that-hold-command",
                {"command": "true"},
                {"script": "ghost", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES},
                "'script': a node cannot declare both 'command' and 'script'",
            ),
            (
                "command-node-with-shared-settings-that-hold-model",
                {"model": "opus"},
                {"command": "true", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES},
                "a command node cannot declare 'model'",
            ),
        )
    ),
    pytest.param(
        "minimal_shared_settings",
        {
            "start": "checks",
            "shared.verdict": {"store": "result"},
            "nodes": {
                "checks": {
                    "map": ["lint", "typecheck"],
                    "outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "END"},
                },
                "lint": {
                    "use": "verdict",
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                },
                "typecheck": {
                    "use": "verdict",
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                },
            },
        },
        "node 'typecheck': 'store': slot 'result' is already declared by node 'lint', and map node"
        " 'checks' runs both in parallel",
        id="slot-of-shared-settings-declared-twice-in-one-fan-out",
    ),
    pytest.param(
        "minimal_shared_settings",
        {
            "shared.verdict": {"store": "result"},
            "nodes.check": {
                "command": "true",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "read": ["result"],
                "transitions": {"pass": "END", "fail": "END"},
            },
        },
        "node 'check': 'read': slot 'result' is declared by no node's 'store'",
        id="read-of-the-slot-of-unused-shared-settings",
    ),
    *(
        pytest.param(
            "fan",
            {
                "nodes.checks": {
                    "map": ["lint", "typecheck"],
                    "resolve": "all",
                    "transitions": PASS_AND_FAIL_TO_END,
                    **outcomes,
                }
            },
            f"node 'checks': {RESOLVE_MESSAGE}",
            id=case_id,
        )
        for case_id, outcomes in (
            (
                "resolve-on-map-node-with-outcomes",
                {"outcomes": MAP_PASS_AND_FAIL_OUTCOME_ENTRIES},
            ),
            ("resolve-on-map-node-without-outcomes", {}),
        )
    ),
    pytest.param(
        "minimal",
        {
            "nodes.check": {
                "command": "true",
                "resolve": 1,
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
        f"node 'check': {RESOLVE_MESSAGE}",
        id="resolve-on-command-node",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.outcomes": None},
        "node 'checks': a map node must declare a non-empty 'outcomes' list",
        id="map-node-without-outcomes",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.outcomes": ["pass", "fail"]},
        "node 'checks': 'outcomes': outcome entry 1: a map node declares each outcome entry as a"
        " table",
        id="map-node-with-string-outcome-entries",
    ),
    *(
        pytest.param(
            "fan",
            {
                "nodes.checks.outcomes": [
                    {"name": "pass", "all": "pass", key: value},
                    {"name": "fail"},
                ]
            },
            f"node 'checks': 'outcomes': outcome entry 1: a map node cannot declare '{key}'",
            id=f"{key}-on-map-node-outcome-entry",
        )
        for key, value in (("exit", 0), ("handoff", "none"), ("feedback", True))
    ),
    *(
        pytest.param(
            name,
            {node_path: {**node, "outcomes": [{**outcome_entry, key: "pass"}]}},
            f"node '{node_path.removeprefix('nodes.')}': 'outcomes': outcome entry 1:"
            f" {node_text} cannot declare '{key}'",
            id=f"{key}-on-{kind}-node-outcome-entry",
        )
        for key in ("any", "all")
        for kind, node_text, name, node_path, node, outcome_entry in (
            (
                "agent",
                "an agent node",
                "agents",
                "nodes.plan",
                {"agent": "planner"},
                {"name": "done"},
            ),
            (
                "command",
                "a command node",
                "minimal",
                "nodes.check",
                {"command": "true"},
                {"name": "pass", "exit": "catchall"},
            ),
            (
                "script",
                "a command node",
                "minimal",
                "nodes.check",
                {"script": "ghost"},
                {"name": "pass", "exit": "catchall"},
            ),
            ("gate", "a gate node", "gated", "nodes.approve", {"gate": "Ok?"}, {"name": "accept"}),
        )
    ),
    *(
        pytest.param(
            "fan",
            {"nodes.checks.outcomes": outcome_entries},
            f"node 'checks': 'outcomes': outcome entry {rule}",
            id=case_id,
        )
        for case_id, outcome_entries, rule in (
            (
                "any-and-all",
                [{"name": "pass", "any": "pass", "all": "pass"}, {"name": "fail"}],
                "1: declare only one of 'any' and 'all'",
            ),
            (
                "no-condition-before-the-last-outcome-entry",
                [{"name": "pass"}, {"name": "fail"}],
                "1: every outcome entry but the last holds 'any' or 'all'",
            ),
            (
                "condition-on-the-last-outcome-entry",
                [{"name": "pass", "all": "pass"}, {"name": "fail", "any": "fail"}],
                "2: the last outcome entry holds no 'any' and no 'all'",
            ),
            (
                "empty-list-of-any",
                [{"name": "pass", "any": []}, {"name": "fail"}],
                f"1: 'any' must be {CONDITION_VALUE_SHAPE}",
            ),
            (
                "number-of-all",
                [{"name": "pass", "all": 1}, {"name": "fail"}],
                f"1: 'all' must be {CONDITION_VALUE_SHAPE}",
            ),
        )
    ),
    pytest.param(
        "minimal_shared_settings",
        {
            "shared.verdict": {"outcomes": [{"name": "done", "any": "pass"}]},
            "nodes.check": {"use": "verdict", "agent": "planner"},
        },
        "node 'check': 'outcomes': outcome entry 1: an agent node cannot declare 'any'",
        id="any-of-shared-settings-without-a-kind-on-agent-node",
    ),
    pytest.param(
        "minimal",
        {"start": "FAILURE", "nodes": {"FAILURE": {"command": "true"}}},
        "node 'FAILURE': 'FAILURE' is reserved and cannot name a node",
        id="failure-as-node-name",
    ),
    *(
        pytest.param(
            name,
            overrides,
            f"node '{node_name}': 'FAILURE' is reserved and cannot name an outcome",
            id=f"failure-as-outcome-name-of-{kind}-node",
        )
        for kind, name, node_name, overrides in (
            ("agent", "agents", "plan", {"nodes.plan.outcomes": ["FAILURE"]}),
            (
                "command",
                "minimal",
                "check",
                {"nodes.check.outcomes": [{"name": "FAILURE", "exit": "catchall"}]},
            ),
            ("map", "fan", "checks", {"nodes.checks.outcomes": [{"name": "FAILURE"}]}),
            (
                "gate",
                "gated",
                "approve",
                {"nodes.approve": {"gate": "Ok?", "outcomes": ["FAILURE"]}},
            ),
        )
    ),
    pytest.param(
        "fan",
        {"nodes.checks.transitions": {"pass": "END"}},
        "node 'checks': missing a transition for outcome 'fail'",
        id="map-node-without-a-transition-for-an-outcome",
    ),
    *(
        pytest.param(
            name,
            {
                "nodes.checks.outcomes": outcome_entries,
                "nodes.checks.transitions": {
                    entry["name"]: "END" for entry in cast(list[dict[str, object]], outcome_entries)
                },
                **overrides,
            },
            f"node 'checks': 'outcomes': outcome entry {rule}",
            id=case_id,
        )
        for case_id, name, overrides, outcome_entries, rule in (
            (
                "any-of-a-name-that-no-branch-gives",
                "fan",
                {},
                [
                    {"name": "holds", "all": "pass"},
                    {"name": "other", "any": "stale"},
                    {"name": "else"},
                ],
                "2: 'any': no branch gives the outcome 'stale'",
            ),
            (
                "all-of-a-list-with-a-name-that-no-branch-gives",
                "fan",
                {},
                [{"name": "holds", "all": ["pass", "ghost", "stale"]}, {"name": "else"}],
                "1: 'all': no branch gives the outcome 'ghost'",
            ),
            (
                "all-of-a-name-that-no-branch-gives",
                "fan",
                {},
                [{"name": "holds", "all": "stale"}, {"name": "else"}],
                "1: 'all': no branch gives the outcome 'stale'",
            ),
            (
                "all-that-one-branch-cannot-meet",
                "review_fan",
                {},
                [{"name": "holds", "all": "stale"}, {"name": "else"}],
                "1: 'all': the branch 'lint' gives none of the names",
            ),
            (
                "all-that-two-branches-cannot-meet",
                "fan_agents",
                {
                    "nodes.checks.map": ["lint", "smoke", "review"],
                    "nodes.lint.outcomes": ["pass", "stale"],
                },
                [{"name": "holds", "all": "stale"}, {"name": "else"}],
                "1: 'all': the branch 'smoke' gives none of the names",
            ),
        )
    ),
    pytest.param(
        "fan",
        {"nodes.lint.outcomes": None},
        "node 'lint': a command node must declare a non-empty 'outcomes' list",
        id="fanned-out-node-without-outcomes",
    ),
    *(
        pytest.param("branch_values", overrides, message, id=case_id)
        for case_id, overrides, message in (
            (
                "two-branches-change-one-variable",
                {"nodes.typecheck.transitions.pass": [{"to": "END", "add": {"rounds": 1}}]},
                "node 'checks': branch 'lint' changes 'rounds', and branch 'typecheck' reads or"
                " changes it",
            ),
            (
                "branch-compares-with-a-variable-that-another-branch-changes",
                {"nodes.typecheck.transitions.pass": [{"to": "END", "sub": {"max_retries": 1}}]},
                "node 'checks': branch 'typecheck' changes 'max_retries', and branch 'lint' reads"
                " or changes it",
            ),
            (
                "branch-reads-the-visit-count-of-a-node-of-another-branch",
                {
                    "nodes.typecheck.transitions.pass": [
                        {"when": "lint.visits < 3", "to": "typecheck"},
                        {"to": "END"},
                    ]
                },
                "node 'checks': branch 'lint' changes 'lint.visits', and branch 'typecheck' reads"
                " or changes it",
            ),
            (
                "two-branches-change-one-visit-budget",
                {
                    "nodes.lint.transitions.pass": [
                        {"to": "END", "add": {"check": {"budget": {"visits": 1}}}}
                    ],
                    "nodes.typecheck.transitions.pass": [
                        {"to": "END", "add": {"check": {"budget": {"visits": 1}}}}
                    ],
                },
                "node 'checks': branch 'lint' changes 'check.budget.visits', and branch"
                " 'typecheck' reads or changes it",
            ),
            (
                "budget-transitions-of-two-branches-change-one-variable",
                {
                    "variables": {"rounds": 0, "max_retries": 2, "skips": 0},
                    "nodes.lint": {
                        "command": "true",
                        "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "fix"},
                        "budget": {
                            "visits": 2,
                            "transitions": {"visits": [{"to": "END", "add": {"skips": 1}}]},
                        },
                    },
                    "nodes.typecheck": {
                        "command": "true",
                        "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                        "budget": {
                            "visits": 2,
                            "transitions": {"visits": [{"to": "END", "add": {"skips": 1}}]},
                        },
                    },
                },
                "node 'checks': branch 'lint' changes 'skips', and branch 'typecheck' reads or"
                " changes it",
            ),
            (
                "budget-transition-compares-with-a-variable-that-another-branch-changes",
                {
                    "nodes.typecheck": {
                        "command": "true",
                        "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "END"},
                        "budget": {
                            "visits": 2,
                            "transitions": {
                                "visits": [
                                    {"when": "typecheck.visits < rounds", "to": "END"},
                                    {"to": "END"},
                                ]
                            },
                        },
                    },
                },
                "node 'checks': branch 'lint' changes 'rounds', and branch 'typecheck' reads or"
                " changes it",
            ),
            (
                "branch-changes-the-visit-budget-of-a-node-of-another-branch",
                {
                    "nodes.lint": {
                        "command": "true",
                        "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                        "transitions": {"pass": "END", "fail": "fix"},
                        "budget": {"visits": 2},
                    },
                    "nodes.typecheck.transitions.pass": [
                        {"to": "END", "add": {"lint": {"budget": {"visits": 1}}}}
                    ],
                },
                "node 'checks': branch 'typecheck' changes 'lint.budget.visits', and branch"
                " 'lint' reads or changes it",
            ),
        )
    ),
    *(
        pytest.param(
            "branch_values",
            {
                "nodes.typecheck.transitions.pass": [
                    {"to": "END", operation: {"budget": {"cost": 1}}}
                ]
            },
            "node 'typecheck': 'transitions.pass': transition entry 1:"
            f" '{operation}.budget.cost': a fanned-out node cannot change a limit",
            id=f"{operation}-of-a-limit-on-a-fanned-out-node",
        )
        for operation in ("add", "sub", "set")
    ),
]


def test_a_workflow_loads_when_no_branch_changes_a_value_that_another_branch_uses(
    project: Path,
) -> None:
    write_workflow(project, "branch_values")
    assert load_workflow("branch_values", Path())["nodes"]["checks"]["branches"] == {
        "lint": ["lint", "fix"],
        "typecheck": ["typecheck"],
    }


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param({"any": "stale"}, id="any-of-a-name-that-one-branch-gives"),
        pytest.param({"all": ["stale", "FAILURE"]}, id="all-with-failure"),
    ],
)
def test_a_condition_that_the_branches_can_meet_loads(
    project: Path, condition: dict[str, object]
) -> None:
    write_workflow(
        project,
        "review_fan",
        {
            "nodes.checks.outcomes": [{"name": "holds", **condition}, {"name": "else"}],
            "nodes.checks.transitions": {"holds": "END", "else": "END"},
        },
    )
    outcome_entries = load_workflow("review_fan", Path())["nodes"]["checks"]["outcomes"]
    assert [entry.name for entry in outcome_entries] == ["holds", "else"]


def test_a_node_and_an_outcome_named_escalate_load(project: Path) -> None:
    write_workflow(
        project,
        "agents",
        {
            "nodes": {
                "plan": {
                    "agent": "planner",
                    "outcomes": ["done", "ESCALATE"],
                    "transitions": {"done": "END", "ESCALATE": "ESCALATE"},
                },
                "ESCALATE": {
                    "command": "true",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": {"pass": "END", "fail": "END"},
                },
            }
        },
    )
    assert load_workflow("agents", Path())["nodes"] == {
        "plan": {
            "agent": "planner",
            "outcomes": (OutcomeEntry("done", "neutral"), OutcomeEntry("ESCALATE", "neutral")),
            "transitions": {"done": "END", "ESCALATE": "ESCALATE"},
            "budget": {},
        },
        "ESCALATE": {
            "command": "true",
            "transitions": {"pass": "END", "fail": "END"},
            "budget": {},
            "outcomes": PASS_AND_FAIL_LOADED_ENTRIES,
        },
    }


@pytest.mark.parametrize(("name", "overrides", "message"), INVALID_WORKFLOWS)
def test_invalid_workflow_names_node_and_rule(
    project: Path, name: str, overrides: dict[str, object] | None, message: str
) -> None:
    write_workflow(project, name, overrides)
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow(name, Path())
    assert str(excinfo.value) == f"{name}: {message}"


def test_a_node_with_a_visit_budget_loads_its_visits_and_its_budget_transition(
    project: Path,
) -> None:
    write_workflow(project, "spin")
    assert load_workflow("spin", project)["nodes"]["spin"]["budget"] == {
        "visits": 2,
        "transitions": {"visits": "END"},
    }


def test_an_agent_node_with_the_outcome_limit_and_its_transition_loads(project: Path) -> None:
    write_workflow(
        project,
        "rework",
        {
            "nodes.plan.outcomes": ["done", "LIMIT"],
            "nodes.plan.transitions": {"done": "END", "LIMIT": "END"},
        },
    )
    write_agent(project, "planner", PLANNER_DEFINITION)
    node_definition = load_workflow("rework", project)["nodes"]["plan"]
    assert node_definition["outcomes"] == (
        OutcomeEntry("done", "neutral"),
        OutcomeEntry("LIMIT", "neutral"),
    )
    assert node_definition["transitions"] == {"done": "END", "LIMIT": "END"}


def test_a_condition_compares_a_visit_count_with_a_visit_budget(project: Path) -> None:
    write_workflow(
        project,
        "value_names",
        {
            "nodes.check.transitions.pass": [
                {"when": "check.visits < check.budget.visits", "to": "checks"},
                {"to": "END"},
            ]
        },
    )
    transition = load_workflow("value_names", project)["nodes"]["check"]["transitions"]["pass"]
    assert isinstance(transition, list)
    assert [astuple(comparison) for comparison in transition[0].comparisons] == [
        ("check.visits", "<", "check.budget.visits")
    ]


@pytest.mark.parametrize(
    ("levels_with_definition", "level_of_found_definition"),
    [
        pytest.param(("target", "invocation"), "target", id="target-and-invocation"),
        pytest.param(("invocation", "home"), "invocation", id="invocation-and-home"),
        pytest.param(("home",), "home", id="home"),
        pytest.param((), None, id="no-level"),
    ],
)
def test_find_agent_definition_file_returns_the_file_of_the_strongest_level_that_holds_it(
    tmp_path: Path,
    project: Path,
    home: Path,
    levels_with_definition: tuple[str, ...],
    level_of_found_definition: str | None,
) -> None:
    target_directory = tmp_path / "target"
    base_directories = map_levels_to_base_directories(target_directory, project, home)
    for level in levels_with_definition:
        write_agent(base_directories[level], "planner", "You are the planner.")
    expected = (
        None
        if level_of_found_definition is None
        else base_directories[level_of_found_definition] / ".workgraph" / "agents" / "planner.md"
    )
    assert find_agent_definition_file("planner", target_directory) == expected


def test_list_workflows_reports_a_missing_agent_definition(project: Path) -> None:
    write_workflow(project, "agents")
    remove_agent(project, "planner")
    assert [astuple(listed_workflow) for listed_workflow in list_workflows(project)] == [
        (
            "agents",
            "target",
            build_workflow_path(project, "agents"),
            None,
            f"agents: {build_missing_agent_definition_message('plan', 'planner')}",
        )
    ]


def test_invalid_toml_names_the_file_and_the_rule(project: Path) -> None:
    write_workflow_text(project, "bad", "start =\n")
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow("bad", Path())
    assert str(excinfo.value) == "bad: invalid TOML: Invalid value (at line 1, column 8)"


@pytest.mark.parametrize(
    ("name", "node_name", "agent_name"),
    [("agents", "plan", "planner"), ("handoff_into_fan", "lint", "linter")],
)
def test_missing_agent_definition_is_a_load_error(
    project: Path, name: str, node_name: str, agent_name: str
) -> None:
    write_workflow(project, name)
    remove_agent(project, agent_name)
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow(name, Path())
    assert str(excinfo.value) == (
        f"{name}: {build_missing_agent_definition_message(node_name, agent_name)}"
    )


def test_missing_script_is_a_load_error(project: Path) -> None:
    write_workflow(
        project,
        "fan",
        {"nodes.lint": {"script": "ghost", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES}},
    )
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow("fan", Path())
    assert str(excinfo.value) == f"fan: node 'lint': {MISSING_SCRIPT_MESSAGE}"


@pytest.mark.parametrize(
    ("script_name", "script_text"),
    [
        pytest.param("check.sh", "#!/bin/sh\n", id="shell-script"),
        pytest.param("check.py", "#!/usr/bin/env python3\n", id="python-script"),
    ],
)
def test_a_script_file_that_is_not_executable_is_a_load_error(
    project: Path, script_name: str, script_text: str
) -> None:
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "script": script_name,
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
    )
    write_script(project, script_name, script_text)
    (project / ".workgraph" / "scripts" / script_name).chmod(0o644)
    with pytest.raises(WorkflowError) as error:
        load_workflow("minimal", project)
    assert str(error.value) == (
        "minimal: node 'check': 'script': script file"
        f" {project}/.workgraph/scripts/{script_name} is not executable"
    )


def test_a_script_of_the_target_level_that_is_not_executable_is_a_load_error(
    tmp_path: Path, project: Path, home: Path
) -> None:
    target_directory = tmp_path / "target"
    write_workflow(
        project,
        "minimal",
        {
            "nodes.check": {
                "script": "check.sh",
                "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
    )
    write_script(target_directory, "check.sh", "#!/bin/sh\n")
    (target_directory / ".workgraph" / "scripts" / "check.sh").chmod(0o644)
    write_script(home, "check.sh", "#!/bin/sh\n")
    with pytest.raises(WorkflowError) as error:
        load_workflow("minimal", target_directory)
    assert str(error.value) == (
        "minimal: node 'check': 'script': script file"
        f" {target_directory}/.workgraph/scripts/check.sh is not executable"
    )


@pytest.mark.parametrize(
    ("workflow_name", "node_name", "overrides"),
    [
        pytest.param(
            "minimal",
            "check",
            {
                "nodes.check": {
                    "script": "check",
                    "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES,
                    "transitions": PASS_AND_FAIL_TO_END,
                }
            },
            id="top-level-node",
        ),
        pytest.param(
            "fan",
            "lint",
            {"nodes.lint": {"script": "check", "outcomes": PASS_AND_FAIL_OUTCOME_ENTRIES}},
            id="fanned-out-node",
        ),
    ],
)
def test_a_script_value_without_its_extension_is_a_load_error(
    project: Path, workflow_name: str, node_name: str, overrides: dict[str, object]
) -> None:
    write_workflow(project, workflow_name, overrides)
    write_script(project, "check.py", "#!/usr/bin/env python3\n")
    with pytest.raises(WorkflowError) as error:
        load_workflow(workflow_name, project)
    assert str(error.value) == (
        f"{workflow_name}: node '{node_name}': 'script': script 'check' not found"
        f" in .workgraph/scripts {LEVELS_MESSAGE}"
    )
