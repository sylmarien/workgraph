"""Tests for the configuration files read by `load_user_configuration`, called without a run."""

from pathlib import Path

import pytest

from tests.util.workflow_files import (
    VALID_MOUNT,
    map_levels_to_base_directories,
    write_user_configuration,
    write_user_configuration_text,
)
from workgraph.user_configuration import (
    Mount,
    NetworkRule,
    UserConfiguration,
    UserConfigurationError,
    VariableEntry,
    load_user_configuration,
    read_prepare_command,
)


def assert_load_refused(target_directory: Path, configuration_path: Path, message: str) -> None:
    """Assert that loading refuses the configuration file with the message."""
    with pytest.raises(UserConfigurationError) as error:
        load_user_configuration(target_directory)
    assert str(error.value) == f"{configuration_path}: {message}"


def test_load_user_configuration_without_a_file_returns_the_default_harness_commands_and_sandboxing_none(
    home: Path, project: Path
) -> None:
    assert load_user_configuration(project) == UserConfiguration(
        harness_commands={
            "claude": ["claude"],
            "codex": ["codex"],
            "pi": ["pi"],
            "copilot": ["copilot"],
            "amp": ["amp"],
            "antigravity": ["agy"],
        },
        sandboxing="none",
        podman_image=None,
        podman_selinux="confined",
        mounts={},
        run_records_directory=f"{home}/.workgraph/run-records",
    )


def test_load_user_configuration_expands_the_tilde_and_defaults_the_destination_to_the_source(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "cache": {"source": "~/cache", "mode": "rw"},
                "notes": {"source": "/srv/notes", "mode": "ro", "destination": "~/notes/"},
            }
        },
    )

    assert load_user_configuration(project) == UserConfiguration(
        harness_commands={
            "claude": ["claude"],
            "codex": ["codex"],
            "pi": ["pi"],
            "copilot": ["copilot"],
            "amp": ["amp"],
            "antigravity": ["agy"],
        },
        sandboxing="podman",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts={
            "cache": Mount(f"{home}/cache", f"{home}/cache", read_only=False),
            "notes": Mount("/srv/notes", f"{home}/notes", read_only=True),
        },
        run_records_directory=f"{home}/.workgraph/run-records",
    )


def test_load_user_configuration_keeps_a_run_git_source_as_written_and_reads_optional(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "tree": {"source": "@tree", "mode": "ro", "optional": True},
                "git": {"source": "@git", "mode": "rw"},
            }
        },
    )

    assert load_user_configuration(project).mounts == {
        "tree": Mount("@tree", "@tree", read_only=True, optional=True),
        "git": Mount("@git", "@git", read_only=False),
    }


def test_load_user_configuration_reads_optional_false_as_not_optional(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"cache": {"source": "/srv/x", "mode": "rw", "optional": False}}},
    )

    mounts = load_user_configuration(project).mounts

    assert mounts == {"cache": Mount("/srv/x", "/srv/x", read_only=False, optional=False)}
    assert mounts["cache"].optional is False


def test_load_user_configuration_reads_the_home_of_a_mount(home: Path, project: Path) -> None:
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"codex-home": {"source": "/srv/codex-home", "mode": "rw", "home": "codex"}}},
    )

    assert load_user_configuration(project).mounts == {
        "codex-home": Mount("/srv/codex-home", "/srv/codex-home", read_only=False, home="codex")
    }


@pytest.mark.parametrize(
    ("amp_home_mount", "expected_source"),
    [
        (
            {
                "source": "~/.workgraph/amp-home/amp",
                "destination": "~/.local/share/amp",
                "mode": "rw",
                "home": "amp",
            },
            ".workgraph/amp-home/amp",
        ),
        (
            {
                "source": "~/.workgraph/amp-home/amp",
                "destination": "~/.local/share/amp/",
                "mode": "rw",
                "home": "amp",
            },
            ".workgraph/amp-home/amp",
        ),
        (
            {"source": "~/.local/share/amp", "mode": "rw", "home": "amp"},
            ".local/share/amp",
        ),
    ],
    ids=["destination", "destination-with-a-trailing-slash", "source-without-destination"],
)
def test_load_user_configuration_reads_an_amp_harness_command_and_an_amp_home_mount_at_the_default_amp_home(
    home: Path, project: Path, amp_home_mount: dict[str, str], expected_source: str
) -> None:
    write_user_configuration(
        home,
        "podman_harnesses",
        {"harnesses": {"amp": "~/bin/amp"}, "mounts": {"amp-home": amp_home_mount}},
    )

    user_configuration = load_user_configuration(project)

    assert user_configuration.harness_commands["amp"] == [f"{home}/bin/amp"]
    assert user_configuration.mounts == {
        "amp-home": Mount(
            f"{home}/{expected_source}",
            f"{home}/.local/share/amp",
            read_only=False,
            home="amp",
        )
    }


