#!/bin/sh
# Reassemble libsingbox-linux-amd64.so from its parts (GitHub API blob limit).
# Run from the dist/ directory:  sh assemble.sh
set -e
cat libsingbox-linux-amd64.so.part1 libsingbox-linux-amd64.so.part2 > libsingbox-linux-amd64.so
chmod +x libsingbox-linux-amd64.so
echo "assembled libsingbox-linux-amd64.so ($(stat -c%s libsingbox-linux-amd64.so 2>/dev/null || stat -f%z libsingbox-linux-amd64.so) bytes)"
