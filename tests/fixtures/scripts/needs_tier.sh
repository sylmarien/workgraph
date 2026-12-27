#!/bin/sh
# Exit 0 when the Risk tier that the handoff names is at least the tier of the argument,
# 10 when it is lower, and 1 when the handoff names no valid tier.
rank_tier() {
  case "$1" in
    low) echo 1 ;;
    standard) echo 2 ;;
    high) echo 3 ;;
    *) return 1 ;;
  esac
}
run_tier=$(sed -n 's/^Risk tier of the run: //p' "$WORKGRAPH_HANDOFF")
run_rank=$(rank_tier "$run_tier") || exit 1
needed_rank=$(rank_tier "$1") || exit 1
[ "$run_rank" -ge "$needed_rank" ] && exit 0
exit 10
