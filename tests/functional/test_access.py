"""Tests of the access node setting: the workflow check and its effect with sandboxing off."""

from pathlib import Path

import pytest

from tests.helpers import mask_durations, write_user_configuration, write_workflow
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
) -> None:
    missing_source = home / "no-such-cache"
    write_user_configuration(
        home,
        "podman",
        {
            "sandboxing": "none",
            "podman.image": "localhost/workgraph-no-such-image",
            "mounts": {"cache": {"source": str(missing_source), "mode": "rw"}},
        },
    )
    # The command passes only on the host: no container marker file, the test's variable, a write.
    write_workflow(
        project,
        "command_with_access",
        {
            "nodes.check.command": (
                "sh -c 'test ! -e /run/.containerenv && test \"$WG_PROBE\" = secret && touch on-host'"
            ),
            "nodes.check.access": ["cache"],
        },
        WORKFLOW_NAME,
    )
    monkeypatch.setenv("WG_PROBE", "secret")
    assert main(["run", WORKFLOW_NAME, "input"]) == 0
    captured = capsys.readouterr()
    assert mask_durations(captured.out) == "check: pass\nEND · spent Ns\n"
    assert captured.err == ""
    assert (project / "on-host").exists()
    assert not missing_source.exists()
