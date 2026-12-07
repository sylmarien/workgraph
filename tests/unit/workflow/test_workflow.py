"""Tests for workflow discovery, loading, and validation."""

import math
from dataclasses import astuple
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from tests.util.paths import WORKFLOW_CONFIGS_DIR
from tests.util.workflow_files import (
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
    WorkflowError,
    find_agent_definition_file,
    find_node_kind,
    list_levels,
    list_workflows,
    load_workflow,
    parse_cost,
    parse_duration,
    render_mermaid,
    resolve_access,
    resolve_agent_settings,
)

VALID_MERMAID = """\
flowchart TD
    implement([implement])
    implement -->|done| test
    implement -->|LIMIT| END
    test -->|pass| review
    test -->|fail| implement
    review -->|approved| END
    review -->|changes_requested| implement"""

LEVELS_MESSAGE = "of the target directory, the invocation directory, or the home directory"


def test_valid_workflow_renders_expected_mermaid(project: Path) -> None:
    write_workflow(project, "valid")
    assert render_mermaid(load_workflow("valid", Path())) == VALID_MERMAID


@pytest.mark.parametrize("harness_name", ["claude", "codex", "pi", "copilot", "amp"])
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
    } == {"plan": None, "build": "codex", "review": "pi", "document": "copilot", "ship": "amp"}


FAN_MERMAID = """\
flowchart TD
    checks([checks])
    checks --> lint
    checks --> typecheck
    checks -->|pass| END
    checks -->|fail| END"""


def test_map_workflow_renders_fan_out_edges(project: Path) -> None:
    write_workflow(project, "fan")
    assert render_mermaid(load_workflow("fan", Path())) == FAN_MERMAID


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
        for harness_name in ("claude", "codex", "pi", "copilot", "amp")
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


@pytest.mark.parametrize(
    ("name", "node_name", "kind", "key"),
    [
        *(("command_node_with_agent_keys", "check", "command", key) for key in AGENT_KEYS),
        *(("script_node_with_agent_keys", "check", "command", key) for key in AGENT_KEYS),
        *(("map_node_with_agent_keys", "checks", "map", key) for key in AGENT_KEYS),
        *(("gate_node_with_agent_keys", "approve", "gate", key) for key in (*AGENT_KEYS, "limits")),
    ],
)
def test_non_agent_node_rejects_agent_keys(
    project: Path, name: str, node_name: str, kind: str, key: str
) -> None:
    node_keys = (*AGENT_KEYS, "limits") if kind == "gate" else AGENT_KEYS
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
    ],
)
def test_store_and_read_load_on_agent_and_command_nodes(
    project: Path, name: str, node_name: str, store: str | None, read: list[str] | None
) -> None:
    write_workflow(project, name)
    node_definition = load_workflow(name, Path())["nodes"][node_name]
    assert node_definition.get("store") == store
    assert node_definition.get("read") == read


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
    node_definition = NodeDefinition(command="true", transitions={}, limits={})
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
    node_definition = NodeDefinition(agent="planner", outcomes=["done"], transitions={}, limits={})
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
    node_definition = NodeDefinition(agent="planner", outcomes=["done"], transitions={}, limits={})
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
        {"nodes.check": {"script": "probe.sh", "transitions": {"pass": "END", "fail": "check"}}},
    )
    node_definition = load_workflow("minimal", Path())["nodes"]["check"]
    assert node_definition == {
        "script": "probe.sh",
        "script_path": str(project / ".workgraph" / "scripts" / "probe.sh"),
        "limits": {},
        "transitions": {"pass": "END", "fail": "check"},
    }
    assert find_node_kind(node_definition) == "command"


def test_a_fanned_out_script_node_loads_with_the_path_of_its_script(project: Path) -> None:
    write_script(project, "probe.sh", "#!/bin/sh\n")
    write_workflow(project, "fan", {"nodes.lint": {"script": "probe.sh"}})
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
        {"nodes.check": {"script": "check.sh", "transitions": PASS_AND_FAIL_TO_END}},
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


