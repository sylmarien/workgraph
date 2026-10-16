"""Tests for the command-line entry point."""

import signal
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from tests.helpers import write_workflow, write_workflow_text
from workgraph.cli import main


@pytest.fixture
def build_workflow_project(project: Path) -> Path:
    """Write the minimal workflow into the project dir."""
    write_workflow(project, "minimal")
    return project


def test_no_arguments_prints_help_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "workgraph" in capsys.readouterr().out


def test_console_script_prints_help_and_exits_zero() -> None:
    help_process = subprocess.run(
        ["workgraph", "--help"], capture_output=True, text=True, check=False
    )
    assert help_process.returncode == 0
    assert "workgraph" in help_process.stdout


def test_console_script_prints_its_installed_version() -> None:
    version_process = subprocess.run(
        [str(Path(sys.executable).with_name("workgraph")), "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert version_process.returncode == 0
    assert version_process.stdout == f"workgraph {version('workgraph')}\n"


def test_viz_prints_unicode_box_drawing_by_default(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "minimal"]) == 0
    output = capsys.readouterr().out
    assert not output.isascii()
    assert "check" in output


def test_viz_unicode_flag_matches_the_default(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "minimal"]) == 0
    default_output = capsys.readouterr().out
    assert main(["viz", "--unicode", "minimal"]) == 0
    assert capsys.readouterr().out == default_output


def test_viz_style_flags_are_mutually_exclusive(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["viz", "--unicode", "--mermaid", "minimal"])
    assert excinfo.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_viz_ascii_prints_ascii_only(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "--ascii", "minimal"]) == 0
    output = capsys.readouterr().out
    assert output.isascii()
    assert "check" in output


def test_viz_widens_the_diagram_to_the_terminal_width(
    build_workflow_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "12")
    assert main(["viz", "minimal"]) == 0
    narrow_width = max(len(line) for line in capsys.readouterr().out.splitlines())
    assert narrow_width <= 12
    monkeypatch.setenv("COLUMNS", "200")
    assert main(["viz", "minimal"]) == 0
    wide_width = max(len(line) for line in capsys.readouterr().out.splitlines())
    assert wide_width > narrow_width


def test_viz_widening_does_not_grow_the_diagram_height(
    build_workflow_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "12")
    assert main(["viz", "minimal"]) == 0
    narrow_height = len(capsys.readouterr().out.splitlines())
    monkeypatch.setenv("COLUMNS", "200")
    assert main(["viz", "minimal"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == narrow_height


def test_viz_theme_changes_the_colors(
    build_workflow_project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["viz", "minimal"]) == 0
    default_output = capsys.readouterr().out
    assert main(["viz", "--theme", "mono", "minimal"]) == 0
    assert capsys.readouterr().out != default_output


def test_viz_mermaid_prints_mermaid_source(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "--mermaid", "minimal"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("flowchart TD\n")
    assert "    check([check])" in output
    assert "    check -->|pass| END" in output


def test_viz_ignores_the_directory_flag(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = build_workflow_project.parent / "elsewhere"
    elsewhere.mkdir()
    assert main(["--directory", str(elsewhere), "viz", "--mermaid", "minimal"]) == 0
    assert capsys.readouterr().out.startswith("flowchart TD\n")


def test_nonexistent_directory_is_a_usage_error(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--directory", str(build_workflow_project / "ghost"), "run", "minimal", "input"])
    assert excinfo.value.code == 2
    assert "not a directory" in capsys.readouterr().err


def test_viz_reports_errors_and_returns_one(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["viz", "ghost"]) == 1
    assert "workflow 'ghost' not found" in capsys.readouterr().err


def test_list_workflows_prints_the_bundled_workflows(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    lines = capsys.readouterr().out.splitlines()
    header_indexes = [index for index, line in enumerate(lines) if not line.startswith("    ")]
    assert [lines[index] for index in header_indexes] == [
        "wg  bundled",
        "wg-eco  bundled",
        "wg_codex  bundled",
    ]
    for index in header_indexes:
        assert lines[index + 1].startswith("    ")


def test_list_workflows_prints_errors_descriptions_and_bare_headers(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow_text(project, "build", "start = \n")
    write_workflow(
        project, "described", {"description": "First line.\nSecond line.\n"}, workflow_name="wg"
    )
    write_workflow(home, "minimal", workflow_name="wg_codex")
    write_workflow(home, "minimal", workflow_name="wg-eco")
    assert main(["list-workflows"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 7
    assert lines[0] == "build  project"
    assert lines[1].startswith("    error: build: invalid TOML: ")
    assert lines[2:] == [
        "wg  project",
        "    First line.",
        "    Second line.",
        "wg-eco  home",
        "wg_codex  home",
    ]


def test_list_workflows_strips_blank_lines_around_the_description(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(
        project,
        "described",
        {"description": "\n  \nFirst line.\nSecond line.\n\n"},
        workflow_name="wg",
    )
    assert main(["list-workflows"]) == 0
    assert capsys.readouterr().out.splitlines()[:3] == [
        "wg  project",
        "    First line.",
        "    Second line.",
    ]


def test_list_workflows_prints_only_the_header_for_a_blank_description(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "described", {"description": "  \n\n"}, workflow_name="wg")
    assert main(["list-workflows"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["wg  project", "wg-eco  bundled"]


def test_list_workflows_reports_a_failed_validation_rule_and_returns_zero(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"start": None}, workflow_name="bad")
    assert main(["list-workflows"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        "bad  project",
        "    error: bad: missing top-level 'start'",
    ]


def test_list_workflows_ignores_the_directory_flag(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = build_workflow_project.parent / "elsewhere"
    elsewhere.mkdir()
    assert main(["list-workflows"]) == 0
    output = capsys.readouterr().out
    assert main(["--directory", str(elsewhere), "list-workflows"]) == 0
    assert capsys.readouterr().out == output


def test_list_workflows_prints_plain_text_when_piped(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    assert "\x1b" not in capsys.readouterr().out


def test_list_workflows_styles_only_the_source_on_a_terminal(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["list-workflows"]) == 0
    output = capsys.readouterr().out
    assert "wg  \x1b[38;5;248mbundled\x1b[0m" in output
    assert not any("\x1b" in line for line in output.splitlines() if line.startswith("    "))


def test_an_ignored_sighup_stays_ignored(project: Path) -> None:
    previous_handler = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        main(["status"])
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous_handler)
