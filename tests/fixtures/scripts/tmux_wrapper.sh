#!/bin/sh
# Records the call in tmux-calls.txt. Runs the first line of tmux-answers-<subcommand>, which it
# pops, with eval, or runs the real tmux when the answers file holds no line. Both live in TMUX_WRAPPER_DIRECTORY.
{ flock 9; printf '%s\n' "$*" >&9; } 9>> "$TMUX_WRAPPER_DIRECTORY/tmux-calls.txt"
answers="$TMUX_WRAPPER_DIRECTORY/tmux-answers-$1"
if [ -s "$answers" ]; then
  IFS= read -r answer < "$answers"
  sed -i 1d "$answers"
  eval "$answer"
else
  exec "$REAL_TMUX" "$@"
fi