def test_load_user_configuration_reads_an_antigravity_harness_command_and_an_antigravity_home_mount_at_the_default_antigravity_home(  # noqa: E501
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman_harnesses",
        {
            "harnesses": {"antigravity": "~/bin/agy"},
            "mounts": {
                "agy-home": {
                    "source": "~/.workgraph/agy-home",
                    "destination": "~/.gemini",
                    "mode": "rw",
                    "home": "antigravity",
                }
            },
        },
    )

    user_configuration = load_user_configuration(project)

    assert user_configuration.harness_commands["antigravity"] == [f"{home}/bin/agy"]
    assert user_configuration.mounts == {
        "agy-home": Mount(
            f"{home}/.workgraph/agy-home",
            f"{home}/.gemini",
            read_only=False,
            home="antigravity",
        )
    }


def test_load_user_configuration_reads_the_amp_entries_of_the_documented_catalog(
    home: Path, project: Path
) -> None:
    write_user_configuration(project, "amp_catalog")

    user_configuration = load_user_configuration(project)

    assert user_configuration.mounts == {
        "amp-home": Mount(
            f"{home}/.workgraph/amp-home/amp",
            f"{home}/.local/share/amp",
            read_only=False,
            home="amp",
        ),
        "amp-install": Mount(f"{home}/.amp/bin", f"{home}/.amp/bin", read_only=True),
    }
    assert user_configuration.networks == {
        "amp-hosts": NetworkRule(frozenset({("ampcode.com", 443), ("authapi.ampcode.com", 443)}))
    }
    assert user_configuration.groups == {"amp": ["amp-home", "amp-install", "amp-hosts"]}


def test_load_user_configuration_reads_include_exclude_and_copy_of_a_prepared_mount(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "prepared": {
                    "source": "/srv/prepared",
                    "mode": "rw",
                    "include": ["uv", {"pattern": "bin/*", "copy": True}],
                    "exclude": ["uv/cache"],
                    "copy": False,
                },
                "plain": {"source": "/srv/plain", "mode": "rw"},
            }
        },
    )

    mounts = load_user_configuration(project).mounts

    assert mounts["prepared"].include == ("uv", ("bin/*", True))
    assert mounts["prepared"].exclude == ("uv/cache",)
    assert mounts["prepared"].copy is False
    assert mounts["plain"].include is None
    assert mounts["plain"].exclude is None
    assert mounts["plain"].copy is None


def test_load_user_configuration_reads_the_read_only_paths_of_a_mount_once_in_list_order_without_a_path_inside_another(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {
                "guarded": {
                    "source": "@tree",
                    "mode": "rw",
                    "readonly": [
                        "a/b",
                        ".workgraph",
                        "a",
                        ".workgraph",
                        "c/d",
                        ".workgraph-local",
                    ],
                },
                "codex-home": {
                    "source": "/srv/codex-home",
                    "destination": "/srv/destination",
                    "mode": "rw",
                    "optional": True,
                    "home": "codex",
                    "readonly": ["auth.json"],
                },
                "plain": {"source": "/srv/plain", "mode": "rw"},
            }
        },
    )

    assert load_user_configuration(project).mounts == {
        "guarded": Mount(
            "@tree",
            "@tree",
            read_only=False,
            read_only_paths=(".workgraph", "a", "c/d", ".workgraph-local"),
        ),
        "codex-home": Mount(
            "/srv/codex-home",
            "/srv/destination",
            read_only=False,
            optional=True,
            home="codex",
            read_only_paths=("auth.json",),
        ),
        "plain": Mount("/srv/plain", "/srv/plain", read_only=False, read_only_paths=()),
    }


def test_load_user_configuration_keeps_a_path_of_the_run_working_tree_as_written(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home, "podman", {"mounts": {"sub": {"source": "@tree//sub/", "mode": "ro"}}}
    )

    assert load_user_configuration(project).mounts["sub"].source == "@tree//sub/"


@pytest.mark.parametrize("sandboxing_mode", ["none", "podman"])
@pytest.mark.parametrize("source_kind", ["absolute-file", "home-file", "link-to-a-file"])
def test_load_user_configuration_refuses_readonly_on_a_mount_whose_source_is_a_file(
    home: Path, project: Path, tmp_path: Path, sandboxing_mode: str, source_kind: str
) -> None:
    (tmp_path / "file.txt").write_text("text")
    (home / "notes.txt").write_text("text")
    (tmp_path / "link").symlink_to(tmp_path / "file.txt")
    configured_source, expected_source = {
        "absolute-file": (f"{tmp_path}/file.txt", f"{tmp_path}/file.txt"),
        "home-file": ("~/notes.txt", f"{home}/notes.txt"),
        "link-to-a-file": (f"{tmp_path}/link", f"{tmp_path}/link"),
    }[source_kind]
    configuration_path = write_user_configuration(
        home,
        "every_key",
        {
            "sandboxing": sandboxing_mode,
            "mounts.cache": {"source": configured_source, "mode": "rw", "readonly": ["a"]},
        },
    )

    assert_load_refused(
        project,
        configuration_path,
        f"'mounts.cache.readonly' needs a directory source; {expected_source} is a file; "
        'for a file, use mode = "ro"',
    )


