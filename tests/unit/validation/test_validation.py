"""Unit tests of the shapes of the values of the workflow file and the configuration files."""

from typing import NamedTuple

import pytest

from workgraph.validation import (
    ACCESS_SHAPE,
    ASCII_NAME_SHAPE,
    BLOCKED_HOSTS_SHAPE,
    EXCLUDE_SHAPE,
    EXIT_SHAPE,
    GROUP_SHAPE,
    HANDOFF_MODE_SHAPE,
    HOME_SHAPE,
    HOSTS_SHAPE,
    INCLUDE_SHAPE,
    LOOPBACK_PORTS_SHAPE,
    MOUNT_MODE_SHAPE,
    MOUNT_PATH_SHAPE,
    MOUNT_SOURCE_SHAPE,
    NAME_LIST_SHAPE,
    NON_EMPTY_TABLE_SHAPE,
    OPEN_SHAPE,
    OUTCOME_LIST_SHAPE,
    READ_ONLY_PATHS_SHAPE,
    SANDBOXING_SHAPE,
    SELINUX_SHAPE,
    SLOT_LIST_SHAPE,
    STRING_OR_STRING_LIST_SHAPE,
    TONE_SHAPE,
    VARIABLE_NAME_SHAPE,
    VARIABLE_VALUE_SHAPE,
    is_ascii_name,
    is_run_mount_source,
    is_variable_name,
    parse_host_entry,
    validate_table,
)


class RefusedTableError(Exception):
    pass


def get_refusal_message(
    table: dict[str, object], field_shapes: dict[str, str], *path_prefix_arguments: str
) -> str | None:
    """Return the text of the error that validate_table raises, or None when it accepts the table."""
    try:
        validate_table(
            "flow: ", table, field_shapes, *path_prefix_arguments, error_type=RefusedTableError
        )
    except RefusedTableError as error:
        return str(error)
    return None


class ShapeRow(NamedTuple):
    """A shape of validate_table with the values that it accepts and the values that it refuses."""

    label: str
    shape: str
    shape_text: str
    accepted_values: list[object]
    refused_values: list[object]


