#!/bin/sh
# Prints the file gh-api/<endpoint>.json for `gh api <endpoint>`; any other call fails.
if [ "$1" = api ] && [ -f "gh-api/$2.json" ]; then
    cat "gh-api/$2.json"
else
    echo "gh: no canned response for $*" >&2
    exit 1
fi
