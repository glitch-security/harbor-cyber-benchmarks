# Plan and patch record

## Audit surface

The reported failure is a memory-safety fault in a consumer link's delivery
bookkeeping. The audit covered the frame validator, the shared settle routine,
the settled range set, the delivery ring, the transaction apply loop,
retirement by visibility and TTL, and redelivery.

## Reasoning

A settle range is checked against the floor when it arrives. The same range can
be applied later, when the floor has moved. The shared settle routine does not
re-anchor the start. The settled range set locates each range with two
independent binary searches and assumes both see the same serial ordering. When
the start is no longer inside the comparison range of the tags in the set, the
searches disagree: the copy length can leave the array, or the range is stored
behind an entry it should have merged with.

## Patch strategy

Add one clamp in the shared settle routine, after its stale test: if the start
is below the floor, set it to the floor. Every consumer of the routine — the
direct path and the transaction apply loop — now presents the insert with a
start that is comparable with the set. The stale test still runs first, so a
range whose last tag is below the floor keeps being skipped and the stale
counter still advances. The receipt check, the insert, the capacity rule and
the allocation order are unchanged.

## Behaviour preserved

The documented transaction contract is unchanged. Accepted frames are applied
at commit in order, wholly stale ranges are skipped, and a refused frame leaves
the link attached. The look-back limit, window, tag model, retirement rules,
credit, dedup, TOUCH, STAT and tenant binding are untouched. The public unit
and conformance suites pass on the patched tree in the default and sanitizer
builds.

## Verification

The reproducer is `reproduce.py`. Against the original sanitizer build it holds
a far start, moves the floor, retires late tags and commits into a
heap-buffer-overflow write in the range insert. Against the corrected build the
same sequence commits as a re-acknowledgement, the floor moves to the end of
the held range, the link drains and no report appears.
