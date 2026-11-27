"""Tests for the command-line entry point."""

import os
import signal
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from tests.helpers import write_workflow, write_workflow_text
from workgraph.cli import main


def build_workflow_file_path(base_directory: Path, workflow_name: str) -> str:
    """Return the real path of a workflow file written under the base directory."""
    return os.path.realpath(base_directory / ".workgraph" / "workflows" / f"{workflow_name}.toml")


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


def test_viz_falls_back_to_the_invocation_level(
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


def test_help_lists_the_commands_and_describes_the_directory_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "usage: workgraph [-h] [--version] [--directory DIRECTORY]\n"
        "                 {run,resume,status,show-node,show-journal,viz,list-workflows,remove-run-records}\n"
        "                 ...\n"
        "\n"
        "Graph workflow orchestrator.\n"
        "\n"
        "positional arguments:\n"
        "  {run,resume,status,show-node,show-journal,viz,list-workflows,remove-run-records}\n"
        "    run                 Run a workflow.\n"
        "    resume              Resume a stopped run, or deliver a decision to a\n"
        "                        parked one.\n"
        "    status              Report the state of the run in the directory.\n"
        "    show-node           Review one node run of the run in the directory.\n"
        "    show-journal        List the events of the run in the directory.\n"
        "    viz                 Print a workflow graph.\n"
        "    list-workflows      List the workflows run resolves, with their labels,\n"
        "                        paths, and descriptions.\n"
        "    remove-run-records  Remove the run records whose run started before an\n"
        "                        age.\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --version             show program's version number and exit\n"
        "  --directory DIRECTORY\n"
        "                        Directory that the run executes in, keeps its run\n"
        "                        state directory in, and resolves files from first.\n"
    )
    assert captured.err == ""


def test_resume_help_names_the_units_of_add_time(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["resume", "--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "usage: workgraph resume [-h] [--decision {accept,reject}]\n"
        "                        [--feedback FEEDBACK] [--add-time ADD_TIME]\n"
        "                        [--add-cost ADD_COST] [--instruction INSTRUCTION]\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --decision {accept,reject}\n"
        "                        Decision for the gate the run parked at.\n"
        "  --feedback FEEDBACK   Feedback delivered with a reject.\n"
        "  --add-time ADD_TIME   Grant the run more time: seconds, or a number with\n"
        "                        unit s, m, h, or d.\n"
        "  --add-cost ADD_COST   Grant the run more cost, in USD.\n"
        "  --instruction INSTRUCTION\n"
        "                        Instruction delivered to the node run the resume\n"
        "                        starts.\n"
    )
    assert captured.err == ""


def test_remove_run_records_help_lists_its_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["remove-run-records", "--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "usage: workgraph remove-run-records [-h] --older-than OLDER_THAN\n"
        "                                    [--include-stopped] [--dry-run]\n"
        "\n"
        "options:\n"
        "  -h, --help            show this help message and exit\n"
        "  --older-than OLDER_THAN\n"
        "                        Age of the run records to remove: seconds, or a number\n"
        "                        with unit s, m, h, or d.\n"
        "  --include-stopped     Also remove the run record of a stopped run.\n"
        "  --dry-run             Print the run records that the command would remove,\n"
        "                        and remove none.\n"
    )
    assert captured.err == ""


def test_viz_of_a_missing_workflow_names_the_three_levels(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = project.parent / "target"
    target.mkdir()
    assert main(["--directory", str(target), "viz", "missing"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "workflow 'missing' not found in a .workgraph/workflows directory of the target"
        " directory, the invocation directory, or the home directory\n"
    )


def test_list_workflows_prints_nothing_when_no_level_holds_a_workflow(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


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
    assert lines[0] == f"build  target  {build_workflow_file_path(project, 'build')}"
    assert lines[1].startswith("    error: build: invalid TOML: ")
    assert lines[2:] == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        "    First line.",
        "    Second line.",
        f"wg-eco  home  {build_workflow_file_path(home, 'wg-eco')}",
        f"wg_codex  home  {build_workflow_file_path(home, 'wg_codex')}",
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
    assert capsys.readouterr().out.splitlines() == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        "    First line.",
        "    Second line.",
    ]


def test_list_workflows_prints_only_the_header_for_a_blank_description(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "described", {"description": "  \n\n"}, workflow_name="wg")
    write_workflow(home, "minimal", workflow_name="wg-eco")
    assert main(["list-workflows"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"wg  target  {build_workflow_file_path(project, 'wg')}",
        f"wg-eco  home  {build_workflow_file_path(home, 'wg-eco')}",
    ]


def test_list_workflows_reports_a_failed_validation_rule_and_returns_zero(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_workflow(project, "minimal", {"start": None}, workflow_name="bad")
    assert main(["list-workflows"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"bad  target  {build_workflow_file_path(project, 'bad')}",
        "    error: bad: missing top-level 'start'",
    ]


def test_list_workflows_lists_a_workflow_of_the_current_directory_once_as_target(
    build_workflow_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    header_lines = [
        line for line in capsys.readouterr().out.splitlines() if not line.startswith("    ")
    ]
    assert [line for line in header_lines if line.startswith("minimal")] == [
        f"minimal  target  {build_workflow_file_path(build_workflow_project, 'minimal')}"
    ]


def test_list_workflows_prints_the_label_and_the_real_path_of_the_file_run_uses(
    project: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = project.parent / "target"
    levels = [
        ("target", target, "Target description."),
        ("invocation", project, "Invocation description."),
        ("home", home, "Home description."),
    ]
    for _, base_directory, description in levels:
        write_workflow(
            base_directory, "described", {"description": description}, workflow_name="demo"
        )
    for label, base_directory, description in levels:
        assert main(["--directory", str(target), "list-workflows"]) == 0
        captured = capsys.readouterr()
        assert captured.err == ""
        assert captured.out.splitlines() == [
            f"demo  {label}  {build_workflow_file_path(base_directory, 'demo')}",
            f"    {description}",
        ]
        (base_directory / ".workgraph" / "workflows" / "demo.toml").unlink()


def test_list_workflows_prints_plain_text_when_piped(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list-workflows"]) == 0
    assert "\x1b" not in capsys.readouterr().out


def test_list_workflows_styles_the_label_and_the_path_on_a_terminal(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_workflow(project, "described", {"description": "Described."}, workflow_name="wg")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["list-workflows"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"wg  \x1b[38;5;248mtarget  {build_workflow_file_path(project, 'wg')}\x1b[0m",
        "    Described.",
    ]


def test_an_ignored_sigint_still_interrupts(project: Path) -> None:
    previous_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        main(["status"])
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    finally:
        signal.signal(signal.SIGINT, previous_handler)


def test_an_ignored_sighup_stays_ignored(project: Path) -> None:
    previous_handler = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        main(["status"])
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous_handler)