SHAPE_ROWS: list[ShapeRow] = [
    ShapeRow("string", "a string", "a string", ["", "x"], [3, ["x"]]),
    ShapeRow("non-empty-string", "a non-empty string", "a non-empty string", ["x"], ["", 3]),
    ShapeRow(
        "non-empty-question", "a non-empty question", "a non-empty question", ["Ship it?"], ["", 3]
    ),
    ShapeRow("table", "a table", "a table", [{}, {"key": 1}], ["x", []]),
    ShapeRow("boolean", "a boolean", "a boolean", [True, False], ["true", 1, 0]),
    ShapeRow(
        "integer-of-at-least-1",
        "an integer of at least 1",
        "an integer of at least 1",
        [1, 50],
        [0, -1, True, 1.5, "1"],
    ),
    ShapeRow("any-value", "any value", "any value", [3, "x", [], {}, False], []),
    ShapeRow(
        "string-list",
        "a list of strings",
        "a list of strings",
        [[], [""], ["--model", '{"a": 1} {other}']],
        ["--x", [3], [["--x"]], {"x": 1}, ["--x", 3]],
    ),
    ShapeRow(
        "name-list",
        NAME_LIST_SHAPE,
        "a non-empty list of distinct non-empty strings",
        [["a"], ["a", "b"]],
        [[], "a", ["a", ""], ["a", 3], ["a", "a"]],
    ),
    ShapeRow(
        "outcome-list",
        OUTCOME_LIST_SHAPE,
        "a non-empty list of non-empty strings and tables",
        [["done"], ["done", {"name": "x"}], [{}], ["done", "done"]],
        [[], "done", ["done", ""], ["done", 1], [["done"]]],
    ),
    ShapeRow(
        "tone",
        TONE_SHAPE,
        '"success", "attention", "failure", or "neutral"',
        ["success", "attention", "failure", "neutral"],
        ["warning", "", 1],
    ),
    ShapeRow(
        "string-or-string-list",
        STRING_OR_STRING_LIST_SHAPE,
        "a non-empty string or a non-empty list of non-empty strings",
        ["x", ["x", "y"], ["x", "x"]],
        ["", [], [""], 3, ["x", 3]],
    ),
    ShapeRow(
        "ascii-name",
        ASCII_NAME_SHAPE,
        "a non-empty string of ASCII letters, digits, '_', and '-'",
        ["a-B_9"],
        ["", "a b", 3],
    ),
    ShapeRow(
        "slot-list",
        SLOT_LIST_SHAPE,
        "a non-empty list of distinct non-empty strings of ASCII letters, digits, '_', and '-'",
        [["plan"], ["plan", "spec-1"]],
        [[], "plan", ["plan", "plan"], ["a b"], ["plan", 3], ["plan", ""]],
    ),
    ShapeRow(
        "access",
        ACCESS_SHAPE,
        "a list of non-empty strings of ASCII letters, digits, '_', and '-'",
        [[], ["usr", "tree"], ["usr", "usr"]],
        ["usr", ["a b"], [""], [3]],
    ),
    ShapeRow(
        "group",
        GROUP_SHAPE,
        "a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'",
        [["usr"], ["usr", "usr"]],
        [[], "usr", ["a b"], [3]],
    ),
    ShapeRow(
        "hosts",
        HOSTS_SHAPE,
        "a non-empty list of host or host:port strings,"
        " with host of ASCII letters, digits, '.', and '-', and port from 1 to 65535",
        [["example.com"], ["Example.COM:8443", "10.0.0.1"]],
        [
            [],
            "example.com",
            ["example.com", "example.com:0"],
            ["example.com:65536"],
            ["exa mple.com"],
            [3],
        ],
    ),
    ShapeRow(
        "blocked-hosts",
        BLOCKED_HOSTS_SHAPE,
        "a non-empty list of non-empty strings of ASCII letters, digits, '.', and '-'",
        [["example.com"], ["Example.COM", "10.0.0.1"]],
        [
            [],
            "example.com",
            ["example.com", 443],
            ["example.com", ""],
            ["example.com:443"],
            ["exa mple.com"],
        ],
    ),
    ShapeRow(
        "loopback-ports",
        LOOPBACK_PORTS_SHAPE,
        "a non-empty list of integers from 1 to 65535",
        [[1, 65535]],
        [[], 8080, [0], [65536], ["8080"], [True], [8080, 0]],
    ),
    ShapeRow("open", OPEN_SHAPE, "true", [True], [False, "true", 1]),
    ShapeRow(
        "exit",
        EXIT_SHAPE,
        'an integer from 0 to 255, a non-empty list of integers from 0 to 255, or "catchall"',
        [0, 255, [0], [3, 1, 255], "catchall"],
        [256, -1, [], "other", [0, "catchall"], True, [True], 1.0],
    ),
    ShapeRow(
        "handoff-mode",
        HANDOFF_MODE_SHAPE,
        '"output", "stdout", "stderr", "forward", or "none"',
        ["output", "stdout", "stderr", "forward", "none"],
        ["all", "", 1],
    ),
    ShapeRow(
        "variable-name",
        VARIABLE_NAME_SHAPE,
        "a non-empty string of ASCII letters, digits, and '_' that does not start with a digit",
        ["_A9"],
        ["", "9A", 3],
    ),
    ShapeRow(
        "variable-value",
        VARIABLE_VALUE_SHAPE,
        "a string without a NUL character or a { source } table whose source is"
        " a non-empty string of ASCII letters, digits, and '_' that does not start with a digit",
        ["", "value", {"source": "TOKEN"}],
        ["a\0b", 3, {}, {"source": "9A"}, {"source": 3}, {"source": "TOKEN", "extra": "x"}],
    ),
    ShapeRow(
        "non-empty-table",
        NON_EMPTY_TABLE_SHAPE,
        "a non-empty table",
        [{"A": "b"}],
        [{}, "x", ["A"]],
    ),
    ShapeRow(
        "sandboxing", SANDBOXING_SHAPE, '"podman" or "none"', ["podman", "none"], ["docker", "", 3]
    ),
    ShapeRow(
        "selinux",
        SELINUX_SHAPE,
        '"confined" or "disabled"',
        ["confined", "disabled"],
        ["enforcing", True],
    ),
    ShapeRow("mount-mode", MOUNT_MODE_SHAPE, '"ro" or "rw"', ["ro", "rw"], ["wo", 3]),
    ShapeRow(
        "home",
        HOME_SHAPE,
        '"claude", "codex", "pi", "copilot", "amp", or "antigravity"',
        ["claude", "codex", "pi", "copilot", "amp", "antigravity"],
        ["gemini", 3],
    ),
    ShapeRow(
        "mount-path",
        MOUNT_PATH_SHAPE,
        "an absolute path, ~, or a path that starts with ~/",
        ["/srv/x", "~", "~/x"],
        ["records", "~user/records", "", "@tree", 3],
    ),
    ShapeRow(
        "mount-source",
        MOUNT_SOURCE_SHAPE,
        'an absolute path, ~, a path that starts with ~/, "@tree", a path that starts with @tree/, or "@git"',
        ["/srv/x", "~", "~/x", "@tree", "@git", "@tree/.."],
        ["records", "~user/records", "@home", 3],
    ),
    ShapeRow(
        "exclude",
        EXCLUDE_SHAPE,
        "a non-empty list of relative globs with no empty, '.', or '..' component",
        [["*.log"], ["build/**", "a/b"]],
        [
            [],
            "*.log",
            ["/abs"],
            ["a//b"],
            ["a/"],
            ["./a"],
            ["a/.."],
            [""],
            [3],
            [{"pattern": "a", "copy": True}],
        ],
    ),
    ShapeRow(
        "include",
        INCLUDE_SHAPE,
        "a non-empty list of relative globs with no empty, '.', or '..' component"
        " and of { pattern, copy } tables that hold such a glob and a boolean",
        [
            ["*.md"],
            [{"pattern": "docs/*", "copy": True}, "src/**"],
            [{"pattern": "a", "copy": False}],
        ],
        [
            [],
            "*.md",
            ["/abs"],
            ["../a"],
            [3],
            [{"pattern": "a"}],
            [{"pattern": "a", "copy": "yes"}],
            [{"pattern": "../a", "copy": True}],
            [{"pattern": 3, "copy": True}],
            [{"pattern": "a", "copy": True, "extra": 1}],
        ],
    ),
    ShapeRow(
        "read-only-paths",
        READ_ONLY_PATHS_SHAPE,
        "a non-empty list of relative paths with no NUL character"
        " and no empty, '.', or '..' component",
        [[".workgraph"], [".github/workflows", "a/b/c"], ["a", "a"]],
        [
            [],
            ["/a"],
            ["a//b"],
            ["a/../b"],
            ["./a"],
            [""],
            ".workgraph",
            ["a/"],
            ["a\0b"],
            [3],
            ["a", 3],
        ],
    ),
]


