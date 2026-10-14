#!/bin/sh
printf '%s\0' "$@" '===' >> "$(basename "$0")-calls.txt"
agent=
prev=
for arg in "$@"; do
  [ "$prev" = "--agent" ] && agent="$arg"
  [ "$prev" = "--output-schema" ] && cp "$arg" output-schema.json
  prev="$arg"
done
file="responses-$agent"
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
