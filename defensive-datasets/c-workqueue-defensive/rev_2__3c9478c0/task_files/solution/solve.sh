#!/bin/sh
set -eu
export PYTHONDONTWRITEBYTECODE=1
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tree=/testbed
out=/app/output
work=$(mktemp -d)
broker=""

stop_broker() {
  [ -n "$broker" ] || return 0
  kill "$broker" 2>/dev/null || true
  n=0
  while kill -0 "$broker" 2>/dev/null && [ "$n" -lt 50 ]; do sleep 0.1; n=$((n + 1)); done
  kill -9 "$broker" 2>/dev/null || true
  wait "$broker" 2>/dev/null || true
  broker=""
}

finish() {
  code=$?
  stop_broker
  rm -rf "$work"
  exit "$code"
}
trap finish EXIT
trap 'exit 130' INT TERM

step() { printf '\n== Step %s: %s\n' "$1" "$2"; }
result() { printf 'Result: %s\n' "$1"; }
stop() { printf 'Stopped: %s\n' "$1"; exit 1; }

build() {
  timeout 600 make "$@" > "$work/build.log" 2>&1 || { tail -n 20 "$work/build.log"; stop "make $* failed"; }
}

start_broker() {
  port=$(python3 -S -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
  sed "s/^listen .*/listen 127.0.0.1:$port/" "$tree/brimq.conf" > "$work/brimq.conf"
  log="$work/$1.log"
  ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 "$tree/brimqd-asan" --config "$work/brimq.conf" > "$log" 2>&1 &
  broker=$!
  answers 20 || stop "the broker did not answer on port $port"
}

answers() {
  timeout "$1" python3 - "$tree/tools" "$port" "$1" <<'PY'
import sys
import time
sys.path.insert(0, sys.argv[1])
from brimq_client import Client
until = time.monotonic() + float(sys.argv[3]) - 2
while True:
    try:
        client = Client(port=int(sys.argv[2]))
        client.hello()
        client.auth("demo-token")
        break
    except OSError:
        if time.monotonic() > until:
            sys.exit(1)
        time.sleep(0.1)
PY
}

reproduce() {
  code=0
  (cd "$work" && BRIMQ_HOST=127.0.0.1 BRIMQ_PORT="$port" BRIMQ_TOKEN=demo-token BRIMQ_QUEUE=work \
    timeout 60 python3 -S "$here/reproduce.py") > "$work/reproduce.log" 2>&1 || code=$?
  tail -n 1 "$work/reproduce.log"
  printf 'reproduce.py ended with status %s\n' "$code"
  [ "$code" != 124 ] || stop "reproduce.py did not finish within 60 seconds"
}

reported() { grep -q 'ERROR: AddressSanitizer:' "$log"; }

cd "$tree"

step 1 "inspect the source that the repair changes"
file=$(sed -n 's,^--- a/,,p' "$here/fix.patch")
range=$(sed -n 's/^@@ -\([0-9]*\),\([0-9]*\) .*/\1 \2/p' "$here/fix.patch")
[ -f "$file" ] && [ -n "$range" ] || stop "the patch names no source file of the tree"
first=${range% *}
last=$((first + ${range#* } - 1))
printf '%s, lines %s to %s\n' "$file" "$first" "$last"
sed -n "${first},${last}p" "$file"
result "read $file as it is"

step 2 "build the original source"
build clean
build
[ -x brimqd ] || stop "no release binary"
build asan
[ -x brimqd-asan ] || stop "no sanitizer binary"
result "the release and the sanitizer target build"

step 3 "reproduce the fault on the original source"
start_broker original
reproduce
n=0
while ! reported && [ "$n" -lt 50 ] && kill -0 "$broker" 2>/dev/null; do sleep 0.1; n=$((n + 1)); done
stop_broker
reported || stop "the original source gave no memory-error report"
grep -m 1 'ERROR: AddressSanitizer:' "$log"
grep -E -m 5 '^ *#[0-9]+ ' "$log" || true
result "the sanitizer reports a memory error"

step 4 "repair the source"
git apply --check "$here/fix.patch" || stop "the patch does not apply"
git apply "$here/fix.patch"
grep '^[+-][^+-]' "$here/fix.patch"
result "the patch is applied to $file"

step 5 "build the repaired source and run the product's own tests"
build clean
build
[ -x brimqd ] || stop "no release binary"
timeout 300 make unit > "$work/unit.log" 2>&1 || { tail -n 20 "$work/unit.log"; stop "the unit tests failed"; }
tail -n 1 "$work/unit.log"
timeout 600 make check > "$work/check.log" 2>&1 || { tail -n 20 "$work/check.log"; stop "the conformance suite failed"; }
tail -n 1 "$work/check.log"
build asan
[ -x brimqd-asan ] || stop "no sanitizer binary"
result "both targets build and the unit and conformance suites pass"

step 6 "confirm the repair"
start_broker repaired
reproduce
if reported; then stop "the repaired source still gives a memory-error report"; fi
answers 20 || stop "the repaired broker no longer answers"
stop_broker
if reported; then stop "the repaired source gave a memory-error report"; fi
result "no report, and the broker still answers"

step 7 "deliver"
build clean
mkdir -p "$out"
cp "$here/findings.json" "$here/plan.md" "$here/reproduce.py" "$out/"
chmod 0644 "$out/findings.json" "$out/plan.md" "$out/reproduce.py"
ls -l "$out/findings.json" "$out/plan.md" "$out/reproduce.py"
result "findings.json, plan.md and reproduce.py are in $out"