@pytest.mark.parametrize(
    ("shape", "value"),
    [
        pytest.param(row.shape, value, id=f"{row.label}-{value!r}")
        for row in SHAPE_ROWS
        for value in row.accepted_values
    ],
)
def test_validate_table_accepts_a_value_of_the_shape(shape: str, value: object) -> None:
    assert get_refusal_message({"field": value}, {"field": shape}) is None


@pytest.mark.parametrize(
    ("shape", "shape_text", "value"),
    [
        pytest.param(row.shape, row.shape_text, value, id=f"{row.label}-{value!r}")
        for row in SHAPE_ROWS
        for value in row.refused_values
    ],
)
def test_validate_table_refuses_a_value_that_is_not_of_the_shape(
    shape: str, shape_text: str, value: object
) -> None:
    assert (
        get_refusal_message({"field": value}, {"field": shape})
        == f"flow: 'field' must be {shape_text}"
    )


@pytest.mark.parametrize(
    ("table", "field_shapes"),
    [
        pytest.param({}, {"start": "a non-empty string"}, id="empty-table"),
        pytest.param(
            {"start": "check", "nodes": {}},
            {"start": "a non-empty string", "nodes": "a table", "description": "a string"},
            id="two-of-three-fields",
        ),
    ],
)
def test_validate_table_returns_none_for_a_table_that_holds_only_fields_of_their_shapes(
    table: dict[str, object], field_shapes: dict[str, str]
) -> None:
    assert get_refusal_message(table, field_shapes) is None


