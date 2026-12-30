"""Command-line entry point."""

import argparse
import functools
import itertools
import signal
import sys
from collections.abc import Callable, Iterable
from importlib.metadata import version
from pathlib import Path
from types import FrameType

from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.text import Text
from termaid import render_rich
from termaid.renderer.themes import THEMES

from workgraph.harness.harness import NodeFailure
from workgraph.run import (
    GREY,
    BudgetStop,
    DecisionError,
    NothingToResume,
    Park,
    PrepareCommandError,
    RecordError,
    RunInProgress,
    StoppedRunExists,
    build_take_over_lines,
    check_nodes_of_run_state,
    compute_cost_limit,
    compute_time_limits,
    echo,
    find_stop_reason,
    format_decisions_line,
    format_review_material,
    format_running_line,
    format_stop_line,
    format_stopped_branch_lines,
    format_stopped_run_line,
    get_run_record,
    is_run_lock_held,
    read_journal,
    read_state,
    resume_run,
    run_take_over,
    run_workflow,
)
from workgraph.run_records import remove_run_records
from workgraph.sandboxing.sandboxing import SandboxingError
from workgraph.user_configuration import UserConfigurationError, load_user_configuration
from workgraph.view.graph import GraphFrame, follow_graph, show_graph
from workgraph.view.show import (
    Line,
    StderrLine,
    follow_journal,
    follow_node,
    format_running_branch_lines,
    show_journal,
    show_node,
)
from workgraph.workflow import (
    END,
    WorkflowError,
    list_workflows,
    load_workflow,
    parse_duration,
    render_mermaid,
)


def main(argv: list[str] | None = None) -> int:
    """Run the workgraph command line."""
    # A harness that stops a background command sends SIGTERM and a closed terminal sends SIGHUP;
    # both end the run as Ctrl+C does. A background shell ignores SIGINT, so main sets it too.
    # A SIGHUP that nohup ignores stays ignored.
    has_signal_arrived = False

    def interrupt_at_first_signal(_signal_number: int, _frame: FrameType | None) -> None:
        nonlocal has_signal_arrived
        if not has_signal_arrived:
            has_signal_arrived = True
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, interrupt_at_first_signal)
    signal.signal(signal.SIGTERM, interrupt_at_first_signal)
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        signal.signal(signal.SIGHUP, interrupt_at_first_signal)
    parser = _build_parser()
    args = parser.parse_args(argv)
    match args.command:
        case "run":
            return _run(args)
        case "resume":
            return _resume(args)
        case "status":
            return _print_status(args)
        case "show-node":
            return _report_exit_code(lambda: _print_lines(_get_node_lines(args)))
        case "show-journal":
            return _show_journal_command(args)
        case "viz":
            return _print_viz(args)
        case "list-workflows":
            return _print_workflows(args)
        case "remove-run-records":
            return _remove_run_records_command(args)
        case _:
            parser.print_help()
            return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="workgraph", description="Graph workflow orchestrator.")
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('workgraph-cli')}"
    )
    parser.add_argument(
        "--directory",
        type=_parse_directory_argument,
        default=Path("."),
        help="Directory that the run executes in, keeps its run state directory in, and resolves files from first.",
    )
    subparsers = parser.add_subparsers(dest="command")
    _add_run_parser(subparsers)
    _add_resume_parser(subparsers)
    subparsers.add_parser("status", help="Report the state of the run in the directory.")
    _add_show_node_parser(subparsers)
    _add_show_journal_parser(subparsers)
    _add_viz_parser(subparsers)
    subparsers.add_parser(
        "list-workflows",
        help="List the workflows run resolves, with their labels, paths, and descriptions.",
    )
    _add_remove_run_records_parser(subparsers)
    return parser


