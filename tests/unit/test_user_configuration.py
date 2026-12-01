"""Tests for the configuration files read by `load_user_configuration`, called without a run."""

from pathlib import Path

import pytest

from tests.helpers import write_user_configuration
from workgraph.user_configuration import (
    Mount,
    NetworkRule,
    UserConfiguration,
    VariableEntry,
    _ContainerSetting,
    _HostVariable,
    load_user_configuration,
)


def test_load_user_configuration_without_a_file_returns_the_harness_names_and_sandboxing_none(
    project: Path,
) -> None:
    assert load_user_configuration(project) == UserConfiguration(
        harness_commands={
            "claude": ["claude"],
            "codex": ["codex"],
            "pi": ["pi"],
            "copilot": ["copilot"],
            "amp": ["amp"],
        },
        sandboxing="none",
        podman_image=None,
        podman_selinux="confined",
        mounts={},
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
        },
        sandboxing="podman",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts={
            "cache": Mount(f"{home}/cache", f"{home}/cache", read_only=False),
            "notes": Mount("/srv/notes", f"{home}/notes", read_only=True),
        },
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
    ],
    ids=["loopback-ports-listed-twice", "open", "hosts-and-loopback-ports"],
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

    assert user_configuration.containers == {"nested": _ContainerSetting(unmask_proc)}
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
    expected_variables: dict[str, str | _HostVariable] = {
        "WG_LITERAL": "literal value",
        "WG_EMPTY": "",
        "WG_RENAMED": _HostVariable("WG_HOST_SOURCE"),
    }

    variables = load_user_configuration(project).variables

    assert variables == {
        "github-read-token": VariableEntry(variables=expected_variables, optional=False)
    }
    assert list(variables["github-read-token"].variables) == list(expected_variables)
    assert variables["github-read-token"].optional is False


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
def target_with_home_and_target_configuration_files(home: Path, tmp_path: Path) -> Path:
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
    assert user_configuration.containers == {"nested": _ContainerSetting(False)}
    assert user_configuration.groups == {"base": ["target-notes"]}


def test_load_user_configuration_loads_a_target_group_that_lists_a_home_mount(
    home: Path, project: Path
) -> None:
    write_user_configuration(home, "home_level")
    write_user_configuration(project, "target_level", {"groups.base": ["home-notes"]})

    user_configuration = load_user_configuration(project)

    assert user_configuration.groups == {"base": ["home-notes"]}
    assert "home-notes" in user_configuration.mounts
