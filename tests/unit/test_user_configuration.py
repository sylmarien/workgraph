"""Tests for the user configuration file read by `load_user_configuration`, called without a run."""

from pathlib import Path

import pytest

from tests.helpers import write_user_configuration
from workgraph.user_configuration import (
    ContainerSetting,
    HostVariable,
    Mount,
    NetworkRule,
    UserConfiguration,
    VariableEntry,
    load_user_configuration,
)


def test_load_user_configuration_without_a_file_returns_the_harness_names_and_sandboxing_none() -> (
    None
):
    assert load_user_configuration() == UserConfiguration(
        harness_commands={"claude": ["claude"], "codex": ["codex"], "pi": ["pi"]},
        sandboxing="none",
        podman_image=None,
        podman_selinux="confined",
        mounts={},
    )


def test_load_user_configuration_expands_the_tilde_and_defaults_the_destination_to_the_source(
    home: Path,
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

    assert load_user_configuration() == UserConfiguration(
        harness_commands={"claude": ["claude"], "codex": ["codex"], "pi": ["pi"]},
        sandboxing="podman",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts={
            "cache": Mount(f"{home}/cache", f"{home}/cache", read_only=False),
            "notes": Mount("/srv/notes", f"{home}/notes", read_only=True),
        },
    )


def test_load_user_configuration_keeps_a_run_git_source_as_written_and_reads_optional(
    home: Path,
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

    assert load_user_configuration().mounts == {
        "tree": Mount("@tree", "@tree", read_only=True, optional=True),
        "git": Mount("@git", "@git", read_only=False),
    }


def test_load_user_configuration_reads_optional_false_as_not_optional(home: Path) -> None:
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"cache": {"source": "/srv/x", "mode": "rw", "optional": False}}},
    )

    mounts = load_user_configuration().mounts

    assert mounts == {"cache": Mount("/srv/x", "/srv/x", read_only=False, optional=False)}
    assert mounts["cache"].optional is False


def test_load_user_configuration_reads_the_home_of_a_mount(home: Path) -> None:
    write_user_configuration(
        home,
        "podman",
        {"mounts": {"codex-home": {"source": "/srv/codex-home", "mode": "rw", "home": "codex"}}},
    )

    assert load_user_configuration().mounts == {
        "codex-home": Mount("/srv/codex-home", "/srv/codex-home", read_only=False, home="codex")
    }


def test_load_user_configuration_reads_include_exclude_and_copy_of_a_prepared_mount(
    home: Path,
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

    mounts = load_user_configuration().mounts

    assert mounts["prepared"].include == ("uv", ("bin/*", True))
    assert mounts["prepared"].exclude == ("uv/cache",)
    assert mounts["prepared"].copy is False
    assert mounts["plain"].include is None
    assert mounts["plain"].exclude is None
    assert mounts["plain"].copy is None


def test_load_user_configuration_reads_the_groups_in_file_order_and_keeps_a_member_listed_twice(
    home: Path,
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "mounts": {"cache": {"source": "/srv/cache", "mode": "rw"}},
            "groups": {"outer": ["base"], "base": ["cache", "cache"]},
        },
    )

    assert list(load_user_configuration().groups.items()) == [
        ("outer", ["base"]),
        ("base", ["cache", "cache"]),
    ]


def test_load_user_configuration_reads_the_hosts_of_a_network_rule_lowercase_with_the_default_port_and_once(
    home: Path,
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

    assert load_user_configuration().networks == {
        "web": NetworkRule(frozenset({("example.com", 443), ("api.example.com", 8443)}))
    }


def test_load_user_configuration_reads_a_group_that_lists_a_network_rule(home: Path) -> None:
    write_user_configuration(
        home,
        "podman",
        {"networks": {"web": {"hosts": ["example.com"]}}, "groups": {"net": ["web"]}},
    )

    user_configuration = load_user_configuration()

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
    home: Path, configured_rule: dict[str, object], expected_rule: NetworkRule
) -> None:
    write_user_configuration(home, "podman", {"networks": {"web": configured_rule}})

    assert load_user_configuration().networks == {"web": expected_rule}


@pytest.mark.parametrize("unmask_proc", [True, False])
def test_load_user_configuration_reads_a_container_setting_and_a_group_that_lists_it(
    home: Path, unmask_proc: bool
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "containers": {"nested": {"unmask_proc": unmask_proc}},
            "groups": {"podman": ["nested"]},
        },
    )

    user_configuration = load_user_configuration()

    assert user_configuration.containers == {"nested": ContainerSetting(unmask_proc)}
    assert user_configuration.groups == {"podman": ["nested"]}


def test_load_user_configuration_reads_a_variable_entry_with_a_literal_an_empty_literal_and_a_source_in_set_order(
    home: Path,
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
    expected_variables: dict[str, str | HostVariable] = {
        "WG_LITERAL": "literal value",
        "WG_EMPTY": "",
        "WG_RENAMED": HostVariable("WG_HOST_SOURCE"),
    }

    variables = load_user_configuration().variables

    assert variables == {
        "github-read-token": VariableEntry(variables=expected_variables, optional=False)
    }
    assert list(variables["github-read-token"].variables) == list(expected_variables)
    assert variables["github-read-token"].optional is False


def test_load_user_configuration_reads_a_group_that_lists_a_variable_entry(home: Path) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "variables": {"token": {"set": {"WG_LITERAL": "literal value"}}},
            "groups": {"credentials": ["token"]},
        },
    )

    user_configuration = load_user_configuration()

    assert user_configuration.groups == {"credentials": ["token"]}
    assert user_configuration.variables == {
        "token": VariableEntry(variables={"WG_LITERAL": "literal value"}, optional=False)
    }