@pytest.mark.parametrize("run_source", ["@tree", "@git", "@tree/sub"])
def test_load_user_configuration_loads_readonly_on_a_run_source_when_the_current_directory_holds_a_file_of_its_name(
    home: Path, project: Path, run_source: str
) -> None:
    (project / run_source).parent.mkdir(exist_ok=True)
    (project / run_source).write_text("text")
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"guarded": {"source": run_source, "mode": "rw", "readonly": ["a"]}}},
    )

    assert load_user_configuration(project).mounts == {
        "guarded": Mount(run_source, run_source, read_only=False, read_only_paths=("a",))
    }


def test_load_user_configuration_reports_the_copy_message_of_readonly_before_its_source_message(
    home: Path, project: Path, tmp_path: Path
) -> None:
    (tmp_path / "file.txt").write_text("text")
    configuration_path = write_user_configuration(
        home,
        "every_key",
        {
            "mounts.cache": {
                "source": f"{tmp_path}/file.txt",
                "mode": "rw",
                "copy": True,
                "readonly": ["a"],
            }
        },
    )

    assert_load_refused(
        project,
        configuration_path,
        "'mounts.cache.readonly' is not allowed when 'mounts.cache.copy' is set",
    )


@pytest.mark.parametrize(
    "source_kind",
    ["directory", "link-to-a-directory", "missing-path", "link-to-a-missing-target"],
)
def test_load_user_configuration_loads_readonly_on_a_mount_whose_source_is_a_directory_or_is_missing(
    home: Path, project: Path, tmp_path: Path, source_kind: str
) -> None:
    (tmp_path / "directory").mkdir()
    (tmp_path / "link-to-a-directory").symlink_to(tmp_path / "directory")
    (tmp_path / "link-to-a-missing-target").symlink_to(tmp_path / "missing-target")
    source = f"{tmp_path}/{source_kind}"
    write_user_configuration(
        home, "podman", {"mounts": {"cache": {"source": source, "mode": "rw", "readonly": ["a"]}}}
    )

    assert load_user_configuration(project).mounts == {
        "cache": Mount(source, source, read_only=False, read_only_paths=("a",))
    }


def test_load_user_configuration_reads_the_groups_in_file_order_and_keeps_a_member_listed_twice(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {"cache": {"source": "/srv/cache", "mode": "rw"}},
            "groups": {"outer": ["base"], "base": ["cache", "cache"]},
        },
    )

    assert list(load_user_configuration(project).groups.items()) == [
        ("outer", ["base"]),
        ("base", ["cache", "cache"]),
    ]


def test_load_user_configuration_reads_the_hosts_of_a_network_rule_lowercase_with_the_default_port_and_once(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "networks": {
                "web": {"hosts": ["Example.COM", "example.com:443", "api.example.com:8443"]}
            }
        },
    )

    assert load_user_configuration(project).networks == {
        "web": NetworkRule(frozenset({("example.com", 443), ("api.example.com", 8443)}))
    }


def test_load_user_configuration_reads_a_group_that_lists_a_network_rule(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {"networks": {"web": {"hosts": ["example.com"]}}, "groups": {"net": ["web"]}},
    )

    user_configuration = load_user_configuration(project)

    assert user_configuration.groups == {"net": ["web"]}
    assert user_configuration.networks == {"web": NetworkRule(frozenset({("example.com", 443)}))}


@pytest.mark.parametrize(
    ("configured_rule", "expected_rule"),
    [
        (
            {"loopback_ports": [11434, 8080, 11434]},
            NetworkRule(frozenset(), frozenset({8080, 11434})),
        ),
        ({"open": True}, NetworkRule(frozenset(), open=True)),
        (
            {"hosts": ["example.com"], "loopback_ports": [8080]},
            NetworkRule(frozenset({("example.com", 443)}), frozenset({8080})),
        ),
        (
            {"open": True, "blocked_hosts": ["Example.COM", "example.com", "www.example.com"]},
            NetworkRule(
                frozenset(),
                open=True,
                blocked_hosts=frozenset({"example.com", "www.example.com"}),
            ),
        ),
        (
            {"open": True, "loopback_ports": [8080], "blocked_hosts": ["example.com"]},
            NetworkRule(frozenset(), frozenset({8080}), True, frozenset({"example.com"})),
        ),
    ],
    ids=[
        "loopback-ports-listed-twice",
        "open",
        "hosts-and-loopback-ports",
        "open-and-blocked-hosts-in-mixed-case-listed-twice",
        "open-loopback-ports-and-blocked-hosts",
    ],
)
def test_load_user_configuration_reads_the_keys_of_a_network_rule(
    home: Path, project: Path, configured_rule: dict[str, object], expected_rule: NetworkRule
) -> None:
    write_user_configuration(home, "podman", {"networks": {"web": configured_rule}})

    assert load_user_configuration(project).networks == {"web": expected_rule}


