---
name: update
description: >
  Upgrade the workgraph CLI to the latest release with uv. Use when the user
  asks to update workgraph.
---
1. Check `uv` with `command -v uv`. When it is missing, point the user to
   https://docs.astral.sh/uv/getting-started/installation/ and stop. Never
   install it.
2. Read the latest release tag with
   `git ls-remote --refs --tags --sort=-v:refname ssh://git@github.com/sylmarien/workgraph.git 'v*'`.
   The tag follows `refs/tags/` on the first line of the output.
3. Install the CLI with
   `uv tool install git+ssh://git@github.com/sylmarien/workgraph.git@<tag>`,
   where `<tag>` is that tag.
