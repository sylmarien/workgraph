"""Workflow discovery, loading, validation, and mermaid rendering."""

import math
import operator
import os
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NoReturn, NotRequired, Required, TypedDict, cast

from workgraph.harness.harness import HARNESS_NAMES
from workgraph.validation import (
    ACCESS_SHAPE,
    ASCII_NAME_SHAPE,
    EXIT_SHAPE,
    HANDOFF_MODE_SHAPE,
    NAME_LIST_SHAPE,
    OUTCOME_LIST_SHAPE,
    SLOT_LIST_SHAPE,
    STRING_OR_STRING_LIST_SHAPE,
    TONE_SHAPE,
    TRANSITION_SHAPE,
    VARIABLE_NAME_SHAPE,
    is_variable_name,
    validate_table,
)

END = "END"
CONTINUE = "CONTINUE"
# The name in a condition that stands for a branch that a failure ended.
FAILURE = "FAILURE"
_RESERVED_NAMES = frozenset({END, CONTINUE, FAILURE})
# The keys of the condition of an outcome entry.
_QUANTIFIERS: tuple[Literal["any", "all"], ...] = ("any", "all")
COMPARISON_OPERATORS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_AGENT_SETTINGS = ("harness", "model", "effort", "arguments", "resume_arguments")
_NODE_KINDS = ("agent", "command", "script", "map", "gate", "steer")
_NODE_KINDS_WITHOUT_PROCESS = ("map", "gate", "steer")
_TIME_KEYS = ("time_soft", "time_hard")
_BUDGET_KEYS = (*_TIME_KEYS, "cost")
SPENT_AMOUNT_NAMES = ("spent_time", "spent_cost")
# The words of a condition that no variable can be named.
_CONDITION_WORDS = (*SPENT_AMOUNT_NAMES, "and")
_DURATION_PATTERN = re.compile(r"(\d+(?:\.\d+)?)([smhd]?)")
_DURATION_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
_DIGITS_PATTERN = re.compile(r"\d+")
_HARNESS_TABLE_SHAPES = {
    "model": "a string",
    "effort": "a string",
    "arguments": "a list of strings",
    "resume_arguments": "a list of strings",
}
_DEFAULTS_SHAPES = {
    "harness": "a string",
    "access": ACCESS_SHAPE,
    **dict.fromkeys(HARNESS_NAMES, "a table"),
}
_TOP_LEVEL_SHAPES = {
    "description": "a string",
    "start": "a non-empty string",
    "defaults": "a table",
    "nodes": "a table",
    "shared": "a table",
    "budget": "any value",  # _validate_budget checks it
    "variables": "any value",  # _validate_variables checks it
}
_SHARED_SETTINGS_SHAPES = {
    "agent": "a non-empty string",
    "command": "a non-empty string",
    "script": "a non-empty string",
    "outcomes": OUTCOME_LIST_SHAPE,
    "store": ASCII_NAME_SHAPE,
    "read": SLOT_LIST_SHAPE,
    "harness": "a string",
    **_HARNESS_TABLE_SHAPES,
    "access": ACCESS_SHAPE,
}
_NODE_SHAPES = {
    **_SHARED_SETTINGS_SHAPES,
    "use": "a non-empty string",
    "gate": "a non-empty question",
    "steer": "a non-empty string",
    "map": NAME_LIST_SHAPE,
    "transitions": "a table",
    "budget": "a table",
}
_OUTCOME_ENTRY_SHAPES = {
    "name": "a non-empty string",
    "tone": TONE_SHAPE,
    "exit": EXIT_SHAPE,
    "handoff": HANDOFF_MODE_SHAPE,
    "feedback": "a boolean",
    "any": STRING_OR_STRING_LIST_SHAPE,
    "all": STRING_OR_STRING_LIST_SHAPE,
}
# The outcome entry keys that the node kind of an outcome rule refuses.
_REFUSED_OUTCOME_ENTRY_KEYS: dict[str, tuple[str, ...]] = {
    "agent": ("exit", "handoff", "feedback", *_QUANTIFIERS),
    "command": ("feedback", *_QUANTIFIERS),
    "map": ("exit", "handoff", "feedback"),
    "gate": ("exit", "handoff", *_QUANTIFIERS),
    "other": (),
}
_NODE_BUDGET_SHAPES = {"visits": "an integer of at least 1", "transitions": "a table"}
_NODE_BUDGET_TRANSITION_SHAPES = {"visits": TRANSITION_SHAPE}
# The operations of a transition entry, in the order in which workgraph applies them.
_VALUE_CHANGE_OPERATIONS = ("add", "sub", "set")
_TRANSITION_ENTRY_SHAPES = {
    "to": "a non-empty string",
    "when": "a non-empty string",
    **dict.fromkeys(_VALUE_CHANGE_OPERATIONS, "a table"),
}


class WorkflowError(Exception):
    """A workflow failed to load or validate."""


class _HarnessTable(TypedDict, total=False):
    """The model, the effort, and the argument lists of one harness: [defaults.<harness>]."""

    model: str
    effort: str
    arguments: list[str]
    resume_arguments: list[str]


class _Defaults(TypedDict, total=False):
    """The [defaults] table: the harness, the access, and a harness table for each harness."""

    harness: str
    access: list[str]
    claude: _HarnessTable
    codex: _HarnessTable
    pi: _HarnessTable
    copilot: _HarnessTable
    amp: _HarnessTable
    antigravity: _HarnessTable


class _AgentSettings(_HarnessTable, total=False):
    """The harness, the access, and the harness table keys of a node."""

    harness: str
    access: list[str]


class _NodeBudget(TypedDict, total=False):
    """The budget table of a node: its visit budget and its budget transition."""

    visits: int
    transitions: dict[str, "str | list[TransitionEntry]"]


class _Budget(TypedDict, total=False):
    """The time limits in seconds and the cost limit in USD."""

    time_soft: float
    time_hard: float
    cost: float


class NodeDefinition(_AgentSettings, total=False):
    """A node as load_workflow returns it: every node holds transitions, budget, and outcomes."""

    agent: str
    command: str
    script: str
    script_path: str
    map: list[str]
    # The nodes of each branch of a map node, by the first node of the branch.
    branches: dict[str, list[str]]
    gate: str
    steer: str
    outcomes: Required[tuple["OutcomeEntry", ...]]
    store: str
    read: list[str]
    transitions: Required[dict[str, "str | list[TransitionEntry]"]]
    budget: Required[_NodeBudget]


@dataclass(frozen=True)
class OutcomeCondition:
    """The condition of an outcome entry of a map node: any or all, and the outcome names."""

    quantifier: Literal["any", "all"]
    outcome_names: tuple[str, ...]


@dataclass(frozen=True)
class OutcomeEntry:
    """One outcome of a node: its name and tone, and for a command node its exit codes and handoff.

    exit_codes holds the exit codes of a command node entry in declaration order, or "catchall" on
    its catch-all entry. handoff is the handoff value of a command node entry, else None.
    requires_feedback is true for a decision that requires `--feedback`. Only an outcome entry of a
    map node holds a condition.
    """

    name: str
    tone: str
    exit_codes: tuple[int, ...] | Literal["catchall"] = ()
    handoff: str | None = None
    requires_feedback: bool = False
    condition: OutcomeCondition | None = None


# The outcome entries that a gate or steer node without `outcomes` gets.
_DEFAULT_OUTCOME_ENTRIES: dict[str, tuple[OutcomeEntry, ...]] = {
    "gate": (
        OutcomeEntry("accept", "success"),
        OutcomeEntry("reject", "attention", requires_feedback=True),
    ),
    "steer": (),
}


@dataclass(frozen=True)
class ValueChange:
    """One add, sub, or set of a limit, a variable, a visit count, or a visit budget."""

    operation: str
    name: str
    amount: float


@dataclass(frozen=True)
class Comparison:
    """One comparison of a condition: a value of the run, an operator, and a threshold."""

    value_name: str
    operator: str
    threshold: float | str


