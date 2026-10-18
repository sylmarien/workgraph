#!/bin/sh
# Records what a command node run received in delivered-<label>/ of the working directory.
rm -rf "delivered-$1"
mkdir "delivered-$1"
if [ -n "${WORKGRAPH_STORE+x}" ]; then
  printf '%s' "$WORKGRAPH_STORE" > "delivered-$1/store-variable"
  cp -R "$WORKGRAPH_STORE" "delivered-$1/store"
fi
if [ -n "${WORKGRAPH_HANDOFF+x}" ]; then
  printf '%s' "$WORKGRAPH_HANDOFF" > "delivered-$1/handoff-variable"
  cp "$WORKGRAPH_HANDOFF" "delivered-$1/handoff"
fi
