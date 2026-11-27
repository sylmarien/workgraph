"""Tests for the user configuration file: the harness command of each spawn of an agent node."""

import json
import re
import tomllib
from pathlib import Path

import pytest

from tests.helpers import (
    FIXTURES_DIR,
    build_claude_session_event,
    build_codex_response,
    build_outcome_response,
    build_pi_response,
    find_flag_value,
    install_script,
    list_run_records,
    mask_durations,
    queue_agent_responses,
    queue_responses,
    read_project_state,
    read_run_state_and_run_records_bytes,
    read_spawn_argv,
    read_spawn_prompts,
    write_rework_project,
    write_user_configuration,
    write_user_configuration_text,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import LOCK_FILE, RUN_STATE_DIR

FIRST_HARNESS_ARGUMENTS = {"claude": "-p", "codex": "exec", "pi": "--mode"}
DONE_RESPONSES = {
    "claude": build_outcome_response("done"),
    "codex": build_codex_response("done"),
    "pi": build_pi_response("done"),
}


def write_agents_project(project: Path, harness: str) -> None:
    """Write the single-node agents workflow for the harness and queue its done response."""
    write_workflow(project, "agents", {"defaults.harness": harness})
    queue_responses(project, DONE_RESPONSES[harness])


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
@pytest.mark.parametrize("other_harnesses_configured", [False, True], ids=["no-file", "others-set"])
def test_a_harness_without_a_harness_command_runs_its_name(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
    other_harnesses_configured: bool,
) -> None:
    write_agents_project(project, harness)
    if other_harnesses_configured:
        other_harnesses = [name for name in FIRST_HARNESS_ARGUMENTS if name != harness]
        write_user_configuration(
            home,
            "every_key",
            {
                f"harnesses.{harness}": None,
                **{f"harnesses.{name}": "no-such-executable" for name in other_harnesses},
            },
        )
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, harness)
    assert argv[0] == FIRST_HARNESS_ARGUMENTS[harness]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, harness) == ["issue #9"]


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_a_string_harness_command_runs_the_executable_on_path(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    special_executable = f"special-{harness}.sh"
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / special_executable
    )
    write_agents_project(project, harness)
    write_user_configuration(home, "every_key", {f"harnesses.{harness}": special_executable})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, special_executable)
    assert argv[0] == FIRST_HARNESS_ARGUMENTS[harness]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, special_executable) == ["issue #9"]
    assert not (project / f"{harness}-calls.txt").exists()


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_a_list_harness_command_runs_its_items_before_the_harness_arguments(
    project: Path,
    home: Path,
    fake_claude: None,
    fake_codex: None,
    fake_pi: None,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    special_executable = f"special-{harness}.sh"
    special_path = project / "tools" / special_executable
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", special_path)
    write_agents_project(project, harness)
    harness_command = [str(special_path), "--profile", "work"]
    write_user_configuration(home, "every_key", {f"harnesses.{harness}": harness_command})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, special_executable)
    assert argv[:3] == ["--profile", "work", FIRST_HARNESS_ARGUMENTS[harness]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, special_executable) == ["issue #9"]


def test_a_separator_at_the_end_of_a_harness_command_precedes_the_harness_arguments(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "wrapper")
    write_agents_project(project, "claude")
    write_user_configuration(home, "every_key", {"harnesses.claude": ["wrapper", "--"]})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "wrapper")
    assert argv[:2] == ["--", FIRST_HARNESS_ARGUMENTS["claude"]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, "wrapper") == ["issue #9"]
    assert not (project / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    ("configured_value", "leading_arguments"),
    [("~/bin/pi", []), (["~/bin/pi", "~/unexpanded"], ["~/unexpanded"])],
    ids=["string", "list"],
)
def test_a_leading_tilde_expands_only_in_the_executable(
    project: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configured_value: str | list[str],
    leading_arguments: list[str],
) -> None:
    # The system directories hold the tools of the fake script and no `pi`.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    install_script(FIXTURES_DIR / "harness" / "fake_harness.sh", home / "bin" / "pi")
    write_agents_project(project, "pi")
    write_user_configuration(home, "every_key", {"harnesses.pi": configured_value})
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "pi")
    assert argv[: len(leading_arguments) + 1] == [*leading_arguments, FIRST_HARNESS_ARGUMENTS["pi"]]
    assert "issue #9" not in argv
    assert read_spawn_prompts(project, "pi") == ["issue #9"]