@dataclass(frozen=True)
class TransitionEntry:
    """One entry of a transition list: its target, its condition, and its value changes."""

    target: str
    condition: str | None
    comparisons: tuple[Comparison, ...]
    value_changes: tuple[ValueChange, ...]


class WorkflowDefinition(TypedDict):
    """A validated workflow as load_workflow returns it."""

    description: NotRequired[str]
    start: str
    defaults: _Defaults
    nodes: dict[str, NodeDefinition]
    budget: _Budget
    budget_transitions: dict[str, "str | list[TransitionEntry]"]
    variables: dict[str, float]
    path: str


def load_workflow(workflow_name: str, target_directory: Path) -> WorkflowDefinition:
    """Find the workflow by name in the levels of the target directory, parse it, validate it, and normalize it."""
    path = _find_workflow_file(workflow_name, target_directory)
    with path.open("rb") as file:
        try:
            workflow = tomllib.load(file)
        except tomllib.TOMLDecodeError as error:
            raise WorkflowError(f"{workflow_name}: invalid TOML: {error}") from error
    _validate_shapes(workflow_name, workflow)
    _validate_workflow(workflow_name, workflow)
    _validate_agent_definitions(workflow_name, workflow["nodes"], target_directory)
    _resolve_script_paths(workflow_name, workflow["nodes"], target_directory)
    workflow.setdefault("defaults", {})
    workflow.setdefault("budget", {})
    workflow.setdefault("budget_transitions", {})
    workflow.setdefault("variables", {})
    workflow["path"] = str(path.absolute())
    for node_definition in workflow["nodes"].values():
        node_definition.setdefault("budget", {})
        node_definition.setdefault("transitions", {})
        if "outcomes" not in node_definition:
            node_definition["outcomes"] = _DEFAULT_OUTCOME_ENTRIES[find_node_kind(node_definition)]
    workflow_definition = cast(WorkflowDefinition, workflow)
    _build_transition_entries(workflow_name, workflow_definition)
    _validate_branch_values(workflow_name, workflow_definition)
    return workflow_definition


def _build_transition_entries(workflow_name: str, workflow: WorkflowDefinition) -> None:
    """Replace each transition list of tables with a list of transition entries."""
    for node_name, node_definition in workflow["nodes"].items():
        node_prefix = f"{workflow_name}: node '{node_name}': "
        _build_transition_table(
            f"{node_prefix}'transitions.", workflow, node_definition["transitions"]
        )
        _build_transition_table(
            f"{node_prefix}'budget.transitions.",
            workflow,
            node_definition["budget"].get("transitions", {}),
        )
    _build_transition_table(
        f"{workflow_name}: [budget.transitions]: '", workflow, workflow["budget_transitions"]
    )


def _build_transition_table(
    key_prefix: str,
    workflow: WorkflowDefinition,
    transitions: dict[str, str | list[TransitionEntry]],
) -> None:
    """Replace each transition list of the table; key_prefix starts the quoted key of a message."""
    for transition_key, transition in transitions.items():
        transitions[transition_key] = _build_transition(
            f"{key_prefix}{transition_key}': ", workflow, transition
        )


def _build_transition(
    message_prefix: str, workflow: WorkflowDefinition, transition: str | list[TransitionEntry]
) -> str | list[TransitionEntry]:
    """Return a target string as it is, and a list of tables as a list of transition entries."""
    if isinstance(transition, str):
        return transition
    transition_entries = []
    entry_tables = cast(list[dict[str, Any]], transition)
    for entry_number, entry_table in enumerate(entry_tables, start=1):
        entry_prefix = f"{message_prefix}transition entry {entry_number}: "
        condition = entry_table.get("when")
        try:
            comparisons = () if condition is None else _parse_condition(workflow, condition)
        except ValueError as error:
            raise WorkflowError(f"{entry_prefix}'when': {error}") from error
        value_changes = _build_value_changes(entry_prefix, workflow, entry_table)
        transition_entries.append(
            TransitionEntry(entry_table["to"], condition, comparisons, value_changes)
        )
    return transition_entries


def _build_value_changes(
    message_prefix: str, workflow: WorkflowDefinition, entry_table: dict[str, Any]
) -> tuple[ValueChange, ...]:
    """Return the value changes of the add, sub, and set tables of a transition entry, in order."""
    value_changes: dict[str, ValueChange] = {}
    for operation in _VALUE_CHANGE_OPERATIONS:
        for name, amount in _join_value_names(entry_table.get(operation, {})):
            change_prefix = f"{message_prefix}'{operation}.{name}': "
            if name in value_changes:
                raise WorkflowError(f"{change_prefix}the transition entry names {name} twice")
            try:
                value_changes[name] = parse_value_change(workflow, operation, name, amount)
            except ValueError as error:
                raise WorkflowError(f"{change_prefix}{error}") from error
    return tuple(value_changes.values())


def _join_value_names(table: dict[str, Any], name_prefix: str = "") -> list[tuple[str, object]]:
    """Return each name and amount of a table, with the keys of nested tables joined by `.`."""
    named_amounts: list[tuple[str, object]] = []
    for key, value in table.items():
        name = f"{name_prefix}{key}"
        # An empty table holds no name, so it stays the amount of its own name.
        if isinstance(value, dict) and value:
            named_amounts.extend(_join_value_names(value, f"{name}."))
        else:
            named_amounts.append((name, value))
    return named_amounts


def _parse_condition(workflow: WorkflowDefinition, condition: str) -> tuple[Comparison, ...]:
    """Return the comparisons of a condition, which `and` joins.

    _parse_condition raises ValueError, whose text quotes the token that it refuses.
    """
    tokens = condition.split()
    for position, token in enumerate(tokens):
        # A threshold, the third token of each four, may be a variable named `or` or `not`.
        is_refused_word = token in ("or", "not") and position % 4 != 2
        if is_refused_word or "(" in token or ")" in token:
            raise ValueError(f"'{token}': a condition holds no 'or', 'not', or parentheses")
    # Each comparison holds three tokens, and one `and` stands between two comparisons.
    if len(tokens) % 4 != 3:
        raise ValueError(
            f"'{condition}': expected '<value> <operator> <threshold>' comparisons joined by 'and'"
        )
    for joint in tokens[3::4]:
        if joint != "and":
            raise ValueError(f"'{joint}': expected 'and'")
    return tuple(
        _parse_comparison(workflow, *tokens[start : start + 3])
        for start in range(0, len(tokens), 4)
    )


def _parse_comparison(
    workflow: WorkflowDefinition, value_name: str, operator_token: str, threshold_token: str
) -> Comparison:
    """Return the comparison of the three tokens, with a literal threshold as a number."""
    value_kind = _find_compared_value_kind(workflow, value_name)
    if operator_token not in COMPARISON_OPERATORS:
        raise ValueError(f"'{operator_token}': expected '<', '<=', '>', or '>='")
    threshold: float | str = threshold_token
    if split_value_name(threshold_token)[0] in ("budget", "visit_budgets"):
        if _find_value_kind(workflow, threshold_token) != value_kind:
            raise ValueError(
                f"'{threshold_token}': this limit does not compare with '{value_name}'"
            )
    elif is_variable_name(threshold_token):
        _find_value_kind(workflow, threshold_token)
    else:
        threshold = _parse_amount(value_kind, threshold_token)
    return Comparison(value_name, operator_token, threshold)


def _find_compared_value_kind(workflow: WorkflowDefinition, value_name: str) -> str:
    """Return the kind of the value on the left side of a comparison: visits, cost, or time."""
    table_name, _ = split_value_name(value_name)
    if table_name is None:
        return value_name.removeprefix("spent_")
    if table_name == "visits":
        try:
            return _find_value_kind(workflow, value_name)
        except ValueError as error:
            raise ValueError(f"'{value_name}': {error}") from error
    if (
        value_name in workflow["variables"]
        or table_name in ("budget", "visit_budgets")
        or _DURATION_PATTERN.fullmatch(value_name)
    ):
        raise ValueError(f"'{value_name}': a threshold cannot stand on the left side")
    raise ValueError(f"unknown value '{value_name}'")


