"""Helpers that build the git repositories of the tests."""

import subprocess
from pathlib import Path

# Git ignores the paths of the fake executables and their records.
GIT_PROJECT_GITIGNORE = "/bin/\n/responses*\n/*-calls.txt\n"


def init_repository(directory: Path) -> None:
    """Make the directory a git repository with no commit."""
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True, cwd=directory)


def add_origin(directory: Path, url: str) -> None:
    """Add the remote origin with the URL to the directory's repository."""
    subprocess.run(["git", "remote", "add", "origin", url], check=True, cwd=directory)


def add_linked_worktree(repository: Path, linked_worktree: Path) -> None:
    """Add a linked worktree of the repository at the path."""
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked_worktree)], check=True, cwd=repository
    )


def stage_paths(directory: Path, *paths: str) -> None:
    """Stage the paths in the directory's repository."""
    subprocess.run(["git", "add", "--", *paths], check=True, cwd=directory)


def commit_index(directory: Path, message: str) -> None:
    """Commit the index of the directory's repository, which may be empty."""
    # The fake home has no git config, so the commit names its author.
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=workgraph",
            "-c",
            "user.email=workgraph@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            message,
        ],
        check=True,
        cwd=directory,
    )


def read_repository_head(directory: Path) -> str:
    """Return the SHA of HEAD in the directory's repository."""
    completed_process = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, cwd=directory, capture_output=True, text=True
    )
    return completed_process.stdout.strip()