def _add_resume_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    resume_parser = subparsers.add_parser(
        "resume", help="Resume a stopped run, or deliver a decision to a parked one."
    )
    resume_parser.add_argument("--decision", help="Decision for the gate the run parked at.")
    resume_parser.add_argument("--feedback", help="Feedback delivered with the decision.")
    resume_parser.add_argument(
        "--outcome",
        help="Outcome of the agent node that the resume would enter,"
        " given without a node run of that node.",
    )
    resume_parser.add_argument("--handoff", help="Handoff delivered with the outcome.")
    for operation, help_text in (
        ("add", "Add to a limit, a variable, a visit count, or a visit budget: <name>=<amount>."),
        (
            "sub",
            "Subtract from a limit, a variable, a visit count, or a visit budget: <name>=<amount>.",
        ),
        ("set", "Set a limit, a variable, a visit count, or a visit budget: <name>=<amount>."),
    ):
        resume_parser.add_argument(
            f"--{operation}",
            dest="value_changes",
            action="append",
            metavar="NAME=AMOUNT",
            type=functools.partial(_parse_value_change_argument, operation),
            help=help_text,
        )
    resume_parser.add_argument(
        "--instruction", help="Instruction delivered to the node run the resume starts."
    )
    resume_parser.add_argument(
        "--interactive",
        nargs="?",
        const=True,
        default=False,
        metavar="NODE",
        help="Open the agent session of the stopped run in an interactive harness session."
        " NODE names an agent node that the resume would enter, or where it would start a branch.",
    )
    resume_parser.add_argument(
        "--print-command",
        action="store_true",
        help="Print the command that opens the agent session, and start no process.",
    )
    resume_parser.set_defaults(report_usage_error=resume_parser.error)


def _add_remove_run_records_parser(
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    remove_run_records_parser = subparsers.add_parser(
        "remove-run-records", help="Remove the run records whose run started before an age."
    )
    remove_run_records_parser.add_argument(
        "--older-than",
        type=_parse_duration_argument,
        required=True,
        help="Age of the run records to remove: seconds, or a number with unit s, m, h, or d.",
    )
    remove_run_records_parser.add_argument(
        "--include-stopped",
        action="store_true",
        help="Also remove the run record of a stopped run.",
    )
    remove_run_records_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the run records that the command would remove, and remove none.",
    )


def _add_run_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    run_parser = subparsers.add_parser("run", help="Run a workflow.")
    run_parser.add_argument("workflow", help="Workflow name.")
    run_parser.add_argument("input", help="Run input, typically an issue ref.")
    run_parser.add_argument(
        "--discard",
        action="store_true",
        help="Wipe the run state directory of a stopped run and start a new run.",
    )