def test_a_resumed_spawn_and_its_fallback_run_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_rework_project(project)
    queue_responses(
        project,
        build_outcome_response("rework", session="plan-1"),
        "EXIT1",
        build_outcome_response("done"),
    )
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    assert main(["run", "rework", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: rework\nplan: done\nEND · spent Ns\n"
    assert captured.err == ""
    first_argv, resumed_argv, fallback_argv = read_spawn_argv(project, "special-claude.sh")
    assert "--resume" not in first_argv
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert "--resume" not in fallback_argv
    assert not (project / "claude-calls.txt").exists()


def test_resume_runs_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_workflow(project, "agents")
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == "node 'plan': agent exited with code 2\n"
    queue_responses(project, DONE_RESPONSES["claude"])
    assert main(["resume"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    first_argv, resumed_argv = read_spawn_argv(project, "special-claude.sh")
    assert "--resume" not in first_argv
    assert find_flag_value(resumed_argv, "--resume") == "plan-1"
    assert not (project / "claude-calls.txt").exists()


def test_fanned_out_agent_node_runs_run_the_harness_command(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_script(
        FIXTURES_DIR / "harness" / "fake_harness.sh", project / "bin" / "special-claude.sh"
    )
    write_workflow(project, "fan_agents")
    queue_agent_responses(project, "linter", build_outcome_response("pass"))
    queue_agent_responses(project, "reviewer", build_outcome_response("pass"))
    queue_agent_responses(project, "summarizer", DONE_RESPONSES["claude"])
    write_user_configuration(home, "every_key", {"harnesses.claude": "special-claude.sh"})
    assert main(["run", "fan_agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    lines = mask_durations(captured.out).splitlines()
    assert sorted(lines[:3]) == ["checks/lint: pass", "checks/review: pass", "checks/smoke: pass"]
    assert lines[3:] == ["checks: pass", "summarize: done", "END · spent Ns"]
    assert captured.err == ""
    spawns = read_spawn_argv(project, "special-claude.sh")
    assert sorted(find_flag_value(argv, "--agent") for argv in spawns) == [
        "linter",
        "reviewer",
        "summarizer",
    ]
    assert not (project / "claude-calls.txt").exists()


def test_a_missing_harness_executable_fails_the_node_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_agents_project(project, "claude")
    write_user_configuration(home, "every_key", {"harnesses.claude": "no-such-claude"})
    assert main(["run", "agents", "issue #9"]) == 2
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: failure\nfailure at plan · spent Ns\n"
    assert captured.err == (
        "node 'plan': spawn failure: [Errno 2] No such file or directory: 'no-such-claude'\n"
    )
    assert not (project / "claude-calls.txt").exists()


def read_toml_error_reason(configuration_text: str) -> str:
    """Return the reason the TOML parser gives for the text, which is not valid TOML."""
    with pytest.raises(tomllib.TOMLDecodeError) as error_info:
        tomllib.loads(configuration_text)
    return str(error_info.value)


INVALID_HARNESS_COMMAND_VALUES = {
    "empty-string": "",
    "empty-list": [],
    "list-of-empty-string": [""],
    "integer": 3,
    "list-with-integer": ["x", 3],
}
INVALID_RUN_RECORDS_DIRECTORY_VALUES = {
    "relative": "records",
    "user-home": "~user/records",
    "not-a-string": 3,
}
# A fixture name with its overrides, or the content of a file that does not parse as TOML.
CaseConfiguration = tuple[str, dict[str, object]] | str | bytes
# The pytest id of each case maps to the configuration and the message after `<path>: `.
INVALID_CONFIGURATION_CASES: dict[str, tuple[CaseConfiguration, str]] = {
    "unknown-top-level-key": (("unknown_top_level_key", {}), "unknown key 'editor'"),
    "unknown-harness": (
        ("every_key", {"harnesses": {"gemini": "x"}}),
        "unknown key 'harnesses.gemini'",
    ),
    "harnesses-not-a-table": (
        ("every_key", {"harnesses": "claude"}),
        "'harnesses' must be a table",
    ),
    **{
        f"{harness}-{value_name}": (
            ("every_key", {f"harnesses.{harness}": value}),
            f"'harnesses.{harness}' must be a non-empty string"
            " or a non-empty list of non-empty strings",
        )
        for harness in ["claude", "codex", "pi"]
        for value_name, value in INVALID_HARNESS_COMMAND_VALUES.items()
    },
    **{
        f"run-records-directory-{value_name}": (
            ("every_key", {"run_records_directory": value}),
            "'run_records_directory' must be an absolute path, ~, or a path that starts with ~/",
        )
        for value_name, value in INVALID_RUN_RECORDS_DIRECTORY_VALUES.items()
    },
    "invalid-toml": ("[harnesses", f"invalid TOML: {read_toml_error_reason('[harnesses')}"),
    "invalid-utf-8": (
        b"\xff",
        "invalid TOML: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte",
    ),
}


def write_case_configuration(home: Path, configuration: CaseConfiguration) -> Path:
    """Write the fixture with its overrides, or the text of a file that does not parse as TOML."""
    if isinstance(configuration, tuple):
        return write_user_configuration(home, *configuration)
    return write_user_configuration_text(home, configuration)


@pytest.mark.parametrize(
    ("configuration", "message"),
    INVALID_CONFIGURATION_CASES.values(),
    ids=INVALID_CONFIGURATION_CASES.keys(),
)
def test_an_invalid_user_configuration_file_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    configuration: CaseConfiguration,
    message: str,
) -> None:
    write_agents_project(project, "claude")
    assert main(["run", "agents", "issue #9"]) == 0
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    configuration_path = write_case_configuration(home, configuration)
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: {message}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


@pytest.mark.parametrize(
    ("configuration", "message"),
    INVALID_CONFIGURATION_CASES.values(),
    ids=INVALID_CONFIGURATION_CASES.keys(),
)
def test_an_invalid_user_configuration_file_refuses_the_resume(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    configuration: CaseConfiguration,
    message: str,
) -> None:
    write_workflow(project, "agents")
    queue_responses(project, build_claude_session_event("plan-1") + "\tEXIT2")
    assert main(["run", "agents", "issue #9"]) == 2
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    configuration_path = write_case_configuration(home, configuration)
    assert main(["resume"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: {message}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


VALID_MOUNT = {"source": "/srv/x", "mode": "ro"}
VALID_NETWORK_RULE = {"hosts": ["example.com"]}
VALID_VARIABLE_ENTRY = {"set": {"WG_MODE": "read"}}
RESERVED_VARIABLE_NAMES = (
    "HOME",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "PI_CODING_AGENT_DIR",
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
    "CLAUDE_CODE_PROXY_RESOLVES_HOSTS",
    "WORKGRAPH_STORE",
    "WORKGRAPH_HANDOFF",
    "WORKGRAPH_INSTRUCTION",
)
HOSTS_SHAPE = (
    "a non-empty list of host or host:port strings, with host of ASCII letters, digits,"
    " '.', and '-', and port from 1 to 65535"
)
LOOPBACK_PORTS_SHAPE = "a non-empty list of integers from 1 to 65535"
CATALOG_NAME_SHAPE = "a non-empty string of ASCII letters, digits, '_', and '-'"
GROUP_SHAPE = "a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'"
VARIABLE_NAME_SHAPE = (
    "a non-empty string of ASCII letters, digits, and '_' that does not start with a digit"
)
VARIABLE_VALUE_SHAPE = f"a string without a NUL character or a {{ source }} table whose source is {VARIABLE_NAME_SHAPE}"
PATH_SHAPE = "an absolute path, ~, or a path that starts with ~/"
SOURCE_SHAPE = 'an absolute path, ~, a path that starts with ~/, "@tree", or "@git"'
SANDBOXING_SHAPE = '"podman" or "none"'
SELINUX_SHAPE = '"confined" or "disabled"'
MODE_SHAPE = '"ro" or "rw"'
HOME_SHAPE = '"claude", "codex", "pi", "copilot", or "amp"'
EXCLUDE_SHAPE = "a non-empty list of relative globs with no empty, '.', or '..' component"
INCLUDE_SHAPE = (
    "a non-empty list of relative globs with no empty, '.', or '..' component"
    " and of { pattern, copy } tables that hold such a glob and a boolean"
)
NETWORK_WITHOUT_A_KEY_MESSAGE = "'networks.web' must hold 'hosts', 'loopback_ports', or 'open'"
OPEN_WITH_HOSTS_MESSAGE = "'networks.web.open' is not allowed when 'networks.web.hosts' is set"
VARIABLE_ENTRY_SET_SHAPE_MESSAGE = "'variables.token.set' must be a non-empty table"
VARIABLE_ENTRY_WITHOUT_SET_MESSAGE = "'variables.token.set' is required"
VARIABLE_ENTRY_OPTIONAL_SHAPE_MESSAGE = "'variables.token.optional' must be a boolean"
VARIABLE_ENTRY_UNKNOWN_KEY_MESSAGE = "unknown key 'variables.token.owner'"
VARIABLE_VALUE_MESSAGE = f"'variables.token.set.WG_MODE' must be {VARIABLE_VALUE_SHAPE}"
VARIABLE_NAME_1A_MESSAGE = (
    f"variable name '1A' in 'variables.token.set' must be {VARIABLE_NAME_SHAPE}"
)
AMP_HOME_DESTINATION_MESSAGE = (
    "'mounts.cache.destination' must be \"~/.local/share/amp\" when 'mounts.cache.home' is \"amp\""
)
# The pytest id of each case maps to the overrides of every_key and the message after `<path>: `.
INVALID_SANDBOXING_KEY_CASES: dict[str, tuple[dict[str, object], str]] = {
    "podman-not-a-table": ({"podman": "image"}, "'podman' must be a table"),
    "podman-unknown-key": ({"podman": {"registry": "x"}}, "unknown key 'podman.registry'"),
    "podman-image-empty": ({"podman.image": ""}, "'podman.image' must be a non-empty string"),
    "podman-image-integer": ({"podman.image": 3}, "'podman.image' must be a non-empty string"),
    "podman-selinux-unknown-value": (
        {"podman.selinux": "relabel"},
        f"'podman.selinux' must be {SELINUX_SHAPE}",
    ),
    "podman-selinux-boolean": (
        {"podman.selinux": True},
        f"'podman.selinux' must be {SELINUX_SHAPE}",
    ),
    "mounts-not-a-table": ({"mounts": "cache"}, "'mounts' must be a table"),
    "mount-not-a-table": ({"mounts.cache": "x"}, "'mounts.cache' must be a table"),
    "mount-name-with-space": (
        {"mounts": {"bad name": VALID_MOUNT}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "mount-name-with-dot": (
        {"mounts": {"a.b": VALID_MOUNT}},
        f"catalog name 'a.b' must be {CATALOG_NAME_SHAPE}",
    ),
    "mount-name-empty": (
        {"mounts": {"": VALID_MOUNT}},
        f"catalog name '' must be {CATALOG_NAME_SHAPE}",
    ),
    "mount-name-checked-before-table": (
        {"mounts": {"bad name": "x"}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "mount-unknown-key": (
        {"mounts.cache": {**VALID_MOUNT, "owner": "x"}},
        "unknown key 'mounts.cache.owner'",
    ),
    "mount-without-source": (
        {"mounts.cache.source": None},
        "'mounts.cache.source' is required",
    ),
    "mount-without-mode": (
        {"mounts.cache.mode": None},
        "'mounts.cache.mode' is required",
    ),
    "mount-without-source-and-mode": ({"mounts.cache": {}}, "'mounts.cache.source' is required"),
    "mount-source-relative": (
        {"mounts.cache.source": "relative/dir"},
        f"'mounts.cache.source' must be {SOURCE_SHAPE}",
    ),
    "mount-source-of-another-user": (
        {"mounts.cache.source": "~other/x"},
        f"'mounts.cache.source' must be {SOURCE_SHAPE}",
    ),
    "mount-source-empty": (
        {"mounts.cache.source": ""},
        f"'mounts.cache.source' must be {SOURCE_SHAPE}",
    ),
    "mount-source-integer": (
        {"mounts.cache.source": 3},
        f"'mounts.cache.source' must be {SOURCE_SHAPE}",
    ),
    "mount-source-unknown-at-name": (
        {"mounts.cache.source": "@work"},
        f"'mounts.cache.source' must be {SOURCE_SHAPE}",
    ),
    "mount-destination-relative": (
        {"mounts.cache.destination": "relative/dir"},
        f"'mounts.cache.destination' must be {PATH_SHAPE}",
    ),
    "mount-destination-of-another-user": (
        {"mounts.cache.destination": "~other/x"},
        f"'mounts.cache.destination' must be {PATH_SHAPE}",
    ),
    "mount-destination-on-tree": (
        {"mounts.cache.source": "@tree"},
        "'mounts.cache.destination' is not allowed when 'mounts.cache.source' is \"@tree\"",
    ),
    "mount-destination-on-git": (
        {"mounts.cache.source": "@git"},
        "'mounts.cache.destination' is not allowed when 'mounts.cache.source' is \"@git\"",
    ),
    "mount-optional-string": (
        {"mounts.cache": {**VALID_MOUNT, "optional": "yes"}},
        "'mounts.cache.optional' must be a boolean",
    ),
    "mount-optional-integer": (
        {"mounts.cache": {**VALID_MOUNT, "optional": 1}},
        "'mounts.cache.optional' must be a boolean",
    ),
    "mount-include-string": (
        {"mounts.cache": {**VALID_MOUNT, "include": "uv"}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-empty-list": (
        {"mounts.cache": {**VALID_MOUNT, "include": []}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-parent-component": (
        {"mounts.cache": {**VALID_MOUNT, "include": ["../x"]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-absolute": (
        {"mounts.cache": {**VALID_MOUNT, "include": ["/x"]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-dot-component": (
        {"mounts.cache": {**VALID_MOUNT, "include": ["a/./b"]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-empty-component": (
        {"mounts.cache": {**VALID_MOUNT, "include": ["a//b"]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-table-without-copy": (
        {"mounts.cache": {**VALID_MOUNT, "include": [{"pattern": "uv"}]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-table-with-an-extra-key": (
        {
            "mounts.cache": {
                **VALID_MOUNT,
                "include": [{"pattern": "uv", "copy": True, "mode": "ro"}],
            }
        },
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-include-table-copy-string": (
        {"mounts.cache": {**VALID_MOUNT, "include": [{"pattern": "uv", "copy": "yes"}]}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-exclude-parent-component": (
        {"mounts.cache": {**VALID_MOUNT, "exclude": ["../x"]}},
        f"'mounts.cache.exclude' must be {EXCLUDE_SHAPE}",
    ),
    "mount-exclude-empty-list": (
        {"mounts.cache": {**VALID_MOUNT, "exclude": []}},
        f"'mounts.cache.exclude' must be {EXCLUDE_SHAPE}",
    ),
    "mount-exclude-integer-item": (
        {"mounts.cache": {**VALID_MOUNT, "exclude": [1]}},
        f"'mounts.cache.exclude' must be {EXCLUDE_SHAPE}",
    ),
    "mount-copy-string": (
        {"mounts.cache": {**VALID_MOUNT, "copy": "yes"}},
        "'mounts.cache.copy' must be a boolean",
    ),
    "mount-include-message-before-copy-message": (
        {"mounts.cache": {**VALID_MOUNT, "include": "uv", "copy": "yes"}},
        f"'mounts.cache.include' must be {INCLUDE_SHAPE}",
    ),
    "mount-destination-shape-before-run-source-refusal": (
        {"mounts.cache.source": "@tree", "mounts.cache.destination": "relative/dir"},
        f"'mounts.cache.destination' must be {PATH_SHAPE}",
    ),
    "mount-required-key-before-run-source-refusal": (
        {"mounts.cache.source": "@tree", "mounts.cache.mode": None},
        "'mounts.cache.mode' is required",
    ),
    "mount-mode-unknown-value": (
        {"mounts.cache.mode": "rx"},
        f"'mounts.cache.mode' must be {MODE_SHAPE}",
    ),
    "mount-mode-integer": (
        {"mounts.cache.mode": 1},
        f"'mounts.cache.mode' must be {MODE_SHAPE}",
    ),
    "mount-home-unknown-harness": (
        {"mounts.cache": {"source": "/srv/x", "mode": "rw", "home": "bogus"}},
        f"'mounts.cache.home' must be {HOME_SHAPE}",
    ),
    "mount-home-integer": (
        {"mounts.cache": {"source": "/srv/x", "mode": "rw", "home": 1}},
        f"'mounts.cache.home' must be {HOME_SHAPE}",
    ),
    "mount-home-on-read-only": (
        {"mounts.cache": {**VALID_MOUNT, "home": "claude"}},
        "'mounts.cache.home' is not allowed when 'mounts.cache.mode' is \"ro\"",
    ),
    "amp-home-mount-outside-the-default-amp-home": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "destination": "~/.workgraph/amp-home",
                "mode": "rw",
                "home": "amp",
            }
        },
        AMP_HOME_DESTINATION_MESSAGE,
    ),
    "amp-home-mount-without-destination-outside-the-default-amp-home": (
        {"mounts.cache": {"source": "/srv/x", "mode": "rw", "home": "amp"}},
        AMP_HOME_DESTINATION_MESSAGE,
    ),
    "amp-home-on-read-only-before-the-destination-message": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "destination": "/srv/y",
                "mode": "ro",
                "home": "amp",
            }
        },
        "'mounts.cache.home' is not allowed when 'mounts.cache.mode' is \"ro\"",
    ),
    "mount-run-source-refusal-before-home-refusal": (
        {
            "mounts.cache": {
                "source": "@tree",
                "mode": "ro",
                "destination": "/srv/x",
                "home": "claude",
            }
        },
        "'mounts.cache.destination' is not allowed when 'mounts.cache.source' is \"@tree\"",
    ),
    "mount-required-key-before-home-refusal": (
        {"mounts.cache": {"source": "/srv/x", "home": "claude"}},
        "'mounts.cache.mode' is required",
    ),
    "networks-not-a-table": ({"networks": "web"}, "'networks' must be a table"),
    "network-rule-not-a-table": ({"networks.web": "x"}, "'networks.web' must be a table"),
    "network-name-with-space": (
        {"networks": {"bad name": VALID_NETWORK_RULE}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "network-unknown-key": (
        {"networks.web": {**VALID_NETWORK_RULE, "udp_ports": [8080]}},
        "unknown key 'networks.web.udp_ports'",
    ),
    "network-without-a-key": ({"networks.web.hosts": None}, NETWORK_WITHOUT_A_KEY_MESSAGE),
    "network-loopback-ports-empty-list": (
        {"networks.web": {"loopback_ports": []}},
        f"'networks.web.loopback_ports' must be {LOOPBACK_PORTS_SHAPE}",
    ),
    "network-loopback-ports-zero": (
        {"networks.web": {"loopback_ports": [0]}},
        f"'networks.web.loopback_ports' must be {LOOPBACK_PORTS_SHAPE}",
    ),
    "network-loopback-ports-above-65535": (
        {"networks.web": {"loopback_ports": [65536]}},
        f"'networks.web.loopback_ports' must be {LOOPBACK_PORTS_SHAPE}",
    ),
    "network-loopback-ports-string-item": (
        {"networks.web": {"loopback_ports": ["80"]}},
        f"'networks.web.loopback_ports' must be {LOOPBACK_PORTS_SHAPE}",
    ),
    "network-loopback-ports-boolean-item": (
        {"networks.web": {"loopback_ports": [True]}},
        f"'networks.web.loopback_ports' must be {LOOPBACK_PORTS_SHAPE}",
    ),
    "network-open-false": (
        {"networks.web": {"open": False}},
        "'networks.web.open' must be true",
    ),
    "network-open-string": (
        {"networks.web": {"open": "yes"}},
        "'networks.web.open' must be true",
    ),
    "network-open-with-hosts": (
        {"networks.web": {**VALID_NETWORK_RULE, "open": True}},
        OPEN_WITH_HOSTS_MESSAGE,
    ),
    "network-open-shape-before-open-with-hosts": (
        {"networks.web": {**VALID_NETWORK_RULE, "open": False}},
        "'networks.web.open' must be true",
    ),
    "network-open-with-hosts-before-localhost-refusal": (
        {"networks.web": {"hosts": ["localhost"], "open": True}},
        OPEN_WITH_HOSTS_MESSAGE,
    ),
    "network-hosts-string": (
        {"networks.web.hosts": "example.com"},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-integer-item": (
        {"networks.web.hosts": ["example.com", 443]},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-empty-list": (
        {"networks.web.hosts": []},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-port-zero": (
        {"networks.web.hosts": ["example.com:0"]},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-port-above-65535": (
        {"networks.web.hosts": ["example.com:65536"]},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-ipv6-loopback": (
        {"networks.web.hosts": ["::1"]},
        f"'networks.web.hosts' must be {HOSTS_SHAPE}",
    ),
    "network-hosts-localhost": (
        {"networks.web.hosts": ["LocalHost"]},
        "'networks.web.hosts' must not list localhost or 127.0.0.1",
    ),
    "network-hosts-loopback-address": (
        {"networks.web.hosts": ["127.0.0.1"]},
        "'networks.web.hosts' must not list localhost or 127.0.0.1",
    ),
    "network-name-also-a-mount": (
        {"mounts.cache": VALID_MOUNT, "networks": {"cache": VALID_NETWORK_RULE}},
        "catalog name 'cache' is defined in 'mounts' and 'networks'",
    ),
    "network-name-also-a-group": (
        {"networks": {"web": VALID_NETWORK_RULE, "base": VALID_NETWORK_RULE}},
        "catalog name 'base' is defined in 'networks' and 'groups'",
    ),
    "mount-message-before-network-message": (
        {"mounts.cache.mode": None, "networks.web.hosts": None},
        "'mounts.cache.mode' is required",
    ),
    "network-message-before-group-message": (
        {"networks.web.hosts": None, "groups.base": ["ghost"]},
        NETWORK_WITHOUT_A_KEY_MESSAGE,
    ),
    "variables-not-a-table": ({"variables": "token"}, "'variables' must be a table"),
    "variable-entry-not-a-table": ({"variables.token": "x"}, "'variables.token' must be a table"),
    "variable-entry-name-with-space": (
        {"variables": {"bad name": VALID_VARIABLE_ENTRY}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "variable-entry-name-checked-before-table": (
        {"variables": {"bad name": "x"}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "variable-entries-checked-in-file-order": (
        {"variables": {"zeta": "x", "alpha": "x"}},
        "'variables.zeta' must be a table",
    ),
    "variable-entry-unknown-key": (
        {"variables.token": {**VALID_VARIABLE_ENTRY, "owner": "x"}},
        VARIABLE_ENTRY_UNKNOWN_KEY_MESSAGE,
    ),
    "variable-entry-set-empty-table": (
        {"variables.token.set": {}},
        VARIABLE_ENTRY_SET_SHAPE_MESSAGE,
    ),
    "variable-entry-set-string": ({"variables.token.set": "x"}, VARIABLE_ENTRY_SET_SHAPE_MESSAGE),
    "variable-entry-optional-string": (
        {"variables.token.optional": "yes"},
        VARIABLE_ENTRY_OPTIONAL_SHAPE_MESSAGE,
    ),
    "variable-entry-without-set": (
        {"variables.token.set": None},
        VARIABLE_ENTRY_WITHOUT_SET_MESSAGE,
    ),
    "variable-entry-unknown-key-before-set-required": (
        {"variables.token": {"owner": "x"}},
        VARIABLE_ENTRY_UNKNOWN_KEY_MESSAGE,
    ),
    "variable-entry-unknown-key-before-optional-shape": (
        {"variables.token": {"owner": "x", "optional": "yes", **VALID_VARIABLE_ENTRY}},
        VARIABLE_ENTRY_UNKNOWN_KEY_MESSAGE,
    ),
    "variable-entry-optional-shape-before-unknown-key": (
        {"variables.token": {"optional": "yes", "owner": "x", **VALID_VARIABLE_ENTRY}},
        VARIABLE_ENTRY_OPTIONAL_SHAPE_MESSAGE,
    ),
    "variable-entry-set-shape-before-optional-shape": (
        {"variables.token": {"set": "x", "optional": "yes"}},
        VARIABLE_ENTRY_SET_SHAPE_MESSAGE,
    ),
    "variable-entry-optional-shape-before-variable-name": (
        {"variables.token": {"optional": "yes", "set": {"1A": "x"}}},
        VARIABLE_ENTRY_OPTIONAL_SHAPE_MESSAGE,
    ),
    "variable-name-starting-with-a-digit": (
        {"variables.token.set": {"1A": "x"}},
        VARIABLE_NAME_1A_MESSAGE,
    ),
    "variable-name-with-a-dash": (
        {"variables.token.set": {"A-B": "x"}},
        f"variable name 'A-B' in 'variables.token.set' must be {VARIABLE_NAME_SHAPE}",
    ),
    "variable-name-empty": (
        {"variables.token.set": {"": "x"}},
        f"variable name '' in 'variables.token.set' must be {VARIABLE_NAME_SHAPE}",
    ),
    **{
        f"variable-name-reserved-{reserved_name}": (
            {"variables.token.set": {reserved_name: "x"}},
            f"variable name '{reserved_name}' in 'variables.token.set' is reserved by workgraph",
        )
        for reserved_name in RESERVED_VARIABLE_NAMES
    },
    "variable-name-before-variable-value": (
        {"variables.token.set": {"1A": False}},
        VARIABLE_NAME_1A_MESSAGE,
    ),
    "variable-reservation-before-variable-value": (
        {"variables.token.set": {"HOME": False}},
        "variable name 'HOME' in 'variables.token.set' is reserved by workgraph",
    ),
    "variable-value-before-the-name-of-a-later-variable": (
        {"variables.token.set": {"WG_MODE": False, "1A": "x"}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-false": ({"variables.token.set": {"WG_MODE": False}}, VARIABLE_VALUE_MESSAGE),
    "variable-value-integer": ({"variables.token.set": {"WG_MODE": 1}}, VARIABLE_VALUE_MESSAGE),
    "variable-value-nul": ({"variables.token.set": {"WG_MODE": "a\0b"}}, VARIABLE_VALUE_MESSAGE),
    "variable-value-empty-source": (
        {"variables.token.set": {"WG_MODE": {"source": ""}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-source-with-a-dash": (
        {"variables.token.set": {"WG_MODE": {"source": "A-B"}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-source-starting-with-a-digit": (
        {"variables.token.set": {"WG_MODE": {"source": "1A"}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-source-integer": (
        {"variables.token.set": {"WG_MODE": {"source": 1}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-source-with-another-key": (
        {"variables.token.set": {"WG_MODE": {"source": "A", "other": "B"}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-value-table-without-source": (
        {"variables.token.set": {"WG_MODE": {}}},
        VARIABLE_VALUE_MESSAGE,
    ),
    "variable-entry-name-also-a-mount": (
        {"variables": {"cache": VALID_VARIABLE_ENTRY}},
        "catalog name 'cache' is defined in 'mounts' and 'variables'",
    ),
    "variable-entry-name-also-a-network-rule": (
        {"variables": {"web": VALID_VARIABLE_ENTRY}},
        "catalog name 'web' is defined in 'networks' and 'variables'",
    ),
    "variable-entry-name-also-a-group": (
        {"variables": {"base": VALID_VARIABLE_ENTRY}},
        "catalog name 'base' is defined in 'variables' and 'groups'",
    ),
    "variable-entry-set-checked-before-name-space": (
        {"variables": {"cache": {"set": {"WG_MODE": False}}}},
        f"'variables.cache.set.WG_MODE' must be {VARIABLE_VALUE_SHAPE}",
    ),
    "network-message-before-variable-message": (
        {"networks.web.hosts": None, "variables.token.set": None},
        NETWORK_WITHOUT_A_KEY_MESSAGE,
    ),
    "variable-message-before-group-message": (
        {"variables.token.set": None, "groups.base": ["ghost"]},
        VARIABLE_ENTRY_WITHOUT_SET_MESSAGE,
    ),
    "containers-not-a-table": ({"containers": "nested"}, "'containers' must be a table"),
    "container-setting-not-a-table": (
        {"containers.nested": "x"},
        "'containers.nested' must be a table",
    ),
    "container-setting-name-with-space": (
        {"containers": {"bad name": {"unmask_proc": True}}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "container-setting-unknown-key": (
        {"containers.nested": {"unmask_proc": True, "privileged": True}},
        "unknown key 'containers.nested.privileged'",
    ),
    "container-setting-unmask-proc-string": (
        {"containers.nested.unmask_proc": "yes"},
        "'containers.nested.unmask_proc' must be a boolean",
    ),
    "container-setting-without-unmask-proc": (
        {"containers.nested": {}},
        "'containers.nested.unmask_proc' is required",
    ),
    "container-setting-name-also-a-mount": (
        {"containers": {"cache": {"unmask_proc": True}}},
        "catalog name 'cache' is defined in 'mounts' and 'containers'",
    ),
    "container-setting-name-also-a-network-rule": (
        {"containers": {"web": {"unmask_proc": True}}},
        "catalog name 'web' is defined in 'networks' and 'containers'",
    ),
    "container-setting-name-also-a-variable-entry": (
        {"containers": {"token": {"unmask_proc": True}}},
        "catalog name 'token' is defined in 'variables' and 'containers'",
    ),
    "container-setting-name-also-a-group": (
        {"containers": {"base": {"unmask_proc": True}}},
        "catalog name 'base' is defined in 'containers' and 'groups'",
    ),
    "variable-message-before-container-message": (
        {"variables.token.set": None, "containers.nested": {}},
        VARIABLE_ENTRY_WITHOUT_SET_MESSAGE,
    ),
    "container-message-before-group-message": (
        {"containers.nested": {}, "groups.base": ["ghost"]},
        "'containers.nested.unmask_proc' is required",
    ),
    "groups-not-a-table": ({"groups": "x"}, "'groups' must be a table"),
    "group-empty-list": ({"groups.base": []}, f"'groups.base' must be {GROUP_SHAPE}"),
    "group-integer-member": ({"groups.base": [1]}, f"'groups.base' must be {GROUP_SHAPE}"),
    "group-member-with-a-space": (
        {"groups.base": ["bad name"]},
        f"'groups.base' must be {GROUP_SHAPE}",
    ),
    "group-name-with-space": (
        {"groups": {"bad name": ["cache"]}},
        f"catalog name 'bad name' must be {CATALOG_NAME_SHAPE}",
    ),
    "group-name-also-a-mount": (
        {"mounts": {"cache": VALID_MOUNT, "base": VALID_MOUNT}},
        "catalog name 'base' is defined in 'mounts' and 'groups'",
    ),
    "group-member-not-in-the-catalog": (
        {"groups.base": ["ghost"]},
        "group 'base' lists 'ghost', which is not in the catalog",
    ),
    "groups-cycle-of-two": (
        {"groups": {"a": ["b"], "b": ["a"]}},
        "groups form a cycle: a → b → a",
    ),
    "groups-cycle-of-one": ({"groups": {"a": ["a"]}}, "groups form a cycle: a → a"),
    "groups-cycle-reached-from-another-group": (
        {"groups": {"x": ["a"], "a": ["b"], "b": ["a"]}},
        "groups form a cycle: a → b → a",
    ),
    "group-member-checked-before-cycles": (
        {"groups": {"a": ["b"], "b": ["a"], "c": ["ghost"]}},
        "group 'c' lists 'ghost', which is not in the catalog",
    ),
    "mount-message-before-group-message": (
        {"mounts.cache.mode": None, "groups.base": ["ghost"]},
        "'mounts.cache.mode' is required",
    ),
    "group-message-before-podman-image-required": (
        {"podman.image": None, "groups.base": ["ghost"]},
        "group 'base' lists 'ghost', which is not in the catalog",
    ),
}


@pytest.mark.parametrize("sandboxing_mode", ["none", "podman"])
@pytest.mark.parametrize(
    ("overrides", "message"),
    INVALID_SANDBOXING_KEY_CASES.values(),
    ids=INVALID_SANDBOXING_KEY_CASES.keys(),
)
def test_an_invalid_sandboxing_key_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    sandboxing_mode: str,
    overrides: dict[str, object],
    message: str,
) -> None:
    write_agents_project(project, "claude")
    assert main(["run", "agents", "issue #9"]) == 0
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    LOCK_FILE.unlink()
    configuration_path = write_user_configuration(
        home, "every_key", {"sandboxing": sandboxing_mode, **overrides}
    )
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: {message}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert not LOCK_FILE.exists()
    assert len(read_spawn_argv(project)) == 1


@pytest.mark.usefixtures("podman_image_store")
@pytest.mark.parametrize("sandboxing_mode", ["none", "podman"])
def test_a_prepared_mount_that_no_node_lists_loads_in_both_sandboxing_modes(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    sandboxing_mode: str,
) -> None:
    write_workflow(project, "command_with_access")
    write_user_configuration(
        home,
        "every_key",
        {
            "sandboxing": sandboxing_mode,
            "mounts.cache": {
                **VALID_MOUNT,
                "include": ["uv", {"pattern": "bin/*", "copy": True}],
                "exclude": ["uv/cache"],
                "copy": False,
            },
        },
    )
    assert main(["run", "command_with_access", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert not (RUN_STATE_DIR / "mounts").exists()


@pytest.mark.parametrize(
    "sandboxing_value",
    ["docker", "Podman", "", 3, True],
    ids=["unknown-string", "wrong-case", "empty-string", "integer", "boolean"],
)
def test_an_invalid_sandboxing_value_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    sandboxing_value: object,
) -> None:
    write_agents_project(project, "claude")
    assert main(["run", "agents", "issue #9"]) == 0
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    configuration_path = write_user_configuration(
        home, "every_key", {"sandboxing": sandboxing_value}
    )
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: 'sandboxing' must be {SANDBOXING_SHAPE}\n"
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


@pytest.mark.parametrize(
    "podman_overrides",
    [{"podman": None}, {"podman.image": None, "podman.selinux": "disabled"}],
    ids=["no-podman-table", "podman-table-without-image"],
)
def test_podman_sandboxing_without_an_image_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    podman_overrides: dict[str, object],
) -> None:
    write_agents_project(project, "claude")
    assert main(["run", "agents", "issue #9"]) == 0
    capsys.readouterr()
    record_bytes = read_run_state_and_run_records_bytes()
    configuration_path = write_user_configuration(home, "podman", podman_overrides)
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{configuration_path}: 'podman.image' is required when 'sandboxing' is \"podman\"\n"
    )
    assert read_run_state_and_run_records_bytes() == record_bytes
    assert len(read_spawn_argv(project)) == 1


# The fixture name and the overrides of the configuration file of a level.
LevelConfiguration = tuple[str, dict[str, object]]
HOME_MOUNT_MODE_ERROR_CONFIGURATION: LevelConfiguration = (
    "every_key",
    {"mounts.cache": {"source": "/srv/cache", "mode": "rx"}},
)
HOME_MOUNT_MODE_ERROR_MESSAGE = f"'mounts.cache.mode' must be {MODE_SHAPE}"
# The pytest id of each case maps to the configuration of each level that holds a file, the level
# of the file that the message names, and the message after `<path>: `.
CONFIGURATION_ACROSS_LEVELS_CASES: dict[str, tuple[dict[str, LevelConfiguration], str, str]] = {
    "home-shape-error": (
        {"home": HOME_MOUNT_MODE_ERROR_CONFIGURATION},
        "home",
        HOME_MOUNT_MODE_ERROR_MESSAGE,
    ),
    "target-shape-error-first": (
        {
            "home": HOME_MOUNT_MODE_ERROR_CONFIGURATION,
            "target": ("every_key", {"mounts.cache.mode": None}),
        },
        "target",
        "'mounts.cache.mode' is required",
    ),
    "home-shape-error-before-target-member": (
        {
            "home": HOME_MOUNT_MODE_ERROR_CONFIGURATION,
            "target": ("every_key", {"groups.base": ["missing"]}),
        },
        "home",
        HOME_MOUNT_MODE_ERROR_MESSAGE,
    ),
    "target-mount-and-home-network-of-one-name": (
        {
            "target": ("every_key", {}),
            "home": (
                "every_key",
                {"mounts.cache": None, "networks": {"cache": VALID_NETWORK_RULE}},
            ),
        },
        "target",
        "catalog name 'cache' is defined in 'mounts' and 'networks'",
    ),
    "home-mount-and-target-network-of-one-name": (
        {
            "target": (
                "every_key",
                {"mounts.cache": None, "networks": {"cache": VALID_NETWORK_RULE}},
            ),
            "home": ("every_key", {}),
        },
        "target",
        "catalog name 'cache' is defined in 'mounts' and 'networks'",
    ),
    "target-group-with-a-missing-member": (
        {"target": ("every_key", {"groups": {"g": ["missing"]}})},
        "target",
        "group 'g' lists 'missing', which is not in the catalog",
    ),
    "cycle-across-levels": (
        {
            "home": ("every_key", {"groups": {"a": ["b"]}}),
            "target": ("every_key", {"groups": {"b": ["a"]}}),
        },
        "target",
        "groups form a cycle: b → a → b",
    ),
    "invocation-podman-without-image": (
        {"invocation": ("podman", {"podman": None})},
        "invocation",
        "'podman.image' is required when 'sandboxing' is \"podman\"",
    ),
}


@pytest.mark.parametrize(
    ("level_configurations", "named_level", "message"),
    CONFIGURATION_ACROSS_LEVELS_CASES.values(),
    ids=CONFIGURATION_ACROSS_LEVELS_CASES.keys(),
)
def test_an_invalid_configuration_across_levels_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    level_configurations: dict[str, LevelConfiguration],
    named_level: str,
    message: str,
) -> None:
    target = project.parent / "target"
    target.mkdir()
    level_directories = {"target": target, "invocation": project, "home": home}
    write_agents_project(project, "claude")
    queue_responses(target, DONE_RESPONSES["claude"])
    configuration_paths = {
        level: write_user_configuration(level_directories[level], *level_configuration)
        for level, level_configuration in level_configurations.items()
    }
    assert main(["--directory", str(target), "run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_paths[named_level]}: {message}\n"
    assert not (target / RUN_STATE_DIR).exists()
    assert not (target / LOCK_FILE).exists()
    assert not (target / "claude-calls.txt").exists()


@pytest.mark.parametrize(
    "sandboxing_value",
    ["none", None],
    ids=["sandboxing-none", "sandboxing-default"],
)
def test_a_podman_table_without_an_image_loads_when_sandboxing_is_none(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
    sandboxing_value: str | None,
) -> None:
    write_agents_project(project, "claude")
    write_user_configuration(
        home,
        "every_key",
        {"sandboxing": sandboxing_value, "podman.image": None, "podman.selinux": "disabled"},
    )
    assert main(["run", "agents", "issue #9"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "plan: done\nEND · spent Ns\n"
    assert captured.err == ""
    [argv] = read_spawn_argv(project, "claude")
    assert argv[0] == FIRST_HARNESS_ARGUMENTS["claude"]
    assert read_spawn_prompts(project, "claude") == ["issue #9"]


def test_an_unreadable_user_configuration_file_refuses_the_run(
    project: Path,
    home: Path,
    fake_claude: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_agents_project(project, "claude")
    configuration_path = home / ".workgraph" / "config.toml"
    configuration_path.mkdir(parents=True)
    assert main(["run", "agents", "issue #9"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{configuration_path}: Is a directory\n"
    assert not (project / "claude-calls.txt").exists()
    assert not RUN_STATE_DIR.exists()


@pytest.mark.parametrize(
    ("configured_value", "records_path_below_tmp"),
    [("{tmp_path}/records", "records"), ("~/records", "home/records")],
    ids=["absolute", "tilde"],
)
def test_run_creates_the_run_record_under_the_configured_run_records_directory(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
    configured_value: str,
    records_path_below_tmp: str,
) -> None:
    run_records_directory = tmp_path / records_path_below_tmp
    write_workflow(project, "minimal")
    write_user_configuration(
        home,
        "every_key",
        {"run_records_directory": configured_value.format(tmp_path=tmp_path)},
    )
    assert main(["run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records(run_records_directory)
    assert run_record.parent == run_records_directory / "default"
    assert re.fullmatch(r"20260831T100200Z-minimal-[0-9a-f]{4}", run_record.name)
    assert read_project_state()["run_record"] == str(run_record)
    journal_lines = (run_record / "journal.jsonl").read_text().splitlines()
    run_event = json.loads(journal_lines[0])
    assert (run_event["event"], run_event["workflow"], run_event["input"]) == (
        "run",
        "minimal",
        "input",
    )
    assert not (home / ".workgraph" / "run-records").exists()


def test_run_takes_the_run_records_directory_of_the_target_configuration_file(
    project: Path,
    home: Path,
    tmp_path: Path,
    frozen_clock: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    target_records_directory = tmp_path / "target-records"
    home_records_directory = tmp_path / "home-records"
    write_workflow(project, "minimal")
    write_user_configuration(
        target, "every_key", {"run_records_directory": str(target_records_directory)}
    )
    write_user_configuration(
        home, "every_key", {"run_records_directory": str(home_records_directory)}
    )
    assert main(["--directory", str(target), "run", "minimal", "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    [run_record] = list_run_records(target_records_directory)
    assert run_record.parent == target_records_directory / "default"
    assert re.fullmatch(r"20260831T100200Z-minimal-[0-9a-f]{4}", run_record.name)
    assert read_project_state(target)["run_record"] == str(run_record)
    run_event = json.loads((run_record / "journal.jsonl").read_text().splitlines()[0])
    assert (run_event["event"], run_event["workflow"], run_event["input"]) == (
        "run",
        "minimal",
        "input",
    )
    assert not home_records_directory.exists()
    assert not (home / ".workgraph" / "run-records").exists()
