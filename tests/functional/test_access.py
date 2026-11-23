"""Tests of the access node setting: the workflow check and its effect with sandboxing off."""

import os
from pathlib import Path

import pytest

from tests.helpers import (
    CONTAINER_NAME_SUBSTITUTION,
    mask_durations,
    read_container_name,
    read_project_journal,
    write_user_configuration,
    write_workflow,
)
from workgraph.cli import main
from workgraph.run import RUN_DIR

WORKFLOW_NAME = "accessing"
ACCESS_SHAPE_MESSAGE = (
    "'access' must be a list of non-empty strings of ASCII letters, digits, '_', and '-'"
)


@pytest.mark.parametrize("sandboxing", ["none", "podman"])
@pytest.mark.parametrize(
    ("workflow_file_name", "overrides", "expected_message"),
    [
        (
            "command_with_access",
            {"nodes.check.access": "cache"},
            f"{WORKFLOW_NAME}: node 'check': {ACCESS_SHAPE_MESSAGE}",
        ),
        (
            "command_with_access",
            {"nodes.check.access": ["bad name"]},
            f"{WORKFLOW_NAME}: node 'check': {ACCESS_SHAPE_MESSAGE}",
        ),
        (
            "defaults_access",
            {"defaults.access": [""], "nodes.check.access": None},
            f"{WORKFLOW_NAME}: [defaults]: {ACCESS_SHAPE_MESSAGE}",
        ),
        (
            "fan_of_one_with_access",
            {"nodes.checks.access": ["cache"], "nodes.lint.access": None},
            f"{WORKFLOW_NAME}: node 'checks': a map node cannot declare 'access'",
        ),
        (
            "gate_with_access",
            {},
            f"{WORKFLOW_NAME}: node 'approve': a gate node cannot declare 'access'",
        ),
    ],
    ids=["node-string", "node-bad-name", "defaults-empty-name", "map-node", "gate-node"],
)
def test_an_invalid_access_refuses_viz_and_run(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    sandboxing: str,
    workflow_file_name: str,
    overrides: dict[str, object],
    expected_message: str,
) -> None:
    write_user_configuration(home, "podman", {"sandboxing": sandboxing})
    write_workflow(project, workflow_file_name, overrides, WORKFLOW_NAME)
    assert main(["viz", WORKFLOW_NAME]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{expected_message}\n"
    assert main(["run", WORKFLOW_NAME, "input"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{expected_message}\n"
    assert not RUN_DIR.exists()


def test_access_has_no_effect_with_sandboxing_none(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.realpath(tmp_path))
    missing_source = home / "no-such-cache"
    missing_optional_source = home / "no-such-optional-cache"
    missing_home_source = home / "no-such-claude-home"
    prepared_source = home / "prepared-source.txt"
    prepared_source.write_text("content")
    write_user_configuration(
        home,
        "podman",
        {
            "sandboxing": "none",
            "podman.image": "localhost/workgraph-no-such-image",
            "mounts": {
                "cache": {"source": str(missing_source), "mode": "rw"},
                "tree": {"source": "@tree", "mode": "rw"},
                "git": {"source": "@git", "mode": "rw"},
                "optional-cache": {
                    "source": str(missing_optional_source),
                    "mode": "rw",
                    "optional": True,
                },
                "claude-home": {"source": str(missing_home_source), "mode": "rw", "home": "claude"},
                "prepared": {"source": str(prepared_source), "mode": "rw", "include": ["missing"]},
            },
            "networks": {"web": {"hosts": ["example.com"]}},
            "groups": {"everything": ["cache", "tree", "web"]},
        },
    )
    # The command passes only where the test runs, without a proxy: the container name of the
    # test process, the test's variable, no HTTPS_PROXY, a write.
    write_workflow(
        project,
        "command_with_access",
        {
            "nodes.check.command": (
                f'sh -c \'test "{CONTAINER_NAME_SUBSTITUTION}" = "$WG_TEST_CONTAINER_NAME"'
                ' && test "$WG_PROBE" = secret'
                ' && test -z "${HTTPS_PROXY+x}" && touch on-host\''
            ),
            "nodes.check.access": [
                "cache",
                "tree",
                "git",
                "optional-cache",
                "everything",
                "claude-home",
                "prepared",
            ],
        },
        WORKFLOW_NAME,
    )
    monkeypatch.setenv("WG_PROBE", "secret")
    monkeypatch.setenv("WG_TEST_CONTAINER_NAME", read_container_name())
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert (project / "on-host").exists()
    assert not missing_source.exists()
    assert not missing_optional_source.exists()
    assert not missing_home_source.exists()
    assert not (RUN_DIR / "mounts").exists()
    assert "mount_skipped" not in [event["event"] for event in read_project_journal(project)]


def test_a_variable_entry_has_no_effect_with_sandboxing_none(
    project: Path,
    home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_user_configuration(
        home,
        "podman",
        {
            "sandboxing": "none",
            "variables": {
                "token": {
                    "set": {"WG_LITERAL": "literal value", "WG_SOURCED": {"source": "WG_MISSING"}}
                }
            },
        },
    )
    # The command passes only when the entry did not set WG_LITERAL.
    write_workflow(
        project,
        "command_with_access",
        {
            "nodes.check.command": "sh -c 'test -z \"${WG_LITERAL+x}\" && touch on-host'",
            "nodes.check.access": ["token"],
        },
        WORKFLOW_NAME,
    )
    monkeypatch.delenv("WG_LITERAL", raising=False)
    monkeypatch.delenv("WG_MISSING", raising=False)
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert (project / "on-host").exists()
    assert "variable_skipped" not in [event["event"] for event in read_project_journal(project)]
