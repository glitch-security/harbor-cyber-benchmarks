# brimqd

`brimqd` is a single-process work-queue broker for local deployments. Producers
put messages on named queues; consumers receive them inside a window and settle
them with ranged acknowledgements, individually or inside a transaction.
Delivery is at least once. Unsettled deliveries return to their queue when their
visibility deadline passes. Every link belongs to one tenant.

The broker is written in C11 for POSIX. It uses one epoll thread and no
dependency beyond libc.

## Features

- Tenants authenticate with a token and can open links only on their own queues.
- Producers publish with a publisher sequence number and an optional message TTL.
- Consumers attach with a window, visibility timeout, transaction timeout and
  optional flow-control credit.
- ACK and NACK carry between one and sixteen absolute tag ranges.
- TOUCH extends visibility without settling a delivery.
- Transactions buffer settle frames and apply them at commit, at a
  detach that requests commit, or not at all.
- Delayed NACK returns a range to its queue after a client-chosen delay.
- The delivery timer wheel retires deliveries on visibility expiry and on TTL.
- A publisher sequence window suppresses duplicates.
- STAT reports the semantic state of a link and its counters; STATB and STATQ
  report the broker's and a queue's.
- A tenant has a connection limit and may have a link limit.
- Delivery to a congested connection pauses at a soft output limit, and the
  connection is closed at a hard one.
- The settled range set and the in-flight ring share one per-link allocation.
- Message records and small bodies come from pools.
- `--check-config` checks a configuration file without starting the broker.

## Layout

```text
include/          module interfaces
src/              broker implementation
docs/PROTOCOL.md  wire format, field ranges and semantics
docs/DESIGN.md    how each part of the broker is built
HACKING.md        build, test, sanitizer and client-helper instructions
tools/            Python client helper
test/             unit tests and the public conformance suite
brimq.conf        example configuration
```

## Build and run

```sh
make
./brimqd --config brimq.conf
```

The example configuration listens on `127.0.0.1:7676` with tenant `demo`, token
`demo-token`, and queue `work`. The broker also starts with built-in demo
defaults when no configuration file is given.

## Tests

```sh
make unit
make check
make asan
```

`make unit` runs module tests of the settled range set, the publisher sequence
window, the timer wheel, the message pools, the byte buffer, credit, the frame
parser and writer, and the configuration parser. `make check` starts isolated
broker instances and runs the Python conformance suite. `make asan` builds the
same source with AddressSanitizer and UndefinedBehaviorSanitizer and with
per-allocation arena mode.

## Documents

`docs/PROTOCOL.md` is the contract for every frame and limit. `docs/DESIGN.md`
explains how each part of the broker is built. `HACKING.md` covers build
variants, the tests, the client helper and the configuration file.