def test_loaded_workflow_holds_empty_optional_tables(project: Path) -> None:
    write_workflow(project, "fan")
    workflow = load_workflow("fan", Path())
    assert workflow["defaults"] == {}
    assert workflow["budget"] == {}
    assert workflow["nodes"]["lint"] == {"command": "true", "limits": {}, "transitions": {}}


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
    ("value", "value_text"),
    [(float("nan"), "nan"), (-(10**400), "-1" + "0" * 400)],
    ids=["nan", "negative-overflow"],
)
def test_parse_cost_rejects_a_number_that_is_not_positive(value: object, value_text: str) -> None:
    with pytest.raises(ValueError) as error:
        parse_cost(value)
    assert str(error.value) == f"invalid cost {value_text}: expected a positive USD number"


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_parse_cost_rejects_a_string_that_is_not_a_positive_number(value: str) -> None:
    with pytest.raises(ValueError) as error:
        parse_cost(value)
    assert str(error.value) == f"invalid cost '{value}': expected a positive USD number"


@pytest.mark.parametrize(
    ("value", "value_text"),
    [(math.inf, "inf"), ("inf", "'inf'"), ("1e400", "'1e400'"), (10**400, "1" + "0" * 400)],
    ids=["infinity", "infinity-string", "overflow-string", "integer-overflow"],
)
def test_parse_cost_rejects_non_finite_input(value: object, value_text: str) -> None:
    with pytest.raises(ValueError) as error:
        parse_cost(value)
    assert str(error.value) == f"invalid cost {value_text}: must be finite"


SLOT_SHAPE = "a non-empty string of ASCII letters, digits, '_', and '-'"
ACCESS_SHAPE = "a list of non-empty strings of ASCII letters, digits, '_', and '-'"
SLOT_LIST_SHAPE = (
    "a non-empty list of distinct non-empty strings of ASCII letters, digits, '_', and '-'"
)

EXACTLY_ONE_KIND_MESSAGE = "declare exactly one of 'agent', 'command', 'script', 'map', or 'gate'"
PASS_AND_FAIL_TO_END = {"pass": "END", "fail": "END"}
MISSING_SCRIPT_MESSAGE = (
    f"'script': script 'ghost' not found in .workgraph/scripts {LEVELS_MESSAGE}"
)
CLAUDE_TABLE = {"model": "opus", "effort": "high"}
PLAN_NODE = {"agent": "planner", "outcomes": ["done"], "transitions": {"done": "END"}}
VALUES_THAT_ARE_NOT_A_LIST_OF_STRINGS = ("--x", ["--x", 1], [["--x"]])