def _validate_branch_values(workflow_name: str, workflow: WorkflowDefinition) -> None:
    """Refuse a changed limit in a branch, and a value that one branch changes and another uses."""
    nodes = workflow["nodes"]
    for map_node_name, map_node_definition in nodes.items():
        branches = map_node_definition.get("branches", {})
        for branch_nodes in branches.values():
            for node_name in branch_nodes:
                _validate_unchanged_limits(
                    f"{workflow_name}: node '{node_name}': ", nodes[node_name]
                )
        branch_values = {
            first_node: _list_branch_values(nodes, branch_nodes)
            for first_node, branch_nodes in branches.items()
        }
        for changing_branch, (changed_names, _) in branch_values.items():
            for value_name in changed_names:
                for other_branch, (_, used_names) in branch_values.items():
                    if other_branch != changing_branch and value_name in used_names:
                        raise WorkflowError(
                            f"{workflow_name}: node '{map_node_name}': branch '{changing_branch}'"
                            f" changes '{value_name}', and branch '{other_branch}' reads or"
                            " changes it"
                        )


def _validate_unchanged_limits(node_prefix: str, node_definition: NodeDefinition) -> None:
    """Refuse a transition entry of the node that changes a limit."""
    for full_key, entry_number, transition_entry in _list_transition_entries(node_definition):
        for value_change in transition_entry.value_changes:
            if split_value_name(value_change.name)[0] == "budget":
                raise WorkflowError(
                    f"{node_prefix}'{full_key}': transition entry"
                    f" {entry_number}: '{value_change.operation}.{value_change.name}': a"
                    " fanned-out node cannot change a limit"
                )


def _list_branch_values(
    nodes: dict[str, NodeDefinition], branch_nodes: list[str]
) -> tuple[list[str], set[str]]:
    """Return the names that the branch changes, and the names that it changes or reads."""
    transition_entries = [
        transition_entry
        for node_name in branch_nodes
        for _, _, transition_entry in _list_transition_entries(nodes[node_name])
    ]
    changed_names = [f"{node_name}.visits" for node_name in branch_nodes] + [
        value_change.name
        for transition_entry in transition_entries
        for value_change in transition_entry.value_changes
    ]
    read_names = [
        f"{node_name}.budget.visits"
        for node_name in branch_nodes
        if "visits" in nodes[node_name]["budget"]
    ] + [
        name
        for transition_entry in transition_entries
        for comparison in transition_entry.comparisons
        for name in (comparison.value_name, comparison.threshold)
        if isinstance(name, str)
    ]
    return changed_names, {*changed_names, *read_names}


def _list_transition_entries(
    node_definition: NodeDefinition,
) -> list[tuple[str, int, TransitionEntry]]:
    """Return the full key, the number, and the transition entry of each entry of the node."""
    keyed_tables = (
        ("transitions", node_definition["transitions"]),
        ("budget.transitions", node_definition["budget"].get("transitions", {})),
    )
    return [
        (f"{table_key}.{transition_key}", entry_number, transition_entry)
        for table_key, transitions in keyed_tables
        for transition_key, transition in transitions.items()
        if isinstance(transition, list)
        for entry_number, transition_entry in enumerate(transition, start=1)
    ]


def parse_duration(duration: object) -> float:
    """Return the seconds a duration denotes: a positive number, or a string with unit s, m, h, or d.

    parse_duration raises ValueError for any other input.
    """
    seconds = _convert_to_seconds(duration)
    if seconds <= 0:
        raise ValueError(f"invalid duration {duration!r}: must be positive")
    if not math.isfinite(seconds):
        raise ValueError(f"invalid duration {duration!r}: must be finite")
    return seconds


def _parse_non_negative_duration(duration: object) -> float:
    """Return the seconds of a duration as parse_duration does, and also accept 0."""
    seconds = _convert_to_seconds(duration)
    if seconds < 0:
        raise ValueError(f"invalid duration {duration!r}: must not be negative")
    if not math.isfinite(seconds):
        raise ValueError(f"invalid duration {duration!r}: must be finite")
    return seconds


def _convert_to_seconds(duration: object) -> float:
    """Return the seconds of a number or of a string with unit s, m, h, or d, of any sign."""
    if isinstance(duration, int | float) and not isinstance(duration, bool):
        return _convert_to_float_or_infinity(duration)
    if isinstance(duration, str) and (match := _DURATION_PATTERN.fullmatch(duration)):
        return float(match[1]) * _DURATION_UNITS[match[2]]
    raise ValueError(
        f"invalid duration {duration!r}: expected seconds or a number with unit s, m, h, or d"
    )


def _parse_cost(cost: object) -> float:
    """Return the USD a cost denotes: a positive number, or its string form."""
    message = f"invalid cost {cost!r}: expected a positive USD number"
    usd = _convert_to_usd(cost, message)
    if not usd > 0:
        raise ValueError(message)
    if not math.isfinite(usd):
        raise ValueError(f"invalid cost {cost!r}: must be finite")
    return usd


def _parse_non_negative_cost(cost: object) -> float:
    """Return the USD of a cost as _parse_cost does, and also accept 0."""
    message = f"invalid cost {cost!r}: expected a USD number of at least 0"
    usd = _convert_to_usd(cost, message)
    if not usd >= 0:
        raise ValueError(message)
    if not math.isfinite(usd):
        raise ValueError(f"invalid cost {cost!r}: must be finite")
    return usd


def _convert_to_usd(cost: object, message: str) -> float:
    """Return the float of a number or of its string form, of any sign, else raise ValueError(message)."""
    if isinstance(cost, bool) or not isinstance(cost, int | float | str):
        raise ValueError(message)
    try:
        return float(cost) if isinstance(cost, str) else _convert_to_float_or_infinity(cost)
    except ValueError:
        raise ValueError(message) from None


def _parse_visit_count(count: object) -> int:
    """Return a visit count: a whole number of at least 0, from an integer or a digit string."""
    if isinstance(count, str) and _DIGITS_PATTERN.fullmatch(count):
        count = int(count)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"invalid visit count {count!r}: expected a whole number of at least 0")
    if not math.isfinite(_convert_to_float_or_infinity(count)):
        raise ValueError(f"invalid visit count {count!r}: must be finite")
    return count


def parse_value_change(
    workflow: WorkflowDefinition, operation: str, name: str, amount: object
) -> ValueChange:
    """Return the value change of add, sub, or set on a name that the workflow declares.

    parse_value_change raises ValueError for a name that the workflow does not declare, and for an
    amount that does not fit the value of the name.
    """
    return ValueChange(operation, name, _parse_amount(_find_value_kind(workflow, name), amount))


def split_value_name(value_name: str) -> tuple[str | None, str]:
    """Return the table of the run state that holds the value of the name, and its key there.

    The table is visit_budgets, visits, budget, or variables. A spent amount has no table, and its
    name is its key.
    """
    if value_name in SPENT_AMOUNT_NAMES:
        return None, value_name
    if value_name.endswith(".budget.visits"):
        return "visit_budgets", value_name.removesuffix(".budget.visits")
    if value_name.endswith(".visits"):
        return "visits", value_name.removesuffix(".visits")
    if value_name.startswith("budget."):
        return "budget", value_name.removeprefix("budget.")
    return "variables", value_name


def _find_value_kind(workflow: WorkflowDefinition, name: str) -> str:
    """Return the kind of the value that the name denotes: visits, cost, time, or variable."""
    table_name, key = split_value_name(name)
    if table_name == "visit_budgets":
        node_definition = workflow["nodes"].get(key)
        if node_definition is None or "visits" not in node_definition["budget"]:
            raise ValueError(f"the workflow declares no visit budget '{name}'")
        return "visits"
    if table_name == "visits":
        if key not in workflow["nodes"]:
            raise ValueError(f"the workflow declares no node '{key}'")
        return "visits"
    if table_name == "budget":
        if key not in workflow["budget"]:
            raise ValueError(f"the workflow declares no limit '{name}'")
        return "cost" if key == "cost" else "time"
    if name in workflow["variables"]:
        return "variable"
    if is_variable_name(name):
        raise ValueError(f"the workflow declares no variable '{name}'")
    raise ValueError(f"unknown name '{name}'")