@pytest.mark.parametrize("unmask_proc", [True, False])
def test_load_user_configuration_reads_a_container_setting_and_a_group_that_lists_it(
    home: Path, project: Path, unmask_proc: bool
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "containers": {"nested": {"unmask_proc": unmask_proc}},
            "groups": {"podman": ["nested"]},
        },
    )

    user_configuration = load_user_configuration(project)

    assert list(user_configuration.containers) == ["nested"]
    assert user_configuration.containers["nested"].unmask_proc is unmask_proc
    assert user_configuration.groups == {"podman": ["nested"]}


def test_load_user_configuration_reads_a_variable_entry_with_a_literal_an_empty_literal_and_a_source_in_set_order(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {
                "github-read-token": {
                    "set": {
                        "WG_LITERAL": "literal value",
                        "WG_EMPTY": "",
                        "WG_RENAMED": {"source": "WG_HOST_SOURCE"},
                    }
                }
            }
        },
    )

    variables = load_user_configuration(project).variables
    variable_entry = variables["github-read-token"]

    assert list(variables) == ["github-read-token"]
    assert list(variable_entry.variables) == ["WG_LITERAL", "WG_EMPTY", "WG_RENAMED"]
    assert variable_entry.variables["WG_LITERAL"] == "literal value"
    assert variable_entry.variables["WG_EMPTY"] == ""
    host_variable = variable_entry.variables["WG_RENAMED"]
    assert not isinstance(host_variable, str)
    assert host_variable.name == "WG_HOST_SOURCE"
    assert variable_entry.optional is False


def test_load_user_configuration_reads_a_group_that_lists_a_variable_entry(
    home: Path, project: Path
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {"token": {"set": {"WG_LITERAL": "literal value"}}},
            "groups": {"credentials": ["token"]},
        },
    )

    user_configuration = load_user_configuration(project)

    assert user_configuration.groups == {"credentials": ["token"]}
    assert user_configuration.variables == {
        "token": VariableEntry(variables={"WG_LITERAL": "literal value"}, optional=False)
    }


@pytest.fixture
def target_with_home_and_target_configuration_files(
    home: Path, project: Path, tmp_path: Path
) -> Path:
    """Write `home_level` into the home directory and `target_level` into a new target directory."""
    target = tmp_path / "target"
    target.mkdir()
    write_user_configuration(home, "home_level")
    write_user_configuration(target, "target_level")
    return target


def test_load_user_configuration_merges_sandboxing_podman_and_harnesses_key_by_key(
    target_with_home_and_target_configuration_files: Path,
) -> None:
    user_configuration = load_user_configuration(target_with_home_and_target_configuration_files)

    assert user_configuration.sandboxing == "podman"
    assert user_configuration.podman_image == "target-image"
    assert user_configuration.podman_selinux == "disabled"
    assert user_configuration.harness_commands == {
        "claude": ["target-claude"],
        "codex": ["home-codex"],
        "pi": ["pi"],
        "copilot": ["copilot"],
        "amp": ["amp"],
        "antigravity": ["agy"],
    }


def test_load_user_configuration_without_the_key_returns_the_default_run_records_directory(
    target_with_home_and_target_configuration_files: Path, home: Path
) -> None:
    user_configuration = load_user_configuration(target_with_home_and_target_configuration_files)

    assert user_configuration.run_records_directory == f"{home}/.workgraph/run-records"


@pytest.mark.parametrize(
    ("configured_directory", "expected_directory_template"),
    [("/srv/records", "/srv/records"), ("~", "{home}"), ("~/records", "{home}/records")],
    ids=["absolute", "tilde", "tilde-slash"],
)
def test_load_user_configuration_expands_the_tilde_of_the_run_records_directory(
    home: Path, project: Path, configured_directory: str, expected_directory_template: str
) -> None:
    write_user_configuration(home, "every_key", {"run_records_directory": configured_directory})

    user_configuration = load_user_configuration(project)

    assert user_configuration.run_records_directory == expected_directory_template.format(home=home)


@pytest.mark.parametrize(
    ("configured_command", "expected_command"),
    [
        ("~/bin/pi", ["{home}/bin/pi"]),
        (["~/bin/pi", "~/unexpanded"], ["{home}/bin/pi", "~/unexpanded"]),
        ("~a\0", ["~a\0"]),
    ],
    ids=["string", "list", "nul-character-in-the-user-name"],
)
def test_load_user_configuration_expands_a_leading_tilde_only_in_the_executable(
    home: Path, project: Path, configured_command: str | list[str], expected_command: list[str]
) -> None:
    write_user_configuration(home, "every_key", {"harnesses.pi": configured_command})

    harness_commands = load_user_configuration(project).harness_commands

    assert harness_commands["pi"] == [item.format(home=home) for item in expected_command]


