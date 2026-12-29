# Hacking brimqd

## Build

```sh
make
```

The default build uses `-O2 -g` with warnings enabled. The binary is `./brimqd`.
`make clean` removes objects and binaries.

## Unit tests

```sh
make unit
```

This builds `unit_test` from `test/unit_test.c` and the modules it tests: the
settled range set, the publisher sequence window, the timer wheel, the message
pools, the byte buffer, credit, the frame parser and writer, and the
configuration parser. Several of the tests run a module beside a small model of
it on random input.

## Conformance suite

```sh
make check
```

The suite starts isolated brokers on free loopback ports with temporary
configuration, drives them through `tools/brimq_client.py`, and covers direct
look-back, ranges, transactions, expiry, TTL, TOUCH, delayed NACK, credit,
dedup, STAT, tenancy, protocol errors, output limits, timers, message pools,
configuration and the command line. Use `--only part_of_test_name` to run one
group:

```sh
python3 test/conformance.py --binary ./brimqd --only expiry
```

## Sanitizer builds

```sh
make asan
python3 test/conformance.py --binary ./brimqd-asan
```

`make asan` builds with AddressSanitizer and UndefinedBehaviorSanitizer and with
`ARENA_PASSTHROUGH=1`, so every arena allocation is its own heap allocation. The
normal build keeps the arena block; the passthrough build is the one to use for
memory-error reports.

```sh
make ubsan
```

`make ubsan` builds with UndefinedBehaviorSanitizer alone.

Leak detection needs ptrace in many containers. If AddressSanitizer reports a
`LeakSanitizer` initialization failure, run with leak detection disabled:

```sh
ASAN_OPTIONS=detect_leaks=0 python3 test/conformance.py --binary ./brimqd-asan
```

## Valgrind

The normal build can be run under Valgrind, but the per-allocation build gives
more precise reports:

```sh
make clean
make CFLAGS="-std=c11 -O1 -g -fno-omit-frame-pointer -DARENA_PASSTHROUGH=1"
valgrind --leak-check=full --error-exitcode=9 ./brimqd --config brimq.conf
```

Stop the broker with SIGTERM before reading the report.

## Client helper

`tools/brimq_client.py` is a standard-library Python client for every frame and
every attach parameter. It exposes:

- `Client.hello`, `auth`, `open`, `put`, `ack`, `nack`, `touch`, `credit`,
  `stat`, `ping`, `begin`, `commit`, `abort`, `detach`, `receive` and `close`;
- `Delivery` objects with `link`, `tag`, `redeliveries` and `body`;
- `Stat` objects with the semantic fields from `docs/PROTOCOL.md`;
- `BrokerError` with the numeric code from an ERROR frame.

A minimal session:

```python
import sys
sys.path.insert(0, "tools")
from brimq_client import Client, ROLE_CONSUMER, ROLE_PRODUCER

c = Client(port=7676)
c.hello()
c.auth("demo-token")
p = c.open("work", ROLE_PRODUCER)
l = c.open("work", ROLE_CONSUMER, window=64, visibility_ms=5000)
c.put(p, 1, b"hello")
d = c.receive_one()
c.ack(l, [(d.tag, d.tag)])
c.close()
```

## Configuration

`brimq.conf` is a whitespace-separated file. Recognised keys:

```text
listen HOST:PORT
max_connections 1..65535
max_window 1..1024
idle_timeout_ms 0 or 20..1073741824
auth_timeout_ms 100..600000
keepalive_ms 0 or 20..1073741824
soft_output_bytes 4096..67108864
hard_output_bytes 4096..268435456
max_queues 1..65535
log_level error|warn|info|debug
tenant NAME TOKEN [MAX_CONNECTIONS [MAX_LINKS]]
queue TENANT NAME [MAX_DEPTH [WINDOW [BYTES]]]
```
Numbers, the port included, are decimal digits only: no sign, `0x` or leading
zero. A single-valued key may be given once; extra fields after a value are
refused. A line is at most 510 bytes.

A tenant's connection limit is 1 to 65,535, and 64 when absent. Its link limit
is 1 to 65,535, and absent means none. A queue's depth is 1 to 4,294,967,295,
and 100,000 when absent. Its window is 1 to 1,024 and not above `max_window`,
and its byte limit is 1,024 to 1,073,741,824; for either, 0 or absent means
none.

A queue must name a configured tenant. If no tenants are configured, the broker
creates tenant `demo` with token `demo-token`, a limit of 32 connections and
queue `work`.

`./brimqd --check-config brimq.conf` checks a file without starting the broker.
The command line is `brimqd [--config PATH] [--check-config PATH]
[--debug-tag-seed N]`. Without `--config` the broker runs on its defaults.

## Debug tag seed

`--debug-tag-seed N` sets the first tag of every consumer link to `N`. It is the
only debug switch and exists so a test can place a link's window at a chosen
value, including across the 32-bit wrap. It does not enable a debug frame. `N`
is 0 to 4,294,967,295, in decimal digits as in the configuration file.

## Running as an unprivileged user

The broker needs no privileged operation. Create or use an ordinary account and
run:

```sh
./brimqd --config brimq.conf
```

The listening socket is the only resource it needs beyond its writable working
directory. The process exits cleanly on SIGINT or SIGTERM and requeues live
deliveries during shutdown.
