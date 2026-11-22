#!/bin/sh
# Records each call in tmux-calls.txt of $TMUX_WRAPPER_DIRECTORY, then runs the first queued line
# of tmux-answers-<subcommand> there with eval, or the real tmux when no line is queued.
answers="$TMUX_WRAPPER_DIRECTORY/tmux-answers-$1"
answer=
{
  flock 9
  printf '%s\n' "$*" >&9
  if [ -s "$answers" ]; then
    IFS= read -r answer < "$answers"
    sed -i 1d "$answers"
  fi
} 9>> "$TMUX_WRAPPER_DIRECTORY/tmux-calls.txt"
if [ -n "$answer" ]; then
  eval "$answer"
else
  exec "$REAL_TMUX" "$@"
fi