@pytest.mark.parametrize(
    ("target_run_records_directory", "expected_directory"),
    [("/srv/target-records", "/srv/target-records"), (None, "/srv/home-records")],
    ids=["target-and-home", "home-only"],
)
def test_load_user_configuration_takes_the_run_records_directory_of_the_strongest_file_that_sets_it(
    home: Path,
    project: Path,
    tmp_path: Path,
    target_run_records_directory: str | None,
    expected_directory: str,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    write_user_configuration(home, "every_key", {"run_records_directory": "/srv/home-records"})
    write_user_configuration(
        target, "every_key", {"run_records_directory": target_run_records_directory}
    )

    user_configuration = load_user_configuration(target)

    assert user_configuration.run_records_directory == expected_directory


def test_load_user_configuration_takes_sandboxing_from_the_invocation_configuration_file_over_the_home_one(
    target_with_home_and_target_configuration_files: Path, project: Path
) -> None:
    write_user_configuration(project, "podman", {"sandboxing": "none", "podman": None})

    user_configuration = load_user_configuration(target_with_home_and_target_configuration_files)

    assert user_configuration.sandboxing == "none"
    assert user_configuration.podman_image == "target-image"
    assert user_configuration.podman_selinux == "disabled"
    assert user_configuration.harness_commands == {
        "claude": ["target-claude"],
        "codex": ["home-codex"],
        "pi": ["pi"],
        "copilot": ["copilot"],
        "amp": ["amp"],
        "antigravity": ["agy"],
    }


def test_load_user_configuration_replaces_a_catalog_entry_of_the_same_name_as_a_whole(
    home: Path, project: Path
) -> None:
    write_user_configuration(home, "home_level")
    write_user_configuration(project, "target_level")

    user_configuration = load_user_configuration(project)

    assert list(user_configuration.mounts.items()) == [
        ("cache", Mount("/srv/target-cache", "/srv/target-cache", read_only=True, optional=False)),
        ("target-notes", Mount("/srv/target-notes", "/srv/target-notes", read_only=True)),
        ("home-notes", Mount("/srv/home-notes", "/srv/home-notes", read_only=True)),
    ]
    assert user_configuration.networks == {"web": NetworkRule(frozenset(), frozenset({8080}))}
    assert user_configuration.variables == {
        "token": VariableEntry({"WG_TARGET": "target"}, optional=False)
    }
    assert list(user_configuration.containers) == ["nested"]
    assert user_configuration.containers["nested"].unmask_proc is False
    assert user_configuration.groups == {"base": ["target-notes"]}


def test_load_user_configuration_loads_a_target_group_that_lists_a_home_mount(
    home: Path, project: Path
) -> None:
    write_user_configuration(home, "home_level")
    write_user_configuration(project, "target_level", {"groups.base": ["home-notes"]})

    user_configuration = load_user_configuration(project)

    assert user_configuration.groups == {"base": ["home-notes"]}
    assert "home-notes" in user_configuration.mounts


PATH_SHAPE = "an absolute path, ~, or a path that starts with ~/"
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
    "prepare-integer": (
        ("prepare", {"prepare": 1}),
        "'prepare' must be a non-empty string or a non-empty list of non-empty strings",
    ),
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
            f"'run_records_directory' must be {PATH_SHAPE}",
        )
        for value_name, value in INVALID_RUN_RECORDS_DIRECTORY_VALUES.items()
    },
    "invalid-toml": (
        "[harnesses",
        "invalid TOML: Expected ']' at the end of a table declaration (at end of document)",
    ),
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
def test_load_user_configuration_refuses_an_invalid_configuration_file(
    home: Path, project: Path, configuration: CaseConfiguration, message: str
) -> None:
    configuration_path = write_case_configuration(home, configuration)

    assert_load_refused(project, configuration_path, message)


