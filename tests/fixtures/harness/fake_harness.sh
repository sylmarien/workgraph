#!/bin/sh
printf '%s\0' "$@" '===' >> "$(basename "$0")-calls.txt"
# The response key is the Claude agent, the Codex thread a spawn resumes, or the first word
# of a fresh Codex spawn's developer instructions.
key=
prev=
for arg in "$@"; do
  case "$prev" in
    --agent | resume) key="$arg" ;;
    --output-schema) cp "$arg" output-schema.json ;;
  esac
  case "$arg" in
    developer_instructions=*)
      key="${arg#developer_instructions=\"}"
      key="${key%%[ \"]*}"
      ;;
  esac
  prev="$arg"
done
file="responses-$key"
[ -f "$file" ] || file="responses"
IFS= read -r response < "$file"
sed -i 1d "$file"
IFS=$(printf '\t')
for field in $response; do
  case "$field" in
    EXIT*) exit "${field#EXIT}" ;;
    SLEEP*) sleep "${field#SLEEP}" ;;
    INTERRUPT) kill -INT "$PPID"; sleep 10 ;;
    *) printf '%s\n' "$field" ;;
  esac
done
