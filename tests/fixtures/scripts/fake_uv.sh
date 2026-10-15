#!/bin/sh
# Exits with the first line of uv-exits, which it pops, or 0 when no line is queued.
[ -s uv-exits ] || exit 0
IFS= read -r exit_code < uv-exits
sed -i 1d uv-exits
exit "$exit_code"
