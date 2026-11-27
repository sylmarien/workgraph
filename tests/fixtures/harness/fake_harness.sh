#!/bin/sh
# A usage query of an Amp thread logs its argv to its own file and reads its answer from usage-responses, or $0 when the queue is empty.
if [ "$1" = threads ] && [ "$2" = usage ]; then
  { flock 9; printf '%s\n' "$*" >&9; } 9>> usage-calls.txt
  usage='Cost: $0.00'
  if [ -s usage-responses ]; then
    IFS= read -r usage < usage-responses
    sed -i 1d usage-responses
  fi
  printf '%b\n' "$usage"
  exit 0
fi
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
    --resume=*) session="${arg#--resume=}" ;;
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
# TRAPINT<line> sets a SIGINT trap that prints the line on stdout and exits 0.
for field in $response; do
  case "$field" in
    TRAPINT*)
      sigint_line="${field#TRAPINT}"
      trap 'printf "%s\n" "$sigint_line"; exit 0' INT
      ;;
    EXIT*) exit "${field#EXIT}" ;;
    STDERR*) printf '%s\n' "${field#STDERR}" >&2 ;;
    SLEEP*) sleep "${field#SLEEP}" ;;
    DELETE*) rm "${field#DELETE}" ;;
    INTERRUPT) kill -INT "$PPID"; sleep 10 ;;
    *) printf '%s\n' "$field" ;;
  esac
done