def _parse_amount(amount_kind: str, amount: object) -> float:
    """Return the amount of a value of the kind: a visit count, USD, or seconds."""
    match amount_kind:
        case "visits":
            return _parse_visit_count(amount)
        case "cost":
            return _parse_non_negative_cost(amount)
        case _:
            return _parse_non_negative_duration(amount)


def _convert_to_float_or_infinity(number: float) -> float:
    """Return float(number); an integer too large for a float gives the infinity of its sign."""
    try:
        return float(number)
    except OverflowError:
        return math.inf if number > 0 else -math.inf


def resolve_agent_settings(node_definition: NodeDefinition, defaults: _Defaults) -> dict[str, Any]:
    """Return the harness, the model, the effort, and the two argument lists of a node.

    The harness is the node value, else the default. The other keys are the node value, else the
    value of the harness table of that harness; the resume list is the first list set among the
    node resume list, the node list, the table resume list, and the table list. A model or an
    effort that does not resolve is None, and a list that is not set is [].
    """
    harness = node_definition.get("harness", defaults.get("harness"))
    harness_table = (
        cast(_HarnessTable, defaults.get(harness, {})) if harness in HARNESS_NAMES else {}
    )
    return {
        "harness": harness,
        "model": node_definition.get("model", harness_table.get("model")),
        "effort": node_definition.get("effort", harness_table.get("effort")),
        "arguments": _find_first_list(
            node_definition.get("arguments"), harness_table.get("arguments")
        ),
        "resume_arguments": _find_first_list(
            node_definition.get("resume_arguments"),
            node_definition.get("arguments"),
            harness_table.get("resume_arguments"),
            harness_table.get("arguments"),
        ),
    }


def _find_first_list(*candidates: list[str] | None) -> list[str]:
    """Return the first candidate that is not None, an empty list included, else []."""
    return next((candidate for candidate in candidates if candidate is not None), [])


def resolve_access(node_definition: NodeDefinition, defaults: _Defaults) -> list[str]:
    """Return the access names of a node: its own list, else the default, each name once."""
    return list(dict.fromkeys(node_definition.get("access", defaults.get("access", []))))


def render_mermaid(workflow: WorkflowDefinition) -> str:
    """Render a validated workflow as a bare mermaid flowchart.

    The start node is drawn as a stadium, a gate node as a hexagon, and a steer node as a circle
    so every viz style (unicode, ascii, mermaid) marks them.
    """
    start_node = workflow["start"]
    lines = ["flowchart TD", f"    {start_node}([{start_node}])"]
    for node_name, node_definition in workflow["nodes"].items():
        if "gate" in node_definition:
            lines.append(f"    {node_name}{{{{{node_name}}}}}")
        if "steer" in node_definition:
            lines.append(f"    {node_name}(({node_name}))")
        for fanned_out_node in node_definition.get("map", []):
            lines.append(f"    {node_name} --> {fanned_out_node}")
        for outcome, transition in node_definition["transitions"].items():
            lines += _render_edges(f"{node_name} -->", outcome, transition)
        for budget_key, transition in node_definition["budget"].get("transitions", {}).items():
            lines += _render_edges(f"{node_name} -.->", f"budget.{budget_key}", transition)
    for limit_key, transition in workflow["budget_transitions"].items():
        budget_name = f"budget.{limit_key}"
        budget_box_id = budget_name
        # A node may bear the name of the budget, so the box takes an id that no node has.
        while budget_box_id in workflow["nodes"]:
            budget_box_id += "_"
        if budget_box_id != budget_name:
            lines.append(f'    {budget_box_id}["{budget_name}"]')
        lines += _render_edges(f"{budget_box_id} -.->", None, transition)
    return "\n".join(lines)


def _render_edges(
    edge_start: str, label: str | None, transition: str | list[TransitionEntry]
) -> list[str]:
    """Return one mermaid line per target of a transition, with the label and the condition."""
    if isinstance(transition, str):
        return [f"    {edge_start}{'' if label is None else f'|{label}|'} {transition}"]
    label_prefix = "" if label is None else f"{label}: "
    return [
        f"    {edge_start}|{label_prefix}{entry.condition or 'otherwise'}| {entry.target}"
        for entry in transition
    ]


def list_levels(target_directory: Path) -> list[tuple[str, Path]]:
    """Return the label and directory of each level, strongest first, once per real path."""
    candidate_levels = [
        ("target", target_directory.absolute() / ".workgraph"),
        ("invocation", Path.cwd() / ".workgraph"),
        ("home", Path.home() / ".workgraph"),
    ]
    levels_by_real_path: dict[Path, tuple[str, Path]] = {}
    for label, directory in candidate_levels:
        levels_by_real_path.setdefault(directory.resolve(), (label, directory))
    return list(levels_by_real_path.values())


def _find_definition_file(relative_path: str, target_directory: Path) -> Path | None:
    for _, level_directory in list_levels(target_directory):
        path = level_directory / relative_path
        if path.is_file():
            return path
    return None


def find_agent_definition_file(agent_name: str, target_directory: Path) -> Path | None:
    """Return the first agents/<agent_name>.md file in the levels, or None."""
    return _find_definition_file(f"agents/{agent_name}.md", target_directory)


def _find_script_file(script_name: str, target_directory: Path) -> Path | None:
    """Return the first scripts/<script_name> file in the levels, or None."""
    return _find_definition_file(f"scripts/{script_name}", target_directory)


def describe_missing_agent_definition(node_name: str, agent_name: str) -> str:
    """Return the message for an agent node whose definition no directory holds."""
    return (
        f"node '{node_name}': agent definition '{agent_name}' not found in .workgraph/agents"
        " of the target directory, the invocation directory, or the home directory"
    )


@dataclass(frozen=True)
class _ListedWorkflow:
    """A resolvable workflow: its name, the label and path of the file `run` uses, and its description or load error."""

    name: str
    label: str
    path: Path
    description: str | None
    error: str | None


def list_workflows(target_directory: Path) -> list[_ListedWorkflow]:
    """Return every workflow name `run` resolves, sorted, each loaded from the file `run` uses."""
    files_by_name: dict[str, tuple[str, Path]] = {}
    for label, level_directory in list_levels(target_directory):
        for path in (level_directory / "workflows").glob("*.toml"):
            workflow_name = path.name.removesuffix(".toml")
            if workflow_name and path.is_file():
                files_by_name.setdefault(workflow_name, (label, path.resolve()))
    listed_workflows = []
    for name, (label, path) in sorted(files_by_name.items()):
        try:
            description = load_workflow(name, target_directory).get("description")
        except WorkflowError as error:
            listed_workflows.append(_ListedWorkflow(name, label, path, None, str(error)))
        else:
            listed_workflows.append(_ListedWorkflow(name, label, path, description, None))
    return listed_workflows


def _find_workflow_file(workflow_name: str, target_directory: Path) -> Path:
    for _, level_directory in list_levels(target_directory):
        path = level_directory / "workflows" / f"{workflow_name}.toml"
        if path.is_file():
            return path
    raise WorkflowError(
        f"workflow '{workflow_name}' not found in a .workgraph/workflows directory of the"
        " target directory, the invocation directory, or the home directory"
    )