def _add_show_node_parser(
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    show_node_parser = subparsers.add_parser(
        "show-node", help="Review one node run of the run in the directory."
    )
    show_node_parser.add_argument("node_run", help="<node>#<n>, or <node> for its last node run.")
    show_node_parser.add_argument(
        "--raw", action="store_true", help="Print agent stdout as the harness's JSONL lines."
    )
    show_node_parser.add_argument(
        "--follow",
        action="store_true",
        help="Keep printing the node run's output until it ends; its stderr goes to stderr.",
    )


def _add_show_journal_parser(
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    show_journal_parser = subparsers.add_parser(
        "show-journal", help="List the events of the run in the directory."
    )
    show_journal_parser.add_argument(
        "--with-nodes",
        action="store_true",
        help="Print every node run's output before its end line, each line with its origin.",
    )
    show_journal_parser.add_argument(
        "--raw", action="store_true", help="Print agent stdout as the harness's JSONL lines."
    )
    show_journal_parser.add_argument(
        "--follow",
        action="store_true",
        help="Keep printing the events until the run stops.",
    )
    show_journal_parser.add_argument(
        "--until-end",
        action="store_true",
        help="Follow through parks and other stops until END; implies --follow.",
    )
    show_journal_parser.add_argument(
        "--graph",
        action="store_true",
        help="Draw the run's path as a chain instead of the event lines.",
    )


def _add_viz_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    viz_parser = subparsers.add_parser("viz", help="Print a workflow graph.")
    viz_parser.add_argument("workflow", help="Workflow name.")
    style_group = viz_parser.add_mutually_exclusive_group()
    style_group.add_argument(
        "--unicode",
        dest="style",
        action="store_const",
        const="unicode",
        help="Render with Unicode box drawing (default).",
    )
    style_group.add_argument(
        "--ascii",
        dest="style",
        action="store_const",
        const="ascii",
        help="Render with ASCII characters.",
    )
    style_group.add_argument(
        "--mermaid",
        dest="style",
        action="store_const",
        const="mermaid",
        help="Print the mermaid source.",
    )
    viz_parser.add_argument(
        "--theme",
        choices=sorted(THEMES),
        default="default",
        help="Color theme for the unicode and ascii styles.",
    )
    viz_parser.set_defaults(style="unicode")


def _parse_directory_argument(argument: str) -> Path:
    path = Path(argument)
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"'{argument}' is not a directory")
    return path


def _parse_duration_argument(argument: str) -> float:
    try:
        return parse_duration(argument)
    except ValueError as error:
        raise argparse.ArgumentTypeError(error) from error


def _parse_value_change_argument(operation: str, argument: str) -> tuple[str, str, str]:
    """Return the operation, the name, and the amount text of a <name>=<amount> argument."""
    name, equals_sign, amount = argument.partition("=")
    if not equals_sign:
        raise argparse.ArgumentTypeError(f"invalid value '{argument}': expected <name>=<amount>")
    return operation, name, amount


def _run(args: argparse.Namespace) -> int:
    def command_action() -> None:
        run_workflow(
            args.workflow,
            load_workflow(args.workflow, args.directory),
            args.input,
            args.directory,
            discard_stopped_run=args.discard,
        )

    return _report_exit_code(command_action)


def _check_interactive_options(args: argparse.Namespace) -> None:
    """Report the first usage error of --interactive, --print-command, or --handoff, with exit 2."""
    # args.interactive is False without --interactive, True without NODE, and else the text of NODE.
    if args.print_command and args.interactive is False:
        args.report_usage_error("--print-command requires --interactive")
    if args.handoff is not None and args.outcome is None:
        args.report_usage_error("--handoff requires --outcome")
    if args.interactive is False:
        return
    if args.value_changes:
        operation = args.value_changes[0][0]
        args.report_usage_error(f"--interactive does not take --{operation}")
    if args.instruction is not None:
        args.report_usage_error("--interactive does not take --instruction")
    if args.outcome is not None:
        args.report_usage_error("--interactive does not take --outcome")


def _resume(args: argparse.Namespace) -> int:
    _check_interactive_options(args)

    def command_action() -> bool | None:
        named_node = args.interactive if isinstance(args.interactive, str) else None
        if args.print_command:
            for line in build_take_over_lines(
                args.directory, args.decision, args.feedback, named_node
            ):
                print(line)
        elif args.interactive is not False:
            return run_take_over(args.directory, args.decision, args.feedback, named_node)
        else:
            resume_run(
                args.directory,
                args.decision,
                args.feedback,
                args.value_changes or [],
                instruction=args.instruction,
                outcome=args.outcome,
                handoff=args.handoff,
            )
        return None

    return _report_exit_code(command_action)


def _remove_run_records_command(args: argparse.Namespace) -> int:
    try:
        user_configuration = load_user_configuration(args.directory)
    except UserConfigurationError as error:
        print(error, file=sys.stderr)
        return 1
    removed_without_error = remove_run_records(
        Path(user_configuration.run_records_directory),
        args.older_than,
        args.include_stopped,
        args.dry_run,
    )
    return 0 if removed_without_error else 1


def _print_status(args: argparse.Namespace) -> int:
    def command_action() -> None:
        state = read_state(args.directory)
        if state is None:
            raise NothingToResume(f"no run in {args.directory}")
        journal = read_journal(get_run_record(state))
        stop_reason = find_stop_reason(journal)
        if stop_reason is None and is_run_lock_held(args.directory):
            echo(format_running_line(state, journal))
            for branch_line in format_running_branch_lines(journal):
                print(branch_line)
            return
        if state["node"] == END:
            echo(format_stop_line(state, "end"))
            return
        workflow = load_workflow(state["workflow"], args.directory)
        check_nodes_of_run_state(state, workflow)
        echo(format_stopped_run_line(state, journal, workflow))
        if "reason" in state:
            print(state["reason"])
        for branch_line in format_stopped_branch_lines(state, journal, workflow):
            print(branch_line)
        node_definition = workflow["nodes"][state["node"]]
        if stop_reason == "gate" and "gate" in node_definition:
            print(format_decisions_line(node_definition["outcomes"]))
        if stop_reason in ("gate", "steer"):
            print(format_review_material(state.get("handoff")))
        print(f"spent time: {state.get('spent_time', 0):.0f} s")
        for limit_kind, limit in compute_time_limits(state).items():
            print(f"{limit_kind} limit: {limit:g} s")
        cost_limit = compute_cost_limit(state)
        if cost_limit is not None:
            print(f"spent cost: {state.get('spent_cost', 0):.2f} USD")
            print(f"cost limit: {cost_limit:g} USD")
        for variable_name, value in state.get("variables", {}).items():
            print(f"variable {variable_name}: {value:g}")
        for node_name, visit_budget in state.get("visit_budgets", {}).items():
            visit_count = state.get("visits", {}).get(node_name, 0)
            print(f"visit budget {node_name}: {visit_count:g} of {visit_budget:g}")

    return _report_exit_code(command_action)


def _get_node_lines(args: argparse.Namespace) -> Iterable[Line]:
    if args.follow:
        return follow_node(args.directory, args.node_run, args.raw)
    return show_node(args.directory, args.node_run, args.raw)


def _get_journal_lines(args: argparse.Namespace) -> Iterable[Line]:
    if args.follow or args.until_end:
        return follow_journal(args.directory, args.with_nodes, args.raw, args.until_end)
    return show_journal(args.directory, args.with_nodes, args.raw)


def _show_journal_command(args: argparse.Namespace) -> int:
    if not args.graph:
        return _report_exit_code(lambda: _print_lines(_get_journal_lines(args)))
    if not (args.follow or args.until_end):
        return _report_exit_code(lambda: _print_lines(show_graph(args.directory)))
    if not sys.stdout.isatty():
        print("--graph --follow needs a terminal", file=sys.stderr)
        return 1
    return _report_exit_code(lambda: _print_frames(follow_graph(args.directory, args.until_end)))


def _print_frames(frames: Iterable[GraphFrame]) -> None:
    """Print each finished row once above a Live that redraws the other lines of each frame."""
    frame_iterator = iter(frames)
    first_frame = next(frame_iterator)
    printed_row_count = 0
    with Live(console=Console(), auto_refresh=False) as live:
        for frame in itertools.chain([first_frame], frame_iterator):
            newly_finished_rows = frame.lines[printed_row_count : frame.finished_line_count]
            if newly_finished_rows:
                live.console.print(Text("\n").join(newly_finished_rows), soft_wrap=True)
            printed_row_count = frame.finished_line_count
            live.update(Group(*frame.lines[frame.finished_line_count :]), refresh=True)


def _print_lines(lines: Iterable[Line]) -> None:
    """Print each line as it comes: a str verbatim, a StderrLine verbatim on stderr, a Text through rich."""
    console = Console()
    try:
        for line in lines:
            if isinstance(line, str):
                stream = sys.stderr if isinstance(line, StderrLine) else sys.stdout
                stream.write(line)
                stream.flush()
            else:
                console.print(line, soft_wrap=True)
    except BrokenPipeError:
        # The reader closed the pipe: exit quietly, as rich does for a Text.
        console.on_broken_pipe()


def _report_exit_code(command_action: Callable[[], bool | None]) -> int:
    """Run the command action and return its exit code; a returned False gives 1."""
    try:
        succeeded = command_action()
    except (
        WorkflowError,
        RunInProgress,
        StoppedRunExists,
        NothingToResume,
        DecisionError,
        RecordError,
        SandboxingError,
        UserConfigurationError,
        PrepareCommandError,
    ) as error:
        print(error, file=sys.stderr)
        return 1
    except NodeFailure as error:
        print(error, file=sys.stderr)
        return 2
    except Park:
        return 4
    except BudgetStop as error:
        print(error, file=sys.stderr)
        return 5
    except KeyboardInterrupt:
        # Ignore each further signal, also while Python shuts down.
        for signal_number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(signal_number, signal.SIG_IGN)
        return 130
    return 1 if succeeded is False else 0


def _print_viz(args: argparse.Namespace) -> int:
    try:
        workflow = load_workflow(args.workflow, args.directory)
    except WorkflowError as error:
        print(error, file=sys.stderr)
        return 1
    mermaid_source = render_mermaid(workflow)
    if args.style == "mermaid":
        print(mermaid_source)
        return 0
    use_ascii = args.style == "ascii"
    console = Console()
    # Widen node padding as far as the terminal width allows. Only padding_x
    # scales: gap also grows the diagram vertically, and padding_y adds blank
    # rows inside boxes, so both stay minimal to keep the graph short.
    # ponytail: linear search over a handful of re-renders; switch to layout math if graphs get big.
    diagram = render_rich(mermaid_source, use_ascii=use_ascii, theme=args.theme, padding_y=0)
    for padding_x in range(6, 17, 2):
        wider_diagram = render_rich(
            mermaid_source, use_ascii=use_ascii, theme=args.theme, padding_x=padding_x, padding_y=0
        )
        if max(cell_len(line) for line in wider_diagram.plain.splitlines()) > console.width:
            break
        diagram = wider_diagram
    console.print(diagram, soft_wrap=True)
    return 0


def _print_workflows(args: argparse.Namespace) -> int:
    lines: list[Line] = []
    for listed_workflow in list_workflows(args.directory):
        lines.append(
            Text(f"{listed_workflow.name}  ").append(
                f"{listed_workflow.label}  {listed_workflow.path}", GREY
            )
        )
        if listed_workflow.error is not None:
            body = [f"error: {listed_workflow.error}"]
        else:
            body = (listed_workflow.description or "").strip().splitlines()
        lines.extend(f"    {body_line}\n" for body_line in body)
    _print_lines(lines)
    return 0
