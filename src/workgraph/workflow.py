"""Workflow discovery, loading, validation, and mermaid rendering."""

import math
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn, NotRequired, Required, TypedDict, TypeGuard, cast

from workgraph.harness import HARNESS_NAMES

END = "END"
LIMIT = "LIMIT"
ESCALATE = "ESCALATE"
RESERVED_NAMES = frozenset({END, LIMIT, ESCALATE})
AGENT_SETTINGS = ("harness", "model", "effort")
HARNESS_SETTINGS = {
    "allowed_tools": "claude",
    "sandbox": "codex",
    "web_search": "codex",
    "tools": "pi",
}
NODE_KINDS = ("agent", "command", "script", "map", "gate")
TIME_KEYS = ("time_soft", "time_hard")
BUDGET_KEYS = (*TIME_KEYS, "cost")
DURATION_PATTERN = re.compile(r"(\d+(?:\.\d+)?)([smh]?)")
DURATION_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600}
DEFINITION_SOURCES: tuple[str, str, str] = ("project", "home", "bundled")
NAME_LIST_SHAPE = "a non-empty list of distinct non-empty strings"
HARNESS_COMMAND_SHAPE = "a non-empty string or a non-empty list of non-empty strings"
SLOT_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
SLOT_CHARACTERS = "ASCII letters, digits, '_', and '-'"
SLOT_SHAPE = f"a non-empty string of {SLOT_CHARACTERS}"
SLOT_LIST_SHAPE = f"a non-empty list of distinct non-empty strings of {SLOT_CHARACTERS}"
SETTING_SHAPES = {
    "harness": "a string",
    "model": "a string",
    "effort": "a string",
    "allowed_tools": "a string",
    "sandbox": "a string",
    "tools": "a string",
    "web_search": "any value",
}
TOP_LEVEL_SHAPES = {
    "description": "a string",
    "start": "a non-empty string",
    "defaults": "a table",
    "nodes": "a table",
    "budget": "any value",  # _validate_budget checks it
}
NODE_SHAPES = {
    "agent": "a non-empty string",
    "command": "a non-empty string",
    "script": "a non-empty string",
    "gate": "a non-empty question",
    "map": NAME_LIST_SHAPE,
    "outcomes": NAME_LIST_SHAPE,
    "store": SLOT_SHAPE,
    "read": SLOT_LIST_SHAPE,
    "transitions": "a table",
    "limits": "a table",
    "resolve": "a string",
    **SETTING_SHAPES,
}
LIMITS_SHAPES = {"visits": "an integer of at least 1", "reset": "a string"}


