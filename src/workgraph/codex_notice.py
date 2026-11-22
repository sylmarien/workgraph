"""The notice that `run` and `resume` queue to the Codex thread that launched them."""

import os
import subprocess
import sys
from pathlib import Path

from workgraph.user_configuration import UserConfigurationError, load_user_configuration

CODEX_NOTICE_TIMEOUT_SECONDS = 30


def send_codex_notice(
    command_name: str, exit_code: int, directory: Path, stop_line: str | None
) -> None:
    """Queue the notice to the Codex thread of `CODEX_THREAD_ID`."""
    thread_id = os.environ.get("CODEX_THREAD_ID")
    if not thread_id:
        return
    notice = (
        f"workgraph notice: {command_name} exited with code {exit_code}"
        f" in {os.path.abspath(directory)}"
    )
    if stop_line is not None:
        notice += f"; stop line: {stop_line}"
    try:
        harness_command = load_user_configuration().harness_commands["codex"]
    except UserConfigurationError:
        harness_command = ["codex"]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        subprocess.run(
            [*harness_command, "queue", "--thread", thread_id, "--message", notice],
            cwd=directory,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=CODEX_NOTICE_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        failure = f"codex queue exited with code {error.returncode}"
    except subprocess.TimeoutExpired:
        failure = f"codex queue ran longer than {CODEX_NOTICE_TIMEOUT_SECONDS} s"
    except OSError as error:
        failure = str(error)
    else:
        return
    print(f"warning: the Codex notice failed: {failure}", file=sys.stderr)