INVALID_WORKFLOWS = [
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
        "node_named_limit",
        None,
        "node 'LIMIT': 'LIMIT' is reserved and cannot name a node",
        id="limit-as-node-name",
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
        {"nodes.plan.outcomes": ["LIMIT"]},
        "node 'plan': 'LIMIT' is reserved and cannot name an outcome",
        id="limit-as-outcome-name",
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
        "'claude', 'codex', 'pi', 'copilot', 'amp'",
        id="unsupported-harness",
    ),
    pytest.param(
        "agents",
        {"defaults.harness": "access"},
        "node 'plan': harness 'access' is not supported; accepted: "
        "'claude', 'codex', 'pi', 'copilot', 'amp'",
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
        "minimal",
        {"nodes.check.transitions.fail": "LIMIT"},
        "node 'check': transition target 'LIMIT' does not exist",
        id="limit-as-transition-target",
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
        {"nodes.checks.resolve": "some"},
        "node 'checks': 'resolve' must be 'any' or 'all'",
        id="invalid-resolve",
    ),
    pytest.param(
        "fan",
        {"nodes.checks.resolve": None},
        "node 'checks': 'resolve' must be 'any' or 'all'",
        id="missing-resolve",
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
    pytest.param(
        "transitions_on_fanned_out_node",
        None,
        "node 'lint': 'transitions.pass': a fanned-out node can transition only to 'ESCALATE'",
        id="transitions-on-fanned-out-node",
    ),
    pytest.param(
        "minimal",
        {"start": "ESCALATE", "nodes": {"ESCALATE": {"command": "true"}}},
        "node 'ESCALATE': 'ESCALATE' is reserved and cannot name a node",
        id="escalate-as-node-name",
    ),
    pytest.param(
        "agents",
        {"nodes.plan.outcomes": ["ESCALATE"]},
        "node 'plan': 'ESCALATE' is reserved and cannot name an outcome",
        id="escalate-as-outcome-name",
    ),
    pytest.param(
        "minimal",
        {"nodes.check.transitions": {"pass": "END", "fail": "END", "ESCALATE": "END"}},
        "node 'check': transition key 'ESCALATE' is not an outcome of the node",
        id="escalate-as-transition-key",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.transitions.LIMIT": "ESCALATE"},
        "node 'spin': 'transitions.LIMIT': a LIMIT transition cannot target 'ESCALATE';"
        " omit it to escalate at the visit limit",
        id="limit-to-escalate",
    ),
    pytest.param(
        "gated",
        {"nodes.approve.transitions.reject": "ESCALATE"},
        "node 'approve': 'transitions.reject': a gate node cannot transition to 'ESCALATE'",
        id="gate-to-escalate",
    ),
    pytest.param(
        "fan",
        {"nodes.lint": {"command": "true", "transitions": {"fail": "checks"}}},
        "node 'lint': 'transitions.fail': a fanned-out node can transition only to 'ESCALATE'",
        id="fanned-out-transition-to-a-node",
    ),
    pytest.param(
        "fan",
        {"nodes.lint": {"command": "true", "transitions": {"stale": "ESCALATE"}}},
        "node 'lint': transition key 'stale' is not an outcome of the node",
        id="fanned-out-transition-key-not-an-outcome",
    ),
    pytest.param(
        "limits_on_fanned_out_node",
        None,
        "node 'lint': a fanned-out node cannot declare 'limits'",
        id="limits-on-fanned-out-node",
    ),
    pytest.param(
        "spin_with_reset",
        {"nodes.spin.limits.visits": None},
        "node 'spin': 'reset' requires 'visits' in the same limits table",
        id="reset-without-visits",
    ),
    pytest.param(
        "spin_with_reset",
        {"nodes.spin.limits.reset": "done"},
        "node 'spin': reset outcome 'done' is not an outcome of the node",
        id="reset-outcome-not-in-outcome-set",
    ),
    pytest.param(
        "handoff_into_fan",
        {"nodes.lint.outcomes": ["done"]},
        "node 'lint': a fanned-out node must have 'pass' in its outcomes",
        id="fanned-out-node-without-pass",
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
            "node 'plan': 'outcomes' must be a non-empty list of distinct non-empty strings",
            id=f"outcomes-{outcomes!r}",
        )
        for outcomes in ("done", ["done", 1], ["done", ""], ["done", "done"], [["done"]])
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
        "fan",
        {"nodes.checks.resolve": 1},
        "node 'checks': 'resolve' must be a string",
        id="non-string-resolve",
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
                "resolve": "all",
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
            {"nodes.check": {"script": script, "transitions": PASS_AND_FAIL_TO_END}},
            "node 'check': 'script' must be a non-empty string",
            id=f"script-{script!r}",
        )
        for script in ("", 1)
    ),
    pytest.param(
        "minimal",
        {"nodes.check": {"script": "ghost", "transitions": PASS_AND_FAIL_TO_END}},
        f"node 'check': {MISSING_SCRIPT_MESSAGE}",
        id="missing-script",
    ),
    pytest.param(
        "minimal",
        {
            "nodes.check": {
                "script": "probe.sh",
                "outcomes": ["pass", "fail"],
                "transitions": PASS_AND_FAIL_TO_END,
            }
        },
        "node 'check': a command node cannot declare 'outcomes'",
        id="outcomes-on-script-node",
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
        "node 'check': 'transitions.fail' must be a string",
        id="non-string-transition-target",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.limits": 5},
        "node 'spin': 'limits' must be a table",
        id="scalar-limits",
    ),
    pytest.param(
        "spin",
        {"nodes.spin.limits": {"visit": 3}},
        "node 'spin': unknown key 'limits.visit'",
        id="unknown-limits-key",
    ),
    *(
        pytest.param(
            "spin",
            {"nodes.spin.limits.visits": visits},
            "node 'spin': 'limits.visits' must be an integer of at least 1",
            id=f"visits-{visits!r}",
        )
        for visits in ("3", True, 0, 2.5)
    ),
    pytest.param(
        "spin_with_reset",
        {"nodes.spin.limits.reset": 1},
        "node 'spin': 'limits.reset' must be a string",
        id="non-string-reset",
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
    pytest.param(
        "store",
        {"nodes.check": {"command": "true", "store": "probe"}},
        "node 'check': a command node cannot declare 'store'",
        id="store-on-command-node",
    ),
    pytest.param(
        "store_fan",
        {"nodes.probe": {"command": "true", "store": "probe"}},
        "node 'probe': a command node cannot declare 'store'",
        id="store-on-fanned-out-command-node",
    ),
    *(
        pytest.param(
            "store_fan",
            {"nodes.review": {"map": ["critique", "audit", "probe"], "resolve": "all", key: value}},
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
        "store",
        {"nodes.plan.store": "brief"},
        "node 'plan': 'store': slot 'brief' is already declared by node 'design'",
        id="slot-declared-twice",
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
]


@pytest.mark.parametrize(
    ("name", "node_name", "overrides"),
    [
        (
            "agents",
            "plan",
            {
                "nodes.plan.outcomes": ["done", "stale"],
                "nodes.plan.transitions": {"done": "END", "stale": "ESCALATE"},
            },
        ),
        ("minimal", "check", {"nodes.check.transitions.fail": "ESCALATE"}),
        ("fan", "checks", {"nodes.checks.transitions.fail": "ESCALATE"}),
    ],
)
def test_an_outcome_may_route_to_escalate(
    project: Path, name: str, node_name: str, overrides: dict[str, object]
) -> None:
    write_workflow(project, name, overrides)
    assert "ESCALATE" in load_workflow(name, Path())["nodes"][node_name]["transitions"].values()


def test_a_fanned_out_node_with_escalate_transitions_loads(project: Path) -> None:
    write_workflow(project, "escalating_fan")
    nodes = load_workflow("escalating_fan", Path())["nodes"]
    assert nodes["review"]["transitions"] == {"stale": "ESCALATE"}
    assert nodes["lint"]["transitions"] == {}


@pytest.mark.parametrize(("name", "overrides", "message"), INVALID_WORKFLOWS)
def test_invalid_workflow_names_node_and_rule(
    project: Path, name: str, overrides: dict[str, object] | None, message: str
) -> None:
    write_workflow(project, name, overrides)
    with pytest.raises(WorkflowError) as excinfo:
        load_workflow(name, Path())
    assert str(excinfo.value) == f"{name}: {message}"


def test_a_node_with_a_reset_outcome_loads_with_its_limits(project: Path) -> None:
    write_workflow(project, "spin_with_reset")
    assert load_workflow("spin_with_reset", project)["nodes"]["spin"]["limits"] == {
        "visits": 2,
        "reset": "fail",
    }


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
    write_workflow(project, "fan", {"nodes.lint": {"script": "ghost"}})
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
        {"nodes.check": {"script": script_name, "transitions": PASS_AND_FAIL_TO_END}},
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
        {"nodes.check": {"script": "check.sh", "transitions": PASS_AND_FAIL_TO_END}},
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
            {"nodes.check": {"script": "check", "transitions": PASS_AND_FAIL_TO_END}},
            id="top-level-node",
        ),
        pytest.param("fan", "lint", {"nodes.lint": {"script": "check"}}, id="fanned-out-node"),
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
