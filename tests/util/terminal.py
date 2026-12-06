"""Helpers that render and read terminal output."""

import contextlib
import io
import os
import pty
import re
from collections.abc import Iterable

from rich.console import Console
from rich.text import Text

from workgraph.cli import main
from workgraph.view.show import StderrLine


def render_view_lines(lines: Iterable[Text | str], color: bool = False) -> tuple[str, str]:
    """Return the stdout text and the stderr text that the lines of a view function print.

    With color, the console is a terminal whose color system comes from the environment.
    """
    stdout_buffer = io.StringIO()
    stderr_text = ""
    console = Console(file=stdout_buffer, force_terminal=color)
    for line in lines:
        if isinstance(line, StderrLine):
            stderr_text += line
        elif isinstance(line, str):
            stdout_buffer.write(line)
        else:
            console.print(line, soft_wrap=True)
    return stdout_buffer.getvalue(), stderr_text


class PseudoTerminal:
    """A pseudo-terminal whose output a test can read during and after a run of main."""

    def __init__(self) -> None:
        self.parent_fd, self.child_fd = pty.openpty()
        os.set_blocking(self.parent_fd, False)
        self._received_bytes = b""

    def read_output(self) -> str:
        """Return all the output that the pseudo-terminal has received so far."""
        with contextlib.suppress(OSError):
            while chunk := os.read(self.parent_fd, 65536):
                self._received_bytes += chunk
        return self._received_bytes.decode()


def run_on_pty(argv: list[str], pseudo_terminal: PseudoTerminal | None = None) -> tuple[int, str]:
    """Run main with stdout on a pseudo-terminal; return the exit code and the terminal output."""
    pseudo_terminal = pseudo_terminal or PseudoTerminal()
    with os.fdopen(pseudo_terminal.child_fd, "w") as stdout, contextlib.redirect_stdout(stdout):
        exit_code = main(argv)
    terminal_output = pseudo_terminal.read_output()
    os.close(pseudo_terminal.parent_fd)
    return exit_code, terminal_output


# One token of terminal output: a cursor up, an erase of the line, a sequence that changes no text
# (a style, or the hiding or showing of the cursor), any other escape sequence, or one character.
_TERMINAL_TOKEN_PATTERN = re.compile(
    r"\x1b\[(?P<cursor_up_count>\d+)A"
    r"|(?P<line_erase>\x1b\[2K)"
    r"|(?P<ignored_sequence>\x1b\[[0-9;]*m|\x1b\[\?25[lh])"
    r"|(?P<other_token>\x1b\[[0-9;?]*[A-Za-z]|.)",
    re.DOTALL,
)


def replay_terminal_lines(terminal_output: str, terminal_height: int) -> list[str]:
    """Return the lines of the scrollback and the screen after the output, without trailing empty lines.

    The screen is the last `terminal_height` lines. An escape sequence that the replay neither
    applies nor ignores fails an assertion.
    """
    terminal_lines = [""]
    cursor_line = cursor_column = 0
    for token in _TERMINAL_TOKEN_PATTERN.finditer(terminal_output):
        other_token = token["other_token"]
        if token["cursor_up_count"]:
            screen_top_line = max(len(terminal_lines) - terminal_height, 0)
            cursor_line = max(cursor_line - int(token["cursor_up_count"]), screen_top_line)
        elif token["line_erase"]:
            terminal_lines[cursor_line] = ""
        elif other_token == "\r":
            cursor_column = 0
        elif other_token == "\n":
            cursor_line += 1
            if cursor_line == len(terminal_lines):
                terminal_lines.append("")
        elif other_token:
            assert other_token.isprintable(), f"unknown terminal sequence {other_token!r}"
            old_line = terminal_lines[cursor_line].ljust(cursor_column)
            new_line = old_line[:cursor_column] + other_token + old_line[cursor_column + 1 :]
            terminal_lines[cursor_line] = new_line
            cursor_column += 1
    while terminal_lines and not terminal_lines[-1]:
        terminal_lines.pop()
    return terminal_lines
