#!/bin/sh
# Append the call record, the argv then the stdin, to the log while holding a lock on the log.
{ flock 9; printf '%s\0' "$@" '===stdin' >&9; cat >&9; printf '\0===\0' >&9; } 9>> "$(basename "$0")-calls.txt"
# The response key is the Claude agent, the Codex thread a spawn resumes, the first word of a
# fresh Codex spawn's developer instructions, the Pi session a spawn resumes, or the first word
# of a fresh Pi spawn's system prompt. A Pi session wins over a system prompt.
key=
session=
prev=
for arg in "$@"; do
  case "$prev" in
    --agent | resume) key="$arg" ;;
    --system-prompt) key="${arg%%[[:space:]]*}" ;;
    --session) session="$arg" ;;
  esac
  case "$arg" in
    developer_instructions=*)
      key="${arg#developer_instructions=\"}"
      key="${key%%[ \"]*}"
      ;;
  esac
  prev="$arg"
done
[ -n "$session" ] && key="$session"
file="responses-$key"
[ -f "$file" ] || file="responses"
IFS= read -r response < "$file"
sed -i 1d "$file"
IFS=$(printf '\t')
for field in $response; do
  case "$field" in
    EXIT*) exit "${field#EXIT}" ;;
    SLEEP*) sleep "${field#SLEEP}" ;;
    DELETE*) rm "${field#DELETE}" ;;
    AWAIT*) while [ ! -e "${field#AWAIT}" ]; do sleep 0.01; done ;;
    STDERR*) printf '%s\n' "${field#STDERR}" >&2 ;;
    INTERRUPT) kill -INT "$PPID"; sleep 10 ;;
    SIGKILL) kill -KILL "$$" ;;
    IGNORESIGNALS) trap '' HUP TERM ;;
    ENVIRONMENT) env > "$(basename "$0")-environment.txt" ;;
    PID) echo "$$" > "$(basename "$0")-pid.txt" ;;
    *) printf '%s\n' "$field" ;;
  esac
done
