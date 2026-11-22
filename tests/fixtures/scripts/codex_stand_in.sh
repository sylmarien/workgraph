#!/bin/sh
# Appends its arguments, CODEX_HOME, and working directory to the file STAND_IN_RECORD names.
# Exits with STAND_IN_EXIT_CODE, or 0 without it.
{
  printf '%s\n' "$@"
  printf 'CODEX_HOME=%s\n' "$CODEX_HOME"
  printf 'directory=%s\n' "$(pwd -P)"
} >> "$STAND_IN_RECORD"
echo "stand-in stdout"
echo "stand-in stderr" >&2
exit "${STAND_IN_EXIT_CODE:-0}"
