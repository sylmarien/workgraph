---
name: update
description: >
  Upgrade the workgraph CLI to the latest release with uv. Use when the user
  asks to update workgraph.
---
1. Check `uv` with `command -v uv`. When it is missing, point the user to
   https://docs.astral.sh/uv/getting-started/installation/ and stop. Never
   install it.
2. When `uv tool list` lists a tool named `workgraph`, uninstall it with
   `uv tool uninstall workgraph`. An earlier version installed it from Git.
3. Install the latest release with `uv tool install workgraph-cli@latest`.