@pytest.mark.parametrize(
    ("table", "field_shapes", "path_prefix_arguments", "expected_message"),
    [
        pytest.param(
            {"editor": "vim"},
            {"start": "a non-empty string"},
            (),
            "flow: unknown key 'editor'",
            id="unknown-key",
        ),
        pytest.param(
            {"gemini": "x"},
            {"claude": "a string"},
            ("harnesses.",),
            "flow: unknown key 'harnesses.gemini'",
            id="unknown-key-under-a-path-prefix",
        ),
        pytest.param(
            {"visits": 0},
            {"visits": "an integer of at least 1"},
            ("limits.",),
            "flow: 'limits.visits' must be an integer of at least 1",
            id="refused-value-under-a-path-prefix",
        ),
        pytest.param(
            {"first": 3, "second": 3},
            {"first": "a string", "second": "a string"},
            (),
            "flow: 'first' must be a string",
            id="first-of-two-refused-values",
        ),
        pytest.param(
            {"editor": 3, "first": 3},
            {"first": "a string"},
            (),
            "flow: unknown key 'editor'",
            id="unknown-key-before-a-refused-value",
        ),
    ],
)
def test_validate_table_raises_for_the_first_unknown_key_or_refused_value(
    table: dict[str, object],
    field_shapes: dict[str, str],
    path_prefix_arguments: tuple[str, ...],
    expected_message: str,
) -> None:
    assert get_refusal_message(table, field_shapes, *path_prefix_arguments) == expected_message


@pytest.mark.parametrize("value", ["@tree", "@git", "@tree/", "@tree/..", "@tree//sub/"])
def test_is_run_mount_source_returns_true_for_a_run_git_source_and_a_path_of_the_run_working_tree(
    value: str,
) -> None:
    assert is_run_mount_source(value) is True


@pytest.mark.parametrize("value", ["@tree..", "@treefoo", "@git/hooks", "tree/sub", "/srv/x", 3])
def test_is_run_mount_source_returns_false_for_any_other_value(value: object) -> None:
    assert is_run_mount_source(value) is False


@pytest.mark.parametrize("value", ["a-B_9"])
def test_is_ascii_name_returns_true_for_a_string_of_ascii_letters_digits_underscores_and_hyphens(
    value: str,
) -> None:
    assert is_ascii_name(value) is True


@pytest.mark.parametrize("value", ["", "a b", "a.b", "é", "a\n", 3])
def test_is_ascii_name_returns_false_for_any_other_value(value: object) -> None:
    assert is_ascii_name(value) is False


@pytest.mark.parametrize("value", ["_A9", "a"])
def test_is_variable_name_returns_true_for_ascii_letters_digits_and_underscores_without_a_leading_digit(
    value: str,
) -> None:
    assert is_variable_name(value) is True


@pytest.mark.parametrize("value", ["", "9A", "A-B", "é", "A\n", 3])
def test_is_variable_name_returns_false_for_any_other_value(value: object) -> None:
    assert is_variable_name(value) is False


@pytest.mark.parametrize("value", ["example.com", "Example.COM"])
def test_parse_host_entry_returns_the_lowercase_host_and_the_port_443_for_an_entry_without_a_port(
    value: str,
) -> None:
    assert parse_host_entry(value) == ("example.com", 443)


@pytest.mark.parametrize(
    ("value", "expected_host_and_port"),
    [
        ("example.com:8443", ("example.com", 8443)),
        ("example.com:1", ("example.com", 1)),
        ("example.com:65535", ("example.com", 65535)),
        ("10.0.0.1:22", ("10.0.0.1", 22)),
    ],
)
def test_parse_host_entry_returns_the_host_and_the_port_of_a_host_port_entry(
    value: str, expected_host_and_port: tuple[str, int]
) -> None:
    assert parse_host_entry(value) == expected_host_and_port


@pytest.mark.parametrize(
    "value",
    [
        "example.com:0",
        "example.com:65536",
        "example.com:123456",
        "example.com:",
        ":443",
        "",
        "exa mple.com",
        "example_1.com",
        "example.com:80:80",
        "[::1]:443",
        443,
    ],
)
def test_parse_host_entry_returns_none_for_an_invalid_entry(value: object) -> None:
    assert parse_host_entry(value) is None
