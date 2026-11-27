#!/usr/bin/env python3
"""Check the acceptance evidence against the specification: the entries, the head, and the hash."""

import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SHA256_LINE_PATTERN = re.compile(r"sha256 ([0-9a-f]{12})")
CRITERION_LINE_PATTERN = re.compile(r"^- \[[ x]\] (AC\d+):", re.MULTILINE)
ENTRY_LINE_PATTERN = re.compile(r"^(AC\d+): ", re.MULTILINE)
GITHUB_LINK_PATTERN = re.compile(
    r"https://github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)(?:#issuecomment-(\d+))?"
)
SPECIFICATION_HEADING = "## Specification"
EVIDENCE_FIRST_LINE_PATTERN = re.compile(
    r"base [0-9a-f]{40,64} head ([0-9a-f]{40,64}) specification ([0-9a-f]{12})"
)


def read_slot(slot_name: str) -> str:
    """Return the text of the slot in the directory WORKGRAPH_STORE names."""
    slot_file = Path(os.environ["WORKGRAPH_STORE"]) / slot_name
    if not slot_file.is_file():
        sys.exit(f"slot '{slot_name}' is missing")
    return slot_file.read_text(encoding="utf-8")


def split_design_slot(design_text: str) -> tuple[str, str]:
    """Return the design slot text before its last line, and the hash that last line holds."""
    specification_text, _, last_line = design_text.rstrip("\n").rpartition("\n")
    sha256_line = SHA256_LINE_PATTERN.fullmatch(last_line)
    if sha256_line is None:
        sys.exit("the design slot has no sha256 line")
    return specification_text, sha256_line.group(1)


def run_gh_api(*gh_api_arguments: str) -> Any:
    """Return the JSON that `gh api` prints for the arguments."""
    completed = subprocess.run(["gh", "api", *gh_api_arguments], capture_output=True, text=True)
    if completed.returncode != 0:
        sys.exit(
            f"gh api {gh_api_arguments[0]} exited {completed.returncode}: {completed.stderr.strip()}"
        )
    return json.loads(completed.stdout)


def has_heading(heading: str, text: str) -> bool:
    """Return whether a line of the text is the heading."""
    return heading in (line.rstrip("\r") for line in text.splitlines())


def fetch_linked_body(link_match: re.Match[str], heading: str) -> tuple[str, list[str]]:
    """Return the body at an issue or comment link, and a line when a later comment holds the heading."""
    link = link_match.group()
    owner, repository, issue_number, comment_id = link_match.groups()
    issue_endpoint = f"repos/{owner}/{repository}/issues/{issue_number}"
    linked_body = run_gh_api(
        f"repos/{owner}/{repository}/issues/comments/{comment_id}" if comment_id else issue_endpoint
    )
    body = str(linked_body["body"])
    comment_pages = run_gh_api(f"{issue_endpoint}/comments", "--paginate", "--slurp")
    heading_comment_links = [
        comment["html_url"]
        for comment_page in comment_pages
        for comment in comment_page
        if has_heading(heading, comment["body"])
    ]
    if heading_comment_links and heading_comment_links[-1] != link:
        return body, [
            f"{link} is not the last text under {heading}; {heading_comment_links[-1]} is"
        ]
    return body, []


def hash_text(text: str) -> str:
    """Return the first 12 hex characters of the SHA-256 of the text without trailing newlines."""
    return hashlib.sha256(text.rstrip("\n").encode()).hexdigest()[:12]


def read_criterion_ids(specification_text: str) -> list[str]:
    """Return the criterion ids of the specification, in specification order."""
    criterion_ids = CRITERION_LINE_PATTERN.findall(specification_text)
    if not criterion_ids:
        sys.exit("the specification has no AC<n> line")
    return criterion_ids


def find_entry_problems(criterion_ids: list[str], evidence_text: str) -> list[str]:
    """Return one line per criterion without exactly one entry, then one per entry of no criterion."""
    entry_counts = Counter(ENTRY_LINE_PATTERN.findall(evidence_text))
    return [
        f"{criterion_id} has {entry_counts[criterion_id]} entries"
        for criterion_id in criterion_ids
        if entry_counts[criterion_id] != 1
    ] + [
        f"{entry_id} is not a criterion of the specification"
        for entry_id in entry_counts
        if entry_id not in criterion_ids
    ]


def read_head_sha() -> str:
    """Return the SHA that `git rev-parse HEAD` prints in the working directory."""
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    )
    return completed.stdout.removesuffix("\n")


def read_acceptance_evidence() -> str:
    """Return the text of the file WORKGRAPH_HANDOFF names."""
    handoff_path = os.environ.get("WORKGRAPH_HANDOFF")
    if handoff_path is None:
        sys.exit("the acceptance evidence is missing")
    return Path(handoff_path).read_text(encoding="utf-8")


def read_evidence_first_line(evidence_text: str) -> tuple[str, str]:
    """Return the head and the specification hash that the first line of the evidence holds."""
    first_line = evidence_text.partition("\n")[0].removesuffix("\r")
    first_line_match = EVIDENCE_FIRST_LINE_PATTERN.fullmatch(first_line)
    if first_line_match is None:
        sys.exit(
            "the acceptance evidence does not open with base <sha> head <sha> specification <hex>"
        )
    head, specification_hash = first_line_match.groups()
    return head, specification_hash


def main() -> int:
    """Print one line per failed check of the acceptance evidence, and return 1 when it prints any."""
    specification_text, _ = split_design_slot(read_slot("design"))
    problem_lines: list[str] = []
    if specification_link := GITHUB_LINK_PATTERN.fullmatch(specification_text):
        specification_text, problem_lines = fetch_linked_body(
            specification_link, SPECIFICATION_HEADING
        )
    criterion_ids = read_criterion_ids(specification_text)
    evidence_text = read_acceptance_evidence()
    evidence_head, evidence_hash = read_evidence_first_line(evidence_text)
    problem_lines += find_entry_problems(criterion_ids, evidence_text)
    head_sha = read_head_sha()
    if evidence_head != head_sha:
        problem_lines.append(f"the evidence reports head {evidence_head}; HEAD is {head_sha}")
    specification_hash = hash_text(specification_text)
    if evidence_hash != specification_hash:
        problem_lines.append(
            f"the evidence reports specification {evidence_hash}; "
            f"the specification hashes to {specification_hash}"
        )
    for problem_line in problem_lines:
        print(problem_line)
    return 1 if problem_lines else 0


sys.exit(main())
