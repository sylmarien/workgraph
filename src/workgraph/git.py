"""Reading of the git state of a directory."""

import re
import subprocess
from pathlib import Path


def read_git_output(directory: Path, *git_arguments: str) -> str | None:
    """Return the stdout of a git command run in the directory, without its trailing newline.

    It returns None on failure or without git.
    """
    try:
        completed_process = subprocess.run(
            ["git", *git_arguments],
            check=False,
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return None
    if completed_process.returncode != 0:
        return None
    return completed_process.stdout.removesuffix("\n")


def read_run_git_directory(directory: Path) -> Path | None:
    """Return the common git directory of the directory's working tree, or None on failure."""
    git_directory_output = read_git_output(
        directory, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    return None if git_directory_output is None else Path(git_directory_output)


def read_working_tree_git_directory(directory: Path) -> Path | None:
    """Return the working tree git directory of the directory, or None on failure."""
    git_directory_output = read_git_output(directory, "rev-parse", "--absolute-git-dir")
    return None if git_directory_output is None else Path(git_directory_output)


def read_repository_name(directory: Path) -> str | None:
    """Return the last component of the directory's origin URL without its .git suffix.

    It returns None on failure, and when the name is empty, `.`, or `..`.
    """
    origin_url = read_git_output(directory, "remote", "get-url", "origin")
    if origin_url is None:
        return None
    last_component = re.split("[/:]", origin_url.rstrip("/"))[-1]
    repository_name = last_component.removesuffix(".git")
    return None if repository_name in ("", ".", "..") else repository_name


def read_head(directory: Path) -> str | None:
    """Return the SHA of HEAD in the directory's working tree, or None without a commit or git."""
    return read_git_output(directory, "rev-parse", "HEAD")
