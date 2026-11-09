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