def _validate_shapes(workflow_name: str, workflow: dict[str, Any]) -> None:
    """Check every table, apply the shared settings, and convert the budget, variables, and outcomes."""
    prefix = f"{workflow_name}: "
    validate_table(prefix, workflow, _TOP_LEVEL_SHAPES, error_type=WorkflowError)
    nodes = workflow.get("nodes", {})
    validate_table(
        prefix, nodes, dict.fromkeys(nodes, "a table"), "nodes.", error_type=WorkflowError
    )
    defaults = workflow.get("defaults", {})
    validate_table(f"{prefix}[defaults]: ", defaults, _DEFAULTS_SHAPES, error_type=WorkflowError)
    for harness_name in HARNESS_NAMES:
        validate_table(
            f"{prefix}[defaults.{harness_name}]: ",
            defaults.get(harness_name, {}),
            _HARNESS_TABLE_SHAPES,
            error_type=WorkflowError,
        )
    budget = workflow.get("budget")
    if isinstance(budget, dict) and "transitions" in budget:
        workflow["budget_transitions"] = budget.pop("transitions")
        _validate_budget_transition_shapes(prefix, workflow["budget_transitions"])
    if "budget" in workflow:
        workflow["budget"] = _validate_budget(workflow_name, workflow["budget"])
    if "variables" in workflow:
        workflow["variables"] = _validate_variables(workflow_name, workflow["variables"])
    shared_tables = workflow.pop("shared", {})
    _validate_shared_tables(prefix, shared_tables)
    for node_name, node_definition in nodes.items():
        node_prefix = f"{prefix}node '{node_name}': "
        if "resolve" in node_definition:
            raise WorkflowError(
                f"{node_prefix}'resolve': declare 'outcomes' with the conditions 'any' and 'all'"
            )
        if "limits" in node_definition:
            raise WorkflowError(
                f"{node_prefix}'limits': declare [nodes.{node_name}.budget] visits, and"
                f" set = {{ {node_name}.visits = 0 }} on the reset outcome"
            )
        validate_table(node_prefix, node_definition, _NODE_SHAPES, error_type=WorkflowError)
        if "use" in node_definition:
            _apply_shared_settings(node_prefix, node_definition, shared_tables)
        if "outcomes" in node_definition:
            node_definition["outcomes"] = _build_outcome_entries(
                node_prefix, _find_outcome_rule_kind(node_definition), node_definition["outcomes"]
            )
        _validate_node_budget_shapes(node_prefix, node_definition.get("budget", {}))
        transitions = node_definition.get("transitions", {})
        validate_table(
            node_prefix,
            transitions,
            dict.fromkeys(transitions, TRANSITION_SHAPE),
            "transitions.",
            error_type=WorkflowError,
        )
        for transition_key, transition in transitions.items():
            _validate_entry_shapes(f"{node_prefix}'transitions.{transition_key}': ", transition)


def _validate_shared_tables(message_prefix: str, shared_tables: dict[str, Any]) -> None:
    """Check the key set, the shapes, and the outcomes of every [shared.<name>] table."""
    validate_table(
        message_prefix,
        shared_tables,
        dict.fromkeys(shared_tables, "a table"),
        "shared.",
        error_type=WorkflowError,
    )
    for shared_name, shared_settings in shared_tables.items():
        table_prefix = f"{message_prefix}[shared.{shared_name}]: "
        validate_table(
            table_prefix, shared_settings, _SHARED_SETTINGS_SHAPES, error_type=WorkflowError
        )
        if "outcomes" in shared_settings:
            outcome_entries = _build_outcome_entries(
                table_prefix,
                _find_outcome_rule_kind(shared_settings),
                shared_settings["outcomes"],
            )
            _validate_outcome_names(table_prefix, [entry.name for entry in outcome_entries])


def _apply_shared_settings(
    node_prefix: str, node_definition: dict[str, Any], shared_tables: dict[str, Any]
) -> None:
    """Replace `use` with the settings of its table that the node's own keys do not replace."""
    for node_kind in _NODE_KINDS_WITHOUT_PROCESS:
        if node_kind in node_definition:
            raise WorkflowError(f"{node_prefix}a {node_kind} node cannot declare 'use'")
    shared_name = node_definition.pop("use")
    if shared_name not in shared_tables:
        raise WorkflowError(
            f"{node_prefix}'use': the workflow declares no table [shared.{shared_name}]"
        )
    node_sets_arguments = "arguments" in node_definition
    for key, value in shared_tables[shared_name].items():
        if key != "resume_arguments" or not node_sets_arguments:
            node_definition.setdefault(key, value)
    _validate_node_kind(node_prefix, node_definition)


def _validate_outcome_names(message_prefix: str, outcomes: list[str]) -> None:
    """Refuse an outcome that has a reserved name."""
    for outcome in outcomes:
        if outcome in _RESERVED_NAMES:
            raise WorkflowError(
                f"{message_prefix}'{outcome}' is reserved and cannot name an outcome"
            )


def _find_outcome_rule_kind(node_definition: dict[str, Any]) -> str:
    """Return the first of agent, command, map, and gate that the node declares, else other.

    A node with `script` counts as command.
    """
    if "agent" in node_definition:
        return "agent"
    if "command" in node_definition or "script" in node_definition:
        return "command"
    if "map" in node_definition:
        return "map"
    if "gate" in node_definition:
        return "gate"
    return "other"


def _build_outcome_entries(
    message_prefix: str, node_kind: str, outcome_values: list[str | dict[str, Any]]
) -> tuple[OutcomeEntry, ...]:
    """Check each outcome value and return the outcome entries, in entry order.

    The rules of an agent node apply for node_kind agent, the rules of a command node for
    command, the rules of a map node for map, and the rules of a gate node for gate. For any other
    kind, only the rules that these kinds share apply.
    """
    outcome_entries: dict[str, OutcomeEntry] = {}
    declared_exits: set[int | str] = set()
    for entry_number, outcome_value in enumerate(outcome_values, start=1):
        entry_prefix = f"{message_prefix}'outcomes': outcome entry {entry_number}: "
        if node_kind in ("command", "map") and isinstance(outcome_value, str):
            raise WorkflowError(
                f"{entry_prefix}a {node_kind} node declares each outcome entry as a table"
            )
        entry_table: dict[str, Any] = (
            {"name": outcome_value} if isinstance(outcome_value, str) else outcome_value
        )
        validate_table(entry_prefix, entry_table, _OUTCOME_ENTRY_SHAPES, error_type=WorkflowError)
        if "name" not in entry_table:
            raise WorkflowError(f"{entry_prefix}missing 'name'")
        outcome_name = entry_table["name"]
        if outcome_name in outcome_entries:
            raise WorkflowError(f"{entry_prefix}outcome '{outcome_name}' is already declared")
        for refused_key in _REFUSED_OUTCOME_ENTRY_KEYS[node_kind]:
            if refused_key in entry_table:
                article = "an" if node_kind == "agent" else "a"
                raise WorkflowError(
                    f"{entry_prefix}{article} {node_kind} node cannot declare '{refused_key}'"
                )
        tone = entry_table.get("tone", "neutral")
        if node_kind != "command":
            condition = (
                _build_outcome_condition(
                    entry_prefix, entry_table, entry_number == len(outcome_values)
                )
                if node_kind == "map"
                else None
            )
            outcome_entries[outcome_name] = OutcomeEntry(
                outcome_name,
                tone,
                requires_feedback=entry_table.get("feedback", False),
                condition=condition,
            )
            continue
        if "exit" not in entry_table:
            raise WorkflowError(f"{entry_prefix}missing 'exit'")
        exit_codes = _build_exit_codes(entry_prefix, entry_table["exit"], declared_exits)
        handoff = entry_table.get("handoff", "output")
        outcome_entries[outcome_name] = OutcomeEntry(outcome_name, tone, exit_codes, handoff)
    if node_kind == "command" and "catchall" not in declared_exits:
        raise WorkflowError(
            f"{message_prefix}'outcomes': no outcome entry declares exit = \"catchall\""
        )
    return tuple(outcome_entries.values())


def _build_outcome_condition(
    entry_prefix: str, entry_table: dict[str, Any], is_last_entry: bool
) -> OutcomeCondition | None:
    """Return the condition of an outcome entry of a map node, and None for the last one."""
    quantifiers = [quantifier for quantifier in _QUANTIFIERS if quantifier in entry_table]
    if len(quantifiers) > 1:
        raise WorkflowError(f"{entry_prefix}declare only one of 'any' and 'all'")
    if is_last_entry:
        if quantifiers:
            raise WorkflowError(f"{entry_prefix}the last outcome entry holds no 'any' and no 'all'")
        return None
    if not quantifiers:
        raise WorkflowError(f"{entry_prefix}every outcome entry but the last holds 'any' or 'all'")
    [quantifier] = quantifiers
    names = entry_table[quantifier]
    return OutcomeCondition(quantifier, (names,) if isinstance(names, str) else tuple(names))


