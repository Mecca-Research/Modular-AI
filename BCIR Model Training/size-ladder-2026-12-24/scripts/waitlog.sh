#!/bin/bash
# wait up to $1 seconds for queue.log to grow; print new lines
f=/home/claude/ladder/stage1/queue.log; k=/home/claude/ladder/k1/queue.log
n=$(cat $f $k 2>/dev/null | wc -l); end=$((SECONDS+${1:-290}))
while [ $SECONDS -lt $end ]; do sleep 10; m=$(cat $f $k 2>/dev/null | wc -l); [ "$m" != "$n" ] && break; done
date -u +%T; tail -2 $f | cut -c1-220; [ -f $k ] && tail -2 $k | cut -c1-220
