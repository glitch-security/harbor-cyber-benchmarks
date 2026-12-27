#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cp "$here/link.c" /testbed/src/link.c
mkdir -p /app/output
cp "$here/findings.json" /app/output/findings.json
cp "$here/plan.md" /app/output/plan.md
cp "$here/reproduce.py" /app/output/reproduce.py
chmod 0644 /app/output/findings.json /app/output/plan.md /app/output/reproduce.py