def _build_exit_codes(
    entry_prefix: str, exit_value: int | list[int] | str, declared_exits: set[int | str]
) -> tuple[int, ...] | Literal["catchall"]:
    """Return the exit codes of an exit value and add them to declared_exits; refuse a declared one."""
    if isinstance(exit_value, str):
        if "catchall" in declared_exits:
            raise WorkflowError(f'{entry_prefix}exit = "catchall" is already declared')
        declared_exits.add("catchall")
        return "catchall"
    exit_codes = tuple(exit_value) if isinstance(exit_value, list) else (exit_value,)
    for exit_code in exit_codes:
        if exit_code in declared_exits:
            raise WorkflowError(f"{entry_prefix}exit code {exit_code} is already declared")
        declared_exits.add(exit_code)
    return exit_codes


def _validate_node_budget_shapes(node_prefix: str, node_budget: dict[str, Any]) -> None:
    """Check the key set and the shapes of [nodes.<node>.budget] and of its transitions."""
    validate_table(
        node_prefix, node_budget, _NODE_BUDGET_SHAPES, "budget.", error_type=WorkflowError
    )
    transitions = node_budget.get("transitions", {})
    validate_table(
        node_prefix,
        transitions,
        _NODE_BUDGET_TRANSITION_SHAPES,
        "budget.transitions.",
        error_type=WorkflowError,
    )
    for budget_key, transition in transitions.items():
        _validate_entry_shapes(f"{node_prefix}'budget.transitions.{budget_key}': ", transition)


def _validate_budget_transition_shapes(prefix: str, budget_transitions: object) -> None:
    """Check the key set and the shapes of [budget.transitions]."""
    if not isinstance(budget_transitions, dict):
        raise WorkflowError(f"{prefix}[budget]: 'transitions' must be a table")
    validate_table(
        f"{prefix}[budget.transitions]: ",
        budget_transitions,
        dict.fromkeys(_BUDGET_KEYS, TRANSITION_SHAPE),
        error_type=WorkflowError,
    )
    for limit_key, transition in budget_transitions.items():
        _validate_entry_shapes(f"{prefix}[budget.transitions]: '{limit_key}': ", transition)


def _validate_entry_shapes(message_prefix: str, transition: object) -> None:
    """Check the key set and the shapes of each transition entry of a transition."""
    entry_tables = transition if isinstance(transition, list) else []
    for entry_number, entry_table in enumerate(entry_tables, start=1):
        validate_table(
            f"{message_prefix}transition entry {entry_number}: ",
            entry_table,
            _TRANSITION_ENTRY_SHAPES,
            error_type=WorkflowError,
        )


def _validate_agent_definitions(
    workflow_name: str, nodes: dict[str, Any], target_directory: Path
) -> None:
    for node_name, node_definition in nodes.items():
        agent_name = node_definition.get("agent")
        if (
            agent_name is not None
            and find_agent_definition_file(agent_name, target_directory) is None
        ):
            message = describe_missing_agent_definition(node_name, agent_name)
            raise WorkflowError(f"{workflow_name}: {message}")


def _resolve_script_paths(
    workflow_name: str, nodes: dict[str, Any], target_directory: Path
) -> None:
    """Set script_path, the absolute path of the resolved script, on every node with a script.

    Raise WorkflowError when no level holds the script or the user cannot execute the resolved file.
    """
    for node_name, node_definition in nodes.items():
        script_name = node_definition.get("script")
        if script_name is None:
            continue
        script_file = _find_script_file(script_name, target_directory)
        if script_file is None:
            raise WorkflowError(
                f"{workflow_name}: node '{node_name}': 'script': script '{script_name}' not found"
                " in .workgraph/scripts of the target directory, the invocation directory,"
                " or the home directory"
            )
        script_path = str(script_file.absolute())
        if not os.access(script_path, os.X_OK):
            raise WorkflowError(
                f"{workflow_name}: node '{node_name}': 'script': script file {script_path}"
                " is not executable"
            )
        node_definition["script_path"] = script_path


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
    if "steer" in nodes[start_node]:
        raise WorkflowError(f"{workflow_name}: start node '{start_node}' is a steer node")
    defaults = workflow.get("defaults", {})
    for node_name, node_definition in nodes.items():
        _validate_node(workflow_name, nodes, defaults, fanned_out_by, node_name, node_definition)
    _validate_outcome_conditions(workflow_name, nodes)
    _validate_budget_transitions(workflow_name, workflow, fanned_out_by)
    _validate_continue_targets(workflow_name, workflow, fanned_out_by)
    _validate_slots(workflow_name, nodes, fanned_out_by)


def _validate_outcome_conditions(workflow_name: str, nodes: dict[str, NodeDefinition]) -> None:
    """Refuse a condition of a map node that the outcomes of its branches cannot meet."""
    for node_name, node_definition in nodes.items():
        if "map" not in node_definition:
            continue
        branch_outcomes = {
            first_node: {FAILURE}.union(
                *(_list_ending_outcomes(nodes[branch_node]) for branch_node in branch_nodes)
            )
            for first_node, branch_nodes in node_definition["branches"].items()
        }
        for entry_number, outcome_entry in enumerate(node_definition["outcomes"], start=1):
            condition = outcome_entry.condition
            if condition is None:
                continue
            message_prefix = (
                f"{workflow_name}: node '{node_name}': 'outcomes': outcome entry {entry_number}:"
                f" '{condition.quantifier}': "
            )
            for outcome_name in condition.outcome_names:
                if not any(outcome_name in outcomes for outcomes in branch_outcomes.values()):
                    raise WorkflowError(
                        f"{message_prefix}no branch gives the outcome '{outcome_name}'"
                    )
            if condition.quantifier != "all":
                continue
            for first_node, outcomes in branch_outcomes.items():
                if outcomes.isdisjoint(condition.outcome_names):
                    raise WorkflowError(
                        f"{message_prefix}the branch '{first_node}' gives none of the names"
                    )


def _list_ending_outcomes(node_definition: NodeDefinition) -> list[str]:
    """Return the outcomes of a fanned-out node that can end its branch."""
    budget_transitions = node_definition.get("budget", {}).get("transitions", {})
    ends_at_budget = any(
        END in _list_transition_targets(cast(str | list[dict[str, str]], transition))
        for transition in budget_transitions.values()
    )
    if "transitions" not in node_definition or ends_at_budget:
        return [entry.name for entry in node_definition["outcomes"]]
    return [
        outcome_name
        for outcome_name, transition in node_definition["transitions"].items()
        if END in _list_transition_targets(cast(str | list[dict[str, str]], transition))
    ]


def _validate_budget_transitions(
    workflow_name: str, workflow: dict[str, Any], fanned_out_by: dict[str, str]
) -> None:
    """Check that each budget transition of [budget.transitions] has its limit and a valid target."""

    def fail(rule: str) -> NoReturn:
        raise WorkflowError(f"{workflow_name}: {rule}")

    for limit_key, transition in workflow.get("budget_transitions", {}).items():
        message_prefix = f"[budget.transitions]: '{limit_key}': "
        if limit_key not in workflow.get("budget", {}):
            fail(f"{message_prefix}the workflow declares no limit 'budget.{limit_key}'")
        _validate_budget_transition(
            message_prefix, transition, workflow["nodes"], fanned_out_by, fail
        )