def _is_non_empty_string(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _is_non_empty_string_list(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and len(value) > 0 and all(map(_is_non_empty_string, value))


def _is_name_list(value: object) -> bool:
    return _is_non_empty_string_list(value) and len(set(value)) == len(value)


def _is_harness_command(value: object) -> bool:
    return _is_non_empty_string(value) or _is_non_empty_string_list(value)


def _is_slot_name(value: object) -> bool:
    return isinstance(value, str) and SLOT_NAME_PATTERN.fullmatch(value) is not None


def _is_slot_list(value: object) -> bool:
    return _is_name_list(value) and all(_is_slot_name(item) for item in cast(list[str], value))


def _is_positive_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


SHAPE_CHECKS: dict[str, Callable[[object], bool]] = {
    "a string": lambda value: isinstance(value, str),
    "a non-empty string": _is_non_empty_string,
    "a non-empty question": _is_non_empty_string,
    "a table": lambda value: isinstance(value, dict),
    NAME_LIST_SHAPE: _is_name_list,
    HARNESS_COMMAND_SHAPE: _is_harness_command,
    SLOT_SHAPE: _is_slot_name,
    SLOT_LIST_SHAPE: _is_slot_list,
    "an integer of at least 1": _is_positive_integer,
    "any value": lambda value: True,
}


class WorkflowError(Exception):
    """A workflow failed to load or validate."""


class AgentSettings(TypedDict, total=False):
    """The agent and harness settings of [defaults] or of a node."""

    harness: str
    model: str
    effort: str
    allowed_tools: str
    sandbox: str
    tools: str
    web_search: object


class NodeLimits(TypedDict, total=False):
    """The limits table of a node."""

    visits: int
    reset: str


class Budget(TypedDict, total=False):
    """The time limits in seconds and the cost limit in USD."""

    time_soft: float
    time_hard: float
    cost: float


class NodeDefinition(AgentSettings, total=False):
    """A node as load_workflow returns it: every node holds transitions and limits."""

    agent: str
    command: str
    script: str
    script_path: str
    map: list[str]
    gate: str
    outcomes: list[str]
    store: str
    read: list[str]
    resolve: str
    transitions: Required[dict[str, str]]
    limits: Required[NodeLimits]


class WorkflowDefinition(TypedDict):
    """A validated workflow as load_workflow returns it."""

    description: NotRequired[str]
    start: str
    defaults: AgentSettings
    nodes: dict[str, NodeDefinition]
    budget: Budget


def load_workflow(workflow_name: str) -> WorkflowDefinition:
    """Find the workflow by name, parse it, validate every load-time rule, and normalize it."""
    path = _find_workflow_file(workflow_name)
    with path.open("rb") as file:
        try:
            workflow = tomllib.load(file)
        except tomllib.TOMLDecodeError as error:
            raise WorkflowError(f"{workflow_name}: invalid TOML: {error}") from error
    _validate_shapes(workflow_name, workflow)
    _validate_workflow(workflow_name, workflow)
    _validate_agent_definitions(workflow_name, workflow["nodes"])
    _resolve_script_paths(workflow_name, workflow["nodes"])
    workflow.setdefault("defaults", {})
    workflow.setdefault("budget", {})
    for node_definition in workflow["nodes"].values():
        node_definition.setdefault("limits", {})
        node_definition.setdefault("transitions", {})
    return cast(WorkflowDefinition, workflow)


def parse_duration(duration: object) -> float:
    """Return the seconds a duration denotes: a positive number, or a string with unit s, m, or h.

    parse_duration raises ValueError for any other input.
    """
    if isinstance(duration, int | float) and not isinstance(duration, bool):
        seconds = _convert_to_float_or_infinity(duration)
    elif isinstance(duration, str) and (match := DURATION_PATTERN.fullmatch(duration)):
        seconds = float(match[1]) * DURATION_UNITS[match[2]]
    else:
        raise ValueError(
            f"invalid duration {duration!r}: expected seconds or a number with unit s, m, or h"
        )
    if seconds <= 0:
        raise ValueError(f"invalid duration {duration!r}: must be positive")
    if not math.isfinite(seconds):
        raise ValueError(f"invalid duration {duration!r}: must be finite")
    return seconds


def parse_cost(cost: object) -> float:
    """Return the USD a cost denotes: a positive number, or its string form.

    parse_cost raises ValueError for any other input.
    """
    message = f"invalid cost {cost!r}: expected a positive USD number"
    if isinstance(cost, bool) or not isinstance(cost, int | float | str):
        raise ValueError(message)
    try:
        usd = float(cost) if isinstance(cost, str) else _convert_to_float_or_infinity(cost)
    except ValueError:
        raise ValueError(message) from None
    if not usd > 0:
        raise ValueError(message)
    if not math.isfinite(usd):
        raise ValueError(f"invalid cost {cost!r}: must be finite")
    return usd


def _convert_to_float_or_infinity(number: float) -> float:
    """Return float(number); an integer too large for a float gives the infinity of its sign."""
    try:
        return float(number)
    except OverflowError:
        return math.inf if number > 0 else -math.inf


def resolve_agent_settings(
    node_definition: NodeDefinition, defaults: AgentSettings
) -> dict[str, Any]:
    """Return the agent settings of a node: its own value, else the default."""
    settings = {key: node_definition.get(key, defaults.get(key)) for key in AGENT_SETTINGS}
    settings.update(
        (key, node_definition.get(key, defaults.get(key)))
        for key, owner in HARNESS_SETTINGS.items()
        if owner == settings["harness"] and (key in node_definition or key in defaults)
    )
    return settings


def render_mermaid(workflow: WorkflowDefinition) -> str:
    """Render a validated workflow as a bare mermaid flowchart.

    The start node is drawn as a stadium and a gate node as a hexagon so
    every viz style (unicode, ascii, mermaid) marks them.
    """
    start_node = workflow["start"]
    lines = ["flowchart TD", f"    {start_node}([{start_node}])"]
    for node_name, node_definition in workflow["nodes"].items():
        if "gate" in node_definition:
            lines.append(f"    {node_name}{{{{{node_name}}}}}")
        for fanned_out_node in node_definition.get("map", []):
            lines.append(f"    {node_name} --> {fanned_out_node}")
        for outcome, target in node_definition["transitions"].items():
            lines.append(f"    {node_name} -->|{outcome}| {target}")
    return "\n".join(lines)


def list_definition_directories() -> tuple[Path, Path, Path]:
    """Return where definitions resolve from, in order: invocation directory, home, package."""
    return (
        Path.cwd() / ".workgraph",
        Path.home() / ".workgraph",
        Path(__file__).parent / "definitions",
    )


def _find_definition_file(relative_path: str) -> Path | None:
    for definition_directory in list_definition_directories():
        path = definition_directory / relative_path
        if path.is_file():
            return path
    return None


def find_agent_definition_file(agent_name: str) -> Path | None:
    """Return the first agents/<agent_name>.md file across the definition directories, or None."""
    return _find_definition_file(f"agents/{agent_name}.md")


def find_script_file(script_name: str) -> Path | None:
    """Return the first scripts/<script_name>.py file across the definition directories, or None."""
    return _find_definition_file(f"scripts/{script_name}.py")


def describe_missing_agent_definition(node_name: str, agent_name: str) -> str:
    """Return the message for an agent node whose definition no directory holds."""
    return (
        f"node '{node_name}': agent definition '{agent_name}' not found in .workgraph/agents"
        " of the invocation directory or the home directory, nor among the bundled agents"
    )


@dataclass(frozen=True)
class ListedWorkflow:
    """A resolvable workflow: its name, the source of the file `run` uses, and its description or load error."""

    name: str
    source: str
    description: str | None
    error: str | None


def list_workflows() -> list[ListedWorkflow]:
    """Return every workflow name `run` resolves, sorted, each loaded from the file `run` uses."""
    sources_by_name: dict[str, str] = {}
    for source, definition_directory in zip(
        DEFINITION_SOURCES, list_definition_directories(), strict=True
    ):
        for path in (definition_directory / "workflows").glob("*.toml"):
            workflow_name = path.name.removesuffix(".toml")
            if workflow_name and path.is_file():
                sources_by_name.setdefault(workflow_name, source)
    listed_workflows = []
    for name, source in sorted(sources_by_name.items()):
        try:
            description = load_workflow(name).get("description")
        except WorkflowError as error:
            listed_workflows.append(ListedWorkflow(name, source, None, str(error)))
        else:
            listed_workflows.append(ListedWorkflow(name, source, description, None))
    return listed_workflows


def _find_workflow_file(workflow_name: str) -> Path:
    for definition_directory in list_definition_directories():
        path = definition_directory / "workflows" / f"{workflow_name}.toml"
        if path.is_file():
            return path
    raise WorkflowError(
        f"workflow '{workflow_name}' not found in a .workgraph/workflows directory of the"
        " invocation directory or the home directory, nor among the bundled workflows"
    )


def validate_table(
    message_prefix: str,
    table: dict[str, Any],
    field_shapes: dict[str, str],
    path_prefix: str = "",
    *,
    error_type: type[Exception] = WorkflowError,
) -> None:
    """Raise error_type unless the table holds only the fields of field_shapes, each of its shape."""
    for key, value in table.items():
        if key not in field_shapes:
            raise error_type(f"{message_prefix}unknown key '{path_prefix}{key}'")
        if not SHAPE_CHECKS[field_shapes[key]](value):
            raise error_type(f"{message_prefix}'{path_prefix}{key}' must be {field_shapes[key]}")


def _validate_shapes(workflow_name: str, workflow: dict[str, Any]) -> None:
    """Check the key set and the shapes of every table, and replace the budget with its limits."""
    prefix = f"{workflow_name}: "
    validate_table(prefix, workflow, TOP_LEVEL_SHAPES)
    nodes = workflow.get("nodes", {})
    validate_table(prefix, nodes, dict.fromkeys(nodes, "a table"), "nodes.")
    validate_table(f"{prefix}[defaults]: ", workflow.get("defaults", {}), SETTING_SHAPES)
    if "budget" in workflow:
        workflow["budget"] = _validate_budget(workflow_name, workflow["budget"])
    for node_name, node_definition in nodes.items():
        node_prefix = f"{prefix}node '{node_name}': "
        validate_table(node_prefix, node_definition, NODE_SHAPES)
        validate_table(node_prefix, node_definition.get("limits", {}), LIMITS_SHAPES, "limits.")
        transitions = node_definition.get("transitions", {})
        validate_table(
            node_prefix, transitions, dict.fromkeys(transitions, "a string"), "transitions."
        )


def _validate_agent_definitions(workflow_name: str, nodes: dict[str, Any]) -> None:
    for node_name, node_definition in nodes.items():
        agent_name = node_definition.get("agent")
        if agent_name is not None and find_agent_definition_file(agent_name) is None:
            message = describe_missing_agent_definition(node_name, agent_name)
            raise WorkflowError(f"{workflow_name}: {message}")


def _resolve_script_paths(workflow_name: str, nodes: dict[str, Any]) -> None:
    """Set script_path, the absolute path of the script, on every node with a script."""
    for node_name, node_definition in nodes.items():
        script_name = node_definition.get("script")
        if script_name is None:
            continue
        script_file = find_script_file(script_name)
        if script_file is None:
            raise WorkflowError(
                f"{workflow_name}: node '{node_name}': 'script': script '{script_name}' not found"
                " in .workgraph/scripts of the invocation directory or the home directory,"
                " nor among the bundled scripts"
            )
        node_definition["script_path"] = str(script_file.absolute())


def _validate_workflow(workflow_name: str, workflow: dict[str, Any]) -> None:
    nodes = workflow.get("nodes", {})
    start_node = workflow.get("start")
    if start_node is None:
        raise WorkflowError(f"{workflow_name}: missing top-level 'start'")
    if start_node not in nodes:
        raise WorkflowError(f"{workflow_name}: start node '{start_node}' does not exist")
    fanned_out_by = _collect_fanned_out(workflow_name, nodes)
    if start_node in fanned_out_by:
        raise WorkflowError(
            f"{workflow_name}: start node '{start_node}' is fanned out by map node '{fanned_out_by[start_node]}'"
        )
    defaults = workflow.get("defaults", {})
    for node_name, node_definition in nodes.items():
        _validate_node(workflow_name, nodes, defaults, fanned_out_by, node_name, node_definition)
    _validate_slots(workflow_name, nodes)


def _validate_slots(workflow_name: str, nodes: dict[str, NodeDefinition]) -> None:
    """Check that each slot has one writer and that every read slot has a writer."""
    writers: dict[str, str] = {}
    for node_name, node_definition in nodes.items():
        if "store" in node_definition:
            slot = node_definition["store"]
            if slot in writers:
                raise WorkflowError(
                    f"{workflow_name}: node '{node_name}': 'store': slot '{slot}'"
                    f" is already declared by node '{writers[slot]}'"
                )
            writers[slot] = node_name
    for node_name, node_definition in nodes.items():
        for slot in node_definition.get("read", []):
            if slot not in writers:
                raise WorkflowError(
                    f"{workflow_name}: node '{node_name}': 'read': slot '{slot}'"
                    " is declared by no node's 'store'"
                )


def _validate_budget(workflow_name: str, budget: dict[str, Any]) -> dict[str, float]:
    """Check the budget keys and return the time limits in seconds and the cost limit in USD."""
    if not isinstance(budget, dict):
        raise WorkflowError(f"{workflow_name}: [budget] must be a table")
    limits: dict[str, float] = {}
    for key, value in budget.items():
        if key not in BUDGET_KEYS:
            raise WorkflowError(f"{workflow_name}: [budget]: unknown key '{key}'")
        try:
            limits[key] = parse_cost(value) if key == "cost" else parse_duration(value)
        except ValueError as error:
            raise WorkflowError(f"{workflow_name}: [budget]: {key}: {error}") from error
    if limits.get("time_hard", math.inf) < limits.get("time_soft", 0):
        raise WorkflowError(f"{workflow_name}: [budget]: time_hard is below time_soft")
    return limits


def _collect_fanned_out(workflow_name: str, nodes: dict[str, NodeDefinition]) -> dict[str, str]:
    """Map each fanned-out node to its map node, checking the fan-out lists."""
    fanned_out_by: dict[str, str] = {}
    for node_name, node_definition in nodes.items():
        for fanned_out_node in node_definition.get("map", []):
            if fanned_out_node not in nodes:
                raise WorkflowError(
                    f"{workflow_name}: node '{node_name}': fanned-out node '{fanned_out_node}' does not exist"
                )
            for kind in ("map", "gate"):
                if kind in nodes[fanned_out_node]:
                    raise WorkflowError(
                        f"{workflow_name}: node '{node_name}': fanned-out node '{fanned_out_node}'"
                        f" is a {kind} node"
                    )
            if fanned_out_node in fanned_out_by:
                raise WorkflowError(
                    f"{workflow_name}: node '{node_name}': fanned-out node '{fanned_out_node}'"
                    f" is already fanned out by map node '{fanned_out_by[fanned_out_node]}'"
                )
            fanned_out_by[fanned_out_node] = node_name
    return fanned_out_by


def find_node_kind(node_definition: NodeDefinition) -> str:
    """Return the first entry of NODE_KINDS that the node definition declares; a script node is a command node."""
    if "script" in node_definition:
        return "command"
    return next(kind for kind in NODE_KINDS if kind in node_definition)


def _validate_node_name(node_name: str, fail: Callable[[str], NoReturn]) -> None:
    """Fail when the node name is reserved or ends with '#'."""
    if node_name in RESERVED_NAMES:
        fail(f"'{node_name}' is reserved and cannot name a node")
    if node_name.endswith("#"):
        fail("a node name cannot end with '#'")


def _validate_non_agent_node(
    node_definition: NodeDefinition, fail: Callable[[str], NoReturn]
) -> list[str]:
    """Check a command, script, map, or gate node and return its outcomes."""
    kind = find_node_kind(node_definition)
    if "outcomes" in node_definition:
        fail(f"a {kind} node cannot declare 'outcomes'")
    if "store" in node_definition:
        fail(f"a {kind} node cannot declare 'store'")
    if kind in ("map", "gate") and "read" in node_definition:
        fail(f"a {kind} node cannot declare 'read'")
    for setting in (*AGENT_SETTINGS, *HARNESS_SETTINGS):
        if setting in node_definition:
            fail(f"a {kind} node cannot declare '{setting}'")
    if kind == "map" and node_definition.get("resolve") not in ("any", "all"):
        fail("'resolve' must be 'any' or 'all'")
    if kind == "gate" and "limits" in node_definition:
        fail("a gate node cannot declare 'limits'")
    return ["accept", "reject"] if kind == "gate" else ["pass", "fail"]


def _validate_agent_node(
    node_definition: NodeDefinition,
    defaults: AgentSettings,
    fail: Callable[[str], NoReturn],
) -> list[str]:
    """Check an agent node and return its outcomes."""
    outcomes = node_definition.get("outcomes", [])
    if not outcomes:
        fail("an agent node must declare a non-empty 'outcomes' list")
    for outcome in outcomes:
        if outcome in RESERVED_NAMES:
            fail(f"'{outcome}' is reserved and cannot name an outcome")
    settings = resolve_agent_settings(node_definition, defaults)
    for setting in AGENT_SETTINGS:
        if settings[setting] is None:
            fail(f"'{setting}' is set neither on the node nor in [defaults]")
    harness = settings["harness"]
    if harness not in HARNESS_NAMES:
        accepted = ", ".join(repr(name) for name in HARNESS_NAMES)
        fail(f"harness '{harness}' is not supported; accepted: {accepted}")
    for setting, owner in HARNESS_SETTINGS.items():
        if setting in node_definition and harness != owner:
            fail(f"'{setting}' belongs to harness '{owner}', but the node uses '{harness}'")
    return outcomes


def _validate_fanned_out_node(
    node_definition: NodeDefinition,
    outcomes: list[str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Check the limits, the pass outcome, and the transitions of a fanned-out node."""
    if "limits" in node_definition:
        fail("a fanned-out node cannot declare 'limits'")
    if "pass" not in outcomes:
        fail("a fanned-out node must have 'pass' in its outcomes")
    for outcome, target in node_definition.get("transitions", {}).items():
        if outcome not in outcomes:
            fail(f"transition key '{outcome}' is not an outcome of the node")
        if target != ESCALATE:
            fail(f"'transitions.{outcome}': a fanned-out node can transition only to '{ESCALATE}'")


def _validate_reset_and_transitions(
    node_definition: NodeDefinition,
    outcomes: list[str],
    nodes: dict[str, NodeDefinition],
    fanned_out_by: dict[str, str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Check the reset outcome and the transitions of a node that is not fanned out."""
    limits = node_definition.get("limits", {})
    if "reset" in limits:
        if "visits" not in limits:
            fail("'reset' requires 'visits' in the same limits table")
        if limits["reset"] not in outcomes:
            fail(f"reset outcome '{limits['reset']}' is not an outcome of the node")
    transitions = node_definition.get("transitions", {})
    for outcome in outcomes:
        if outcome not in transitions:
            fail(f"missing a transition for outcome '{outcome}'")
    for transition_key, target in transitions.items():
        if transition_key != LIMIT and transition_key not in outcomes:
            fail(f"transition key '{transition_key}' is not an outcome of the node")
        if target == ESCALATE:
            if transition_key == LIMIT:
                fail(
                    f"'transitions.LIMIT': a LIMIT transition cannot target '{ESCALATE}';"
                    " omit it to escalate at the visit limit"
                )
            if "gate" in node_definition:
                fail(
                    f"'transitions.{transition_key}': a gate node cannot transition to '{ESCALATE}'"
                )
        elif target != END and target not in nodes:
            fail(f"transition target '{target}' does not exist")
        if target in fanned_out_by:
            fail(
                f"transition target '{target}' is fanned out by map node '{fanned_out_by[target]}'"
            )


def _validate_node(
    workflow_name: str,
    nodes: dict[str, NodeDefinition],
    defaults: AgentSettings,
    fanned_out_by: dict[str, str],
    node_name: str,
    node_definition: NodeDefinition,
) -> None:
    def fail(rule: str) -> NoReturn:
        raise WorkflowError(f"{workflow_name}: node '{node_name}': {rule}")

    _validate_node_name(node_name, fail)
    if "command" in node_definition and "script" in node_definition:
        fail("'script': a node cannot declare both 'command' and 'script'")
    if sum(kind in node_definition for kind in NODE_KINDS) != 1:
        fail("declare exactly one of 'agent', 'command', 'script', 'map', or 'gate'")
    if "agent" not in node_definition:
        outcomes = _validate_non_agent_node(node_definition, fail)
    else:
        outcomes = _validate_agent_node(node_definition, defaults, fail)
    if node_name in fanned_out_by:
        _validate_fanned_out_node(node_definition, outcomes, fail)
        return
    _validate_reset_and_transitions(node_definition, outcomes, nodes, fanned_out_by, fail)