def test_load_user_configuration_refuses_a_configuration_file_that_is_a_directory(
    home: Path, project: Path
) -> None:
    configuration_path = home / ".workgraph" / "config.toml"
    configuration_path.mkdir(parents=True)

    assert_load_refused(project, configuration_path, "Is a directory")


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
BLOCKED_HOSTS_SHAPE = "a non-empty list of non-empty strings of ASCII letters, digits, '.', and '-'"
CATALOG_NAME_SHAPE = "a non-empty string of ASCII letters, digits, '_', and '-'"
GROUP_SHAPE = "a non-empty list of non-empty strings of ASCII letters, digits, '_', and '-'"
VARIABLE_NAME_SHAPE = (
    "a non-empty string of ASCII letters, digits, and '_' that does not start with a digit"
)
VARIABLE_VALUE_SHAPE = f"a string without a NUL character or a {{ source }} table whose source is {VARIABLE_NAME_SHAPE}"
SOURCE_SHAPE = 'an absolute path, ~, a path that starts with ~/, "@tree", a path that starts with @tree/, or "@git"'
SELINUX_SHAPE = '"confined" or "disabled"'
MODE_SHAPE = '"ro" or "rw"'
HOME_SHAPE = '"claude", "codex", "pi", "copilot", "amp", or "antigravity"'
EXCLUDE_SHAPE = "a non-empty list of relative globs with no empty, '.', or '..' component"
INCLUDE_SHAPE = (
    "a non-empty list of relative globs with no empty, '.', or '..' component"
    " and of { pattern, copy } tables that hold such a glob and a boolean"
)
READ_ONLY_PATHS_SHAPE = (
    "a non-empty list of relative paths with no NUL character and no empty, '.', or '..' component"
)
NETWORK_WITHOUT_A_KEY_MESSAGE = "'networks.web' must hold 'hosts', 'loopback_ports', or 'open'"
OPEN_WITH_HOSTS_MESSAGE = "'networks.web.open' is not allowed when 'networks.web.hosts' is set"
BLOCKED_HOSTS_WITHOUT_OPEN_MESSAGE = (
    "'networks.web.blocked_hosts' is not allowed when 'networks.web.open' is not set"
)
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
    "mount-destination-on-a-path-of-the-run-working-tree": (
        {"mounts.cache.source": "@tree/.."},
        "'mounts.cache.destination' is not allowed when 'mounts.cache.source' is \"@tree/..\"",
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
    "amp-home-mount-on-a-path-of-the-run-working-tree": (
        {"mounts.cache": {"source": "@tree/.local/share/amp", "mode": "rw", "home": "amp"}},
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
    "antigravity-home-mount-outside-the-default-antigravity-home": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "destination": "~/.workgraph/agy-home",
                "mode": "rw",
                "home": "antigravity",
            }
        },
        "'mounts.cache.destination' must be \"~/.gemini\""
        " when 'mounts.cache.home' is \"antigravity\"",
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
    "mount-readonly-string": (
        {"mounts.cache": {"source": "/srv/x", "mode": "rw", "readonly": ".workgraph"}},
        f"'mounts.cache.readonly' must be {READ_ONLY_PATHS_SHAPE}",
    ),
    "mount-readonly-on-read-only": (
        {"mounts.cache": {"source": "/srv/x", "mode": "ro", "readonly": ["a"]}},
        "'mounts.cache.readonly' is not allowed when 'mounts.cache.mode' is \"ro\"",
    ),
    **{
        f"mount-readonly-with-{key}": (
            {"mounts.cache": {"source": "/srv/x", "mode": "rw", "readonly": ["a"], key: value}},
            f"'mounts.cache.readonly' is not allowed when 'mounts.cache.{key}' is set",
        )
        for key, value in [("include", ["b"]), ("exclude", ["b"]), ("copy", False)]
    },
    "mount-readonly-mode-message-before-include-message": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "mode": "ro",
                "readonly": ["a"],
                "include": ["b"],
                "exclude": ["b"],
                "copy": False,
            }
        },
        "'mounts.cache.readonly' is not allowed when 'mounts.cache.mode' is \"ro\"",
    ),
    "mount-readonly-include-message-before-exclude-message": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "mode": "rw",
                "readonly": ["a"],
                "include": ["b"],
                "exclude": ["b"],
                "copy": False,
            }
        },
        "'mounts.cache.readonly' is not allowed when 'mounts.cache.include' is set",
    ),
    "mount-readonly-exclude-message-before-copy-message": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "mode": "rw",
                "readonly": ["a"],
                "exclude": ["b"],
                "copy": False,
            }
        },
        "'mounts.cache.readonly' is not allowed when 'mounts.cache.exclude' is set",
    ),
    "amp-home-destination-message-before-readonly-refusal": (
        {
            "mounts.cache": {
                "source": "/srv/x",
                "mode": "rw",
                "home": "amp",
                "readonly": ["a"],
                "include": ["b"],
            }
        },
        AMP_HOME_DESTINATION_MESSAGE,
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
    "network-blocked-hosts-empty-list": (
        {"networks.web": {"open": True, "blocked_hosts": []}},
        f"'networks.web.blocked_hosts' must be {BLOCKED_HOSTS_SHAPE}",
    ),
    "network-open-with-hosts-and-blocked-hosts": (
        {"networks.web": {**VALID_NETWORK_RULE, "open": True, "blocked_hosts": ["example.com"]}},
        OPEN_WITH_HOSTS_MESSAGE,
    ),
    "network-blocked-hosts-only": (
        {"networks.web": {"blocked_hosts": ["example.com"]}},
        BLOCKED_HOSTS_WITHOUT_OPEN_MESSAGE,
    ),
    "network-blocked-hosts-with-loopback-ports": (
        {"networks.web": {"loopback_ports": [8080], "blocked_hosts": ["example.com"]}},
        BLOCKED_HOSTS_WITHOUT_OPEN_MESSAGE,
    ),
    "network-blocked-hosts-without-open-before-localhost-refusal": (
        {"networks.web": {"hosts": ["localhost"], "blocked_hosts": ["example.com"]}},
        BLOCKED_HOSTS_WITHOUT_OPEN_MESSAGE,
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
def test_load_user_configuration_refuses_an_invalid_sandboxing_key_in_both_sandboxing_modes(
    home: Path, project: Path, sandboxing_mode: str, overrides: dict[str, object], message: str
) -> None:
    configuration_path = write_user_configuration(
        home, "every_key", {"sandboxing": sandboxing_mode, **overrides}
    )

    assert_load_refused(project, configuration_path, message)


@pytest.mark.parametrize(
    "sandboxing_value",
    ["docker", "Podman", "", 3, True],
    ids=["unknown-string", "wrong-case", "empty-string", "integer", "boolean"],
)
def test_load_user_configuration_refuses_an_invalid_sandboxing_value(
    home: Path, project: Path, sandboxing_value: object
) -> None:
    configuration_path = write_user_configuration(
        home, "every_key", {"sandboxing": sandboxing_value}
    )

    assert_load_refused(project, configuration_path, '\'sandboxing\' must be "podman" or "none"')


@pytest.mark.parametrize(
    "podman_overrides",
    [{"podman": None}, {"podman.image": None, "podman.selinux": "disabled"}],
    ids=["no-podman-table", "podman-table-without-image"],
)
def test_load_user_configuration_refuses_podman_sandboxing_without_an_image(
    home: Path, project: Path, podman_overrides: dict[str, object]
) -> None:
    configuration_path = write_user_configuration(home, "podman", podman_overrides)

    assert_load_refused(
        project, configuration_path, "'podman.image' is required when 'sandboxing' is \"podman\""
    )


@pytest.mark.parametrize(
    "sandboxing_value", ["none", None], ids=["sandboxing-none", "sandboxing-default"]
)
def test_load_user_configuration_loads_a_podman_table_without_an_image_when_sandboxing_is_none(
    home: Path, project: Path, sandboxing_value: str | None
) -> None:
    write_user_configuration(
        home,
        "every_key",
        {"sandboxing": sandboxing_value, "podman.image": None, "podman.selinux": "disabled"},
    )

    user_configuration = load_user_configuration(project)

    assert user_configuration.sandboxing == "none"
    assert user_configuration.podman_image is None
    assert user_configuration.podman_selinux == "disabled"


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
def test_load_user_configuration_names_the_configuration_file_of_the_level_that_holds_the_error(
    home: Path,
    project: Path,
    tmp_path: Path,
    level_configurations: dict[str, LevelConfiguration],
    named_level: str,
    message: str,
) -> None:
    target_directory = tmp_path / "target"
    target_directory.mkdir()
    level_directories = map_levels_to_base_directories(target_directory, project, home)
    configuration_paths = {
        level: write_user_configuration(level_directories[level], *level_configuration)
        for level, level_configuration in level_configurations.items()
    }

    assert_load_refused(target_directory, configuration_paths[named_level], message)


@pytest.mark.parametrize(
    "configuration_names",
    [{}, {"home": "every_key", "target": "target_level"}],
    ids=["no-file", "files-with-other-keys"],
)
def test_read_prepare_command_returns_none_without_the_key(
    home: Path, project: Path, target_directory: Path, configuration_names: dict[str, str]
) -> None:
    level_directories = map_levels_to_base_directories(target_directory, project, home)
    for level, configuration_name in configuration_names.items():
        write_user_configuration(level_directories[level], configuration_name)

    assert read_prepare_command(target_directory) is None


@pytest.mark.parametrize(
    ("configured_command", "expected_command"),
    [
        ("~/bin/prepare", ["{home}/bin/prepare"]),
        (
            ["~/bin/prepare", "--flag", "two words", "~/kept"],
            ["{home}/bin/prepare", "--flag", "two words", "~/kept"],
        ),
        ("~a\0", ["~a\0"]),
    ],
    ids=["string", "list", "user-name-with-a-nul-character"],
)
def test_read_prepare_command_expands_a_leading_tilde_only_in_the_executable(
    home: Path,
    project: Path,
    configured_command: str | list[str],
    expected_command: list[str],
) -> None:
    write_user_configuration(home, "prepare", {"prepare": configured_command})

    assert read_prepare_command(project) == [item.format(home=home) for item in expected_command]


def test_read_prepare_command_refuses_a_value_of_another_shape(home: Path, project: Path) -> None:
    configuration_path = write_user_configuration(home, "prepare", {"prepare": 1})

    with pytest.raises(UserConfigurationError) as error:
        read_prepare_command(project)

    assert str(error.value) == (
        f"{configuration_path}: 'prepare' must be a non-empty string"
        " or a non-empty list of non-empty strings"
    )


@pytest.mark.parametrize("home_has_prepare", [True, False], ids=["home-prepare", "no-home-prepare"])
@pytest.mark.parametrize("level", ["target", "invocation"])
def test_read_prepare_command_refuses_the_key_in_the_file_of_another_level(
    home: Path, project: Path, target_directory: Path, level: str, home_has_prepare: bool
) -> None:
    if home_has_prepare:
        write_user_configuration(home, "prepare")
    level_directories = map_levels_to_base_directories(target_directory, project, home)
    configuration_path = write_user_configuration(level_directories[level], "prepare")

    with pytest.raises(UserConfigurationError) as error:
        read_prepare_command(target_directory)

    assert str(error.value) == (
        f"{configuration_path}: 'prepare' is allowed only in ~/.workgraph/config.toml"
    )


@pytest.mark.parametrize(
    "target_is_home", [True, False], ids=["home-as-target", "link-to-the-home-level"]
)
def test_read_prepare_command_reads_the_home_level_that_is_also_the_target_level(
    home: Path, project: Path, target_directory: Path, target_is_home: bool
) -> None:
    write_user_configuration(home, "prepare")
    (target_directory / ".workgraph").symlink_to(home / ".workgraph")

    prepare_command = read_prepare_command(home if target_is_home else target_directory)

    assert prepare_command == [f"{home}/bin/prepare"]


@pytest.mark.parametrize(
    ("configuration_text", "message"),
    [
        (None, "Is a directory"),
        (
            "[harnesses",
            "invalid TOML: Expected ']' at the end of a table declaration (at end of document)",
        ),
    ],
    ids=["directory", "invalid-toml"],
)
def test_read_prepare_command_reports_a_file_that_it_cannot_read_or_parse(
    project: Path, target_directory: Path, configuration_text: str | None, message: str
) -> None:
    configuration_path = target_directory / ".workgraph" / "config.toml"
    if configuration_text is None:
        configuration_path.mkdir(parents=True)
    else:
        write_user_configuration_text(target_directory, configuration_text)

    with pytest.raises(UserConfigurationError) as error:
        read_prepare_command(target_directory)

    assert str(error.value) == f"{configuration_path}: {message}"


def test_read_prepare_command_reports_no_other_error_of_a_configuration_file(
    home: Path, project: Path, target_directory: Path
) -> None:
    write_user_configuration(home, "prepare_and_unknown_key")
    write_user_configuration(target_directory, "unknown_top_level_key")

    assert read_prepare_command(target_directory) == [f"{home}/bin/prepare"]


def test_read_prepare_command_reports_the_error_of_the_strongest_file(
    home: Path, project: Path, target_directory: Path
) -> None:
    write_user_configuration(home, "prepare", {"prepare": 1})
    configuration_path = write_user_configuration_text(target_directory, "[harnesses")

    with pytest.raises(UserConfigurationError) as error:
        read_prepare_command(target_directory)

    assert str(error.value) == (
        f"{configuration_path}: invalid TOML: Expected ']' at the end of a table declaration"
        " (at end of document)"
    )


@pytest.mark.parametrize(
    "level_of_target_directory",
    ["invocation", "home", "target"],
    ids=["project-as-target", "home-as-target", "link-to-the-home-level"],
)
def test_load_user_configuration_loads_a_home_configuration_file_with_prepare(
    home: Path, project: Path, target_directory: Path, level_of_target_directory: str
) -> None:
    write_user_configuration(home, "prepare")
    (target_directory / ".workgraph").symlink_to(home / ".workgraph")
    level_directories = map_levels_to_base_directories(target_directory, project, home)

    assert load_user_configuration(
        level_directories[level_of_target_directory]
    ) == UserConfiguration(
        harness_commands={
            "claude": ["claude"],
            "codex": ["codex"],
            "pi": ["pi"],
            "copilot": ["copilot"],
            "amp": ["amp"],
            "antigravity": ["agy"],
        },
        sandboxing="none",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts={},
        run_records_directory=f"{home}/.workgraph/run-records",
    )


@pytest.mark.parametrize(
    ("level", "configured_command"),
    [("target", "~/bin/prepare"), ("invocation", 1)],
    ids=["target-valid-value", "invocation-other-shape"],
)
def test_load_user_configuration_refuses_prepare_in_the_file_of_another_level(
    project: Path,
    target_directory: Path,
    home: Path,
    level: str,
    configured_command: object,
) -> None:
    level_directories = map_levels_to_base_directories(target_directory, project, home)
    configuration_path = write_user_configuration(
        level_directories[level], "prepare", {"prepare": configured_command}
    )

    assert_load_refused(
        target_directory,
        configuration_path,
        "'prepare' is allowed only in ~/.workgraph/config.toml",
    )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({}, "unknown key 'editor'"),
        (
            {"editor": None, "sandboxing": "docker"},
            "'prepare' is allowed only in ~/.workgraph/config.toml",
        ),
    ],
    ids=["unknown-key-first", "level-before-shapes"],
)
def test_load_user_configuration_reports_the_level_of_prepare_after_the_unknown_keys_and_before_the_shapes(
    home: Path,
    project: Path,
    target_directory: Path,
    overrides: dict[str, object],
    message: str,
) -> None:
    configuration_path = write_user_configuration(
        target_directory, "prepare_and_unknown_key", overrides
    )

    assert_load_refused(target_directory, configuration_path, message)