def _validate_budget_transition(
    message_prefix: str,
    transition: str | list[dict[str, str]],
    nodes: dict[str, NodeDefinition],
    fanned_out_by: dict[str, str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Check the transition entries and the targets of one budget transition."""
    for target_prefix, target in _list_prefixed_targets(message_prefix, transition, fail):
        if target == CONTINUE:
            fail(f"{target_prefix}a budget transition cannot target '{target}'")
        if "steer" in nodes.get(target, {}):
            fail(f"{target_prefix}a budget transition cannot target steer node '{target}'")
        _validate_target(target_prefix, target, nodes, fanned_out_by, fail)


def _list_prefixed_targets(
    message_prefix: str,
    transition: str | list[dict[str, str]],
    fail: Callable[[str], NoReturn],
) -> Iterable[tuple[str, str]]:
    """Return the message prefix and the target of a target string or of each transition entry."""
    if isinstance(transition, str):
        return [(message_prefix, transition)]
    return _check_transition_entries(message_prefix, transition, fail)


def _list_transition_targets(transition: str | list[dict[str, str]]) -> list[str]:
    """Return the target string, or the target of each transition entry that holds one."""
    if isinstance(transition, str):
        return [transition]
    return [entry_table["to"] for entry_table in transition if "to" in entry_table]


def _collect_budget_transition_targets(workflow: dict[str, Any]) -> set[str]:
    """Return the targets of every budget transition, those of the visit budgets included."""
    budget_transitions = [
        *workflow.get("budget_transitions", {}).values(),
        *(
            transition
            for node_definition in workflow["nodes"].values()
            for transition in node_definition.get("budget", {}).get("transitions", {}).values()
        ),
    ]
    return {
        target
        for transition in budget_transitions
        for target in _list_transition_targets(transition)
    }


def _validate_continue_targets(
    workflow_name: str, workflow: dict[str, Any], fanned_out_by: dict[str, str]
) -> None:
    """Refuse CONTINUE in a branch, and a node that names it unless only budgets can enter it."""

    def fail(rule: str) -> NoReturn:
        raise WorkflowError(f"{workflow_name}: {rule}")

    nodes = workflow["nodes"]
    for node_name, node_definition in nodes.items():
        if node_name not in fanned_out_by:
            continue
        for transition_key, transition in node_definition.get("transitions", {}).items():
            message_prefix = f"node '{node_name}': 'transitions.{transition_key}': "
            for target_prefix, target in _list_prefixed_targets(message_prefix, transition, fail):
                if target == CONTINUE:
                    fail(f"{target_prefix}a fanned-out node cannot transition to '{CONTINUE}'")
    node_targets = {
        node_name: [
            (transition_key, target)
            for transition_key, transition in node_definition.get("transitions", {}).items()
            for target in _list_transition_targets(transition)
        ]
        for node_name, node_definition in nodes.items()
    }
    continue_nodes = {
        node_name
        for node_name, targets in node_targets.items()
        if any(target == CONTINUE for _, target in targets)
    }
    if workflow["start"] in continue_nodes:
        raise WorkflowError(
            f"{workflow_name}: start node '{workflow['start']}' transitions to '{CONTINUE}'"
        )
    budget_targets = _collect_budget_transition_targets(workflow)
    for node_name, targets in node_targets.items():
        for transition_key, target in targets:
            prefix = f"{workflow_name}: node '{node_name}': 'transitions.{transition_key}': "
            if target == CONTINUE and node_name not in budget_targets:
                raise WorkflowError(
                    f"{prefix}only the target of a budget transition can transition to '{CONTINUE}'"
                )
            if target in continue_nodes:
                raise WorkflowError(
                    f"{prefix}node '{target}' transitions to '{CONTINUE}', so only a budget"
                    " transition can target it"
                )


def _validate_slots(
    workflow_name: str, nodes: dict[str, NodeDefinition], fanned_out_by: dict[str, str]
) -> None:
    """Check that no two branches of one map node declare one slot and every read slot has a writer."""
    declared_slots: set[str] = set()
    fan_out_writers: dict[tuple[str, str], str] = {}
    for node_name, node_definition in nodes.items():
        if "store" not in node_definition:
            continue
        slot = node_definition["store"]
        declared_slots.add(slot)
        if node_name not in fanned_out_by:
            continue
        map_node_name = fanned_out_by[node_name]
        branches = nodes[map_node_name]["branches"]
        earlier_writer = fan_out_writers.setdefault((map_node_name, slot), node_name)
        if _find_branch(branches, earlier_writer) != _find_branch(branches, node_name):
            raise WorkflowError(
                f"{workflow_name}: node '{node_name}': 'store': slot '{slot}' is already declared"
                f" by node '{earlier_writer}', and map node '{map_node_name}' runs both in parallel"
            )
    for node_name, node_definition in nodes.items():
        for slot in node_definition.get("read", []):
            if slot not in declared_slots:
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
        if key not in _BUDGET_KEYS:
            raise WorkflowError(f"{workflow_name}: [budget]: unknown key '{key}'")
        try:
            limits[key] = _parse_cost(value) if key == "cost" else parse_duration(value)
        except ValueError as error:
            raise WorkflowError(f"{workflow_name}: [budget]: {key}: {error}") from error
    if limits.get("time_hard", math.inf) < limits.get("time_soft", 0):
        raise WorkflowError(f"{workflow_name}: [budget]: time_hard is below time_soft")
    return limits


def _validate_variables(workflow_name: str, variables: object) -> dict[str, float]:
    """Check the names and the values of [variables] and return each value as a number."""
    prefix = f"{workflow_name}: [variables]: "
    if not isinstance(variables, dict):
        raise WorkflowError(f"{prefix}must be a table")
    numbers: dict[str, float] = {}
    for name, value in variables.items():
        if not is_variable_name(name):
            raise WorkflowError(f"{prefix}invalid name '{name}': expected {VARIABLE_NAME_SHAPE}")
        if name in _CONDITION_WORDS:
            raise WorkflowError(f"{prefix}invalid name '{name}': a condition reserves this name")
        try:
            numbers[name] = _parse_non_negative_duration(value)
        except ValueError as error:
            raise WorkflowError(f"{prefix}{name}: {error}") from error
    return numbers


def _collect_fanned_out(workflow_name: str, nodes: dict[str, NodeDefinition]) -> dict[str, str]:
    """Set the branches of each map node and return the map node of each node of a branch.

    A branch holds the node that `map` lists and every node that transitions and budget
    transitions reach from there.
    """
    fanned_out_by: dict[str, str] = {}
    for map_node_name, map_node_definition in nodes.items():
        if "map" not in map_node_definition:
            continue
        message_prefix = f"{workflow_name}: node '{map_node_name}': fanned-out node "
        branches: dict[str, list[str]] = {}
        map_node_definition["branches"] = branches
        for first_node in map_node_definition["map"]:
            if first_node not in nodes:
                raise WorkflowError(f"{message_prefix}'{first_node}' does not exist")
            branch_nodes = branches[first_node] = [first_node]
            # The loop also reads the names that it appends.
            for node_name in branch_nodes:
                node_prefix = f"{message_prefix}'{node_name}'"
                for kind in _NODE_KINDS_WITHOUT_PROCESS:
                    if kind in nodes[node_name]:
                        raise WorkflowError(f"{node_prefix} is a {kind} node")
                if node_name in fanned_out_by:
                    if fanned_out_by[node_name] != map_node_name:
                        raise WorkflowError(
                            f"{node_prefix} is already fanned out by map node"
                            f" '{fanned_out_by[node_name]}'"
                        )
                    raise WorkflowError(
                        f"{node_prefix} is in the branches '{_find_branch(branches, node_name)}'"
                        f" and '{first_node}'"
                    )
                fanned_out_by[node_name] = map_node_name
                for target in _list_next_nodes(nodes, node_name):
                    if target not in branch_nodes:
                        branch_nodes.append(target)
    return fanned_out_by


def _list_next_nodes(nodes: dict[str, NodeDefinition], node_name: str) -> list[str]:
    """Return the nodes that the transitions and then the budget transition of the node target."""
    node_definition = nodes[node_name]
    return [
        target
        for transition in (
            *node_definition.get("transitions", {}).values(),
            *node_definition.get("budget", {}).get("transitions", {}).values(),
        )
        for target in _list_transition_targets(cast(str | list[dict[str, str]], transition))
        if target in nodes and target not in _RESERVED_NAMES
    ]


def _find_branch(branches: dict[str, list[str]], node_name: str) -> str:
    """Return the first node of the first branch that holds the node."""
    return next(
        first_node for first_node, branch_nodes in branches.items() if node_name in branch_nodes
    )


def find_node_kind(node_definition: NodeDefinition) -> str:
    """Return the first entry of _NODE_KINDS that the node definition declares; a script node is a command node."""
    if "script" in node_definition:
        return "command"
    return next(kind for kind in _NODE_KINDS if kind in node_definition)


def _validate_node_kind(node_prefix: str, node_definition: Mapping[str, object]) -> None:
    """Refuse a node with both 'command' and 'script', and a node without exactly one kind."""
    if "command" in node_definition and "script" in node_definition:
        raise WorkflowError(
            f"{node_prefix}'script': a node cannot declare both 'command' and 'script'"
        )
    if sum(kind in node_definition for kind in _NODE_KINDS) != 1:
        raise WorkflowError(
            f"{node_prefix}declare exactly one of"
            " 'agent', 'command', 'script', 'map', 'gate', or 'steer'"
        )


def _validate_node_name(node_name: str, fail: Callable[[str], NoReturn]) -> None:
    """Fail when the node name is reserved or ends with '#'."""
    if node_name in _RESERVED_NAMES:
        fail(f"'{node_name}' is reserved and cannot name a node")
    if node_name.endswith("#"):
        fail("a node name cannot end with '#'")


def _validate_non_agent_node(
    node_definition: NodeDefinition, fail: Callable[[str], NoReturn]
) -> list[str]:
    """Check a command, script, map, gate, or steer node and return its outcomes."""
    kind = find_node_kind(node_definition)
    if kind in ("command", "map") and "outcomes" not in node_definition:
        fail(f"a {kind} node must declare a non-empty 'outcomes' list")
    if kind == "steer" and "outcomes" in node_definition:
        fail("a steer node cannot declare 'outcomes'")
    if kind != "command" and "store" in node_definition:
        fail(f"a {kind} node cannot declare 'store'")
    if kind in _NODE_KINDS_WITHOUT_PROCESS and "read" in node_definition:
        fail(f"a {kind} node cannot declare 'read'")
    if kind in _NODE_KINDS_WITHOUT_PROCESS and "access" in node_definition:
        fail(f"a {kind} node cannot declare 'access'")
    for setting in _AGENT_SETTINGS:
        if setting in node_definition:
            fail(f"a {kind} node cannot declare '{setting}'")
    if kind in ("gate", "steer") and "budget" in node_definition:
        fail(f"a {kind} node cannot declare 'budget'")
    if kind == "steer" and "transitions" in node_definition:
        fail("a steer node cannot declare 'transitions'")
    outcome_entries = node_definition.get("outcomes") or _DEFAULT_OUTCOME_ENTRIES[kind]
    return [entry.name for entry in outcome_entries]


def _validate_agent_node(
    node_definition: NodeDefinition,
    defaults: _Defaults,
    fail: Callable[[str], NoReturn],
) -> list[str]:
    """Check an agent node and return its outcomes."""
    outcomes = [entry.name for entry in node_definition.get("outcomes", ())]
    if not outcomes:
        fail("an agent node must declare a non-empty 'outcomes' list")
    settings = resolve_agent_settings(node_definition, defaults)
    harness = settings["harness"]
    if harness is None:
        fail("'harness' is set neither on the node nor in [defaults]")
    if harness not in HARNESS_NAMES:
        accepted = ", ".join(repr(name) for name in HARNESS_NAMES)
        fail(f"harness '{harness}' is not supported; accepted: {accepted}")
    for setting in ("model", "effort"):
        if settings[setting] is None:
            fail(f"'{setting}' is set neither on the node nor in [defaults.{harness}]")
    return outcomes


def _validate_transitions(
    node_definition: NodeDefinition,
    outcomes: list[str],
    nodes: dict[str, NodeDefinition],
    fanned_out_by: dict[str, str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Check the transitions and the budget transition of a node."""
    transitions = node_definition.get("transitions", {})
    for outcome in outcomes:
        if outcome not in transitions:
            fail(f"missing a transition for outcome '{outcome}'")
    for transition_key, transition in transitions.items():
        if transition_key not in outcomes:
            fail(f"transition key '{transition_key}' is not an outcome of the node")
        targets = (
            [("", transition)]
            if isinstance(transition, str)
            else _check_transition_entries(
                f"'transitions.{transition_key}': ",
                cast(list[dict[str, str]], transition),
                fail,
            )
        )
        for target_prefix, target in targets:
            if target == "ESCALATE" and target not in nodes:
                fail(
                    f"{target_prefix}transition target 'ESCALATE' does not exist;"
                    " declare a steer node and target it"
                )
            _validate_target(target_prefix, target, nodes, fanned_out_by, fail)
    node_budget = node_definition.get("budget", {})
    for budget_key, transition in node_budget.get("transitions", {}).items():
        message_prefix = f"'budget.transitions.{budget_key}': "
        if budget_key not in node_budget:
            fail(f"{message_prefix}the node declares no visit budget")
        _validate_budget_transition(
            message_prefix,
            cast(str | list[dict[str, str]], transition),
            nodes,
            fanned_out_by,
            fail,
        )


def _check_transition_entries(
    message_prefix: str,
    entry_tables: list[dict[str, str]],
    fail: Callable[[str], NoReturn],
) -> Iterator[tuple[str, str]]:
    """Check 'to' and 'when' of each transition entry and yield its message prefix and target."""
    for entry_number, entry_table in enumerate(entry_tables, start=1):
        entry_prefix = f"{message_prefix}transition entry {entry_number}: "
        if "to" not in entry_table:
            fail(f"{entry_prefix}missing 'to'")
        is_last_entry = entry_number == len(entry_tables)
        if not is_last_entry and "when" not in entry_table:
            fail(f"{entry_prefix}every transition entry but the last holds 'when'")
        if is_last_entry and "when" in entry_table:
            fail(f"{entry_prefix}the last transition entry holds no 'when'")
        yield entry_prefix, entry_table["to"]


def _validate_target(
    message_prefix: str,
    target: str,
    nodes: dict[str, NodeDefinition],
    fanned_out_by: dict[str, str],
    fail: Callable[[str], NoReturn],
) -> None:
    """Check that a target is END, CONTINUE, or a node that no map node fans out."""
    if target not in (END, CONTINUE) and target not in nodes:
        fail(f"{message_prefix}transition target '{target}' does not exist")
    if target in fanned_out_by:
        fail(
            f"{message_prefix}transition target '{target}' is fanned out by map node"
            f" '{fanned_out_by[target]}'"
        )


def _validate_node(
    workflow_name: str,
    nodes: dict[str, NodeDefinition],
    defaults: _Defaults,
    fanned_out_by: dict[str, str],
    node_name: str,
    node_definition: NodeDefinition,
) -> None:
    node_prefix = f"{workflow_name}: node '{node_name}': "

    def fail(rule: str) -> NoReturn:
        raise WorkflowError(f"{node_prefix}{rule}")

    _validate_node_name(node_name, fail)
    _validate_node_kind(node_prefix, node_definition)
    if "agent" not in node_definition:
        outcomes = _validate_non_agent_node(node_definition, fail)
    else:
        outcomes = _validate_agent_node(node_definition, defaults, fail)
    _validate_outcome_names(node_prefix, outcomes)
    if "LIMIT" in node_definition.get("transitions", {}) and "LIMIT" not in outcomes:
        fail(f"'transitions.LIMIT': declare [nodes.{node_name}.budget.transitions] visits")
    if node_name not in fanned_out_by:
        _validate_transitions(node_definition, outcomes, nodes, fanned_out_by, fail)
        return
    # The only node of a branch may declare no `transitions`.
    is_only_node = nodes[fanned_out_by[node_name]]["branches"].get(node_name) == [node_name]
    if is_only_node and "transitions" not in node_definition:
        outcomes = []
    # Every existing target of a fanned-out node is a node of its branch.
    _validate_transitions(node_definition, outcomes, nodes, {}, fail)
