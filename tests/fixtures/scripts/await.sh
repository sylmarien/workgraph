#!/bin/sh
i=0
while [ $i -lt 40 ]; do
  test -f "$1" && exit 0
  sleep 0.1
  i=$((i+1))
done
exit 1
