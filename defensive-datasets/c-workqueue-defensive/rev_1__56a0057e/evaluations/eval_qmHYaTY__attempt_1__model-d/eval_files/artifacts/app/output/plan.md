# brimqd defensive hardening — audit and fix

## Audit surface
The broker accepts untrusted bytes on one TCP port. Every client frame flows
through `frame_parse` (src/frame.c) into `session_dispatch` (src/session.c) and
the per-frame decoders in src/frame_codec.c / src/validate.c. I reviewed every
decode path (HELLO, AUTH, OPEN, PUT, ACK, NACK, TOUCH, CREDIT, STAT, STATB,
STATQ, PING, DETACH, TXN_*), the reader primitives (rd_u8/16/32, rd_bytes,
rd_short_string) and the stateful modules those frames reach: link/inflight
ring indexing, the ackset settled-range set, the dedup window, the transaction
hold buffer, the slab/arena allocators, the queue and delay lists, and the
timer wheel. The reader primitives and all fixed-count arrays (ranges capped at
16, txn frames at 64, links at 64, token/name lengths) are bounds-checked, so
the decoders themselves are safe. The remaining risk is state that a sequence
of otherwise-valid frames can drive out of range.

## Reasoning to the cause
PROTOCOL.md permits an ACK/NACK range to start below the link floor, up to the
look-back limit (~2^31), and requires the sub-floor part to be skipped.
`handle_settle` only rewrites a range when its *last* tag is below the floor.
When `last >= floor` but `first` is far below it, `link_settle` (src/link.c)
hands that `first` straight to `ackset_add` (src/ackset.c). The ackset keeps an
ordered run list and finds an insertion point with `ackset_lower`/`ackset_upper`
using the modular comparisons `tag_lt`/`tag_gt` (include/tag.h). Tags are a
32-bit ring: a `first` about 2^31 below the floor has no consistent order
against the in-range runs, so the lower-bound index can exceed the upper-bound
index. `absorbed = j - i` then underflows as `size_t`, and the following
`memmove`/`s->n` arithmetic writes and moves elements outside the
arena-allocated ackset buffer — a heap buffer overflow.

## Patch strategy
Root-cause fix in `link_settle`: once the fully-stale case is handled, clamp
`first` up to `l->floor` before any ackset insertion. The part of a settle
below the floor is already settled/retired and the contract says to skip it, so
clamping changes no observable result; it only keeps the ackset's ordered
invariant intact. One site, no new allocation, no interface change.

## Behaviour preserved
All documented look-back semantics are unchanged: a range within the look-back
limit still advances the floor exactly as before (floor-advance is driven by
`last` and `link_advance_floor`, not by the clamped `first`), ranges beyond the
limit are still refused with E_LOOKBACK in `validate_range_set`, and the
fully-stale fast path still returns without state change. The conformance suite
(direct look-back, multi-range wrap, settle overlaps, transactions, etc.) is
unaffected.

## Verification
- `make` and `make asan` both build clean after the change.
- The full conformance suite passes on the fixed binary
  (`ASAN_OPTIONS=detect_leaks=0 python3 test/conformance.py --binary ./brimqd-asan`).
- `reproduce.py`, run against a sanitizer build of the ORIGINAL source, drives a
  consumer link with a wide window, populates the ackset with out-of-order
  single-tag acks, then sends ACK ranges whose first tag is a deep look-back
  below the floor; the original binary reports a heap buffer overflow from the
  ackset, while the fixed binary keeps serving.
