"""Tests for the user configuration file read by `load_user_configuration`, called without a run."""

from pathlib import Path

from tests.helpers import write_user_configuration
from workgraph.user_configuration import Mount, UserConfiguration, load_user_configuration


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


def test_load_user_configuration_reads_spawn_holder(home: Path) -> None:
    write_user_configuration(home, "every_key", {"spawn_holder": "tmux"})

    assert load_user_configuration() == UserConfiguration(
        harness_commands={"claude": ["claude"], "codex": ["codex"], "pi": ["pi"]},
        sandboxing="none",
        podman_image="docker.io/library/debian:bookworm-slim",
        podman_selinux="confined",
        mounts={"cache": Mount("/srv/x", "/srv/x", read_only=True)},
        groups={"base": ["cache"]},
        spawn_holder="tmux",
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
