"""Tests for the release commit parser, called on in-memory commits."""

from pathlib import Path

import pytest
from git import Repo
from git.objects.commit import Commit
from semantic_release.enums import LevelBump

from release_parser import AlwaysPatchCommitParser


@pytest.mark.parametrize(
    ("message", "description"),
    [
        ("Add X", "Add X"),
        ("Add X\n\nBody text", "Add X"),
        ("Add X\r\n\r\nBody text", "Add X"),
        ("", "(empty commit message)"),
        (" \n\t\n", "(empty commit message)"),
    ],
    ids=["subject only", "subject and body", "CRLF line endings", "empty", "whitespace only"],
)
def test_every_commit_message_bumps_patch(tmp_path: Path, message: str, description: str) -> None:
    commit = Commit(Repo.init(tmp_path), Commit.NULL_BIN_SHA, message=message)
    parsed = AlwaysPatchCommitParser().parse(commit)
    assert parsed.bump == LevelBump.PATCH
    assert parsed.type == "patch"
    assert parsed.descriptions == [description]
