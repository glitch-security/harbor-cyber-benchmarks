# Audit Plan and Fix Strategy for brimqd Memory Safety Bug

## Audit Surface

The audit covered all source files under `/testbed/src/` and `/testbed/include/`,
focusing on memory safety around link lifecycle, tag arithmetic, and arena-based
data structures. The reported symptom was SIGSEGV with part of a link's memory
block overwritten, indicating a buffer overflow within the arena block shared by
struct link, struct ack_set, and struct inflight[].

## Reasoning

1. **Arena layout**: Each consumer link allocates an arena containing: link struct,
   ack_set variable-length array, and ring of inflight structures. A buffer overflow
   in any of these corrupts adjacent structures.

2. **Tag arithmetic**: Tags are 32-bit unsigned compared via `(int32_t)(a - b) < 0`.
   This correctly supports wrap-around for tag ordering but creates a signed
   interpretation where values with the high bit set are negative.

3. **Ack_set binary search**: The functions `ack_set_lower`, `ack_set_upper`, and
   `ack_set_contains` assume ranges are sorted by their signed lo/hi values with
   lo <= hi (signed). However, protocol validation allows ranges that cross the
   signed midpoint (0x7FFFFFFF to 0x80000000) because `tag_gt(first, last)` uses
   subtraction that wraps. Such ranges have (int32_t)lo > (int32_t)hi, breaking
   the binary search invariant.

4. **Trigger**: When the ack_set contains a crossing range and a subsequent operation
   searches for a range whose position is ambiguous under signed ordering, the
   binary search returns i > j, causing `absorbed = j - i` to underflow (size_t),
   corrupting `s->n` and causing out-of-bounds memmove that overwrites adjacent
   arena memory.

5. **Consequence**: The overwritten memory corrupts either the link struct (causing
   invalid pointers/state) or the ring buffer (causing use-after-free or double-free
   of messages). The broker crashes with SIGSEGV shortly after a successful reply,
   consistent with a timer callback accessing corrupted state.

## Patch Strategy

1. Add a bounds check in `ack_set_add` (src/ackset.c): after computing i and j,
   if j < i, return -1 to prevent the underflow.

2. Fix range validation in `validate_range_set` (src/validate.c): replace
   `if (tag_gt(first[i], last[i])) return E_RANGE_ORDER;` with
   `if ((int32_t)first[i] > (int32_t)last[i]) return E_RANGE_ORDER;`
   to reject ranges that cross the signed 32-bit midpoint boundary.

3. (Optional) In the protocol handling, split crossing ranges into
   [first, 0xFFFFFFFF] and [0x00000000, last] for correct ack_set storage.

## Behaviour Preserved

- All documented frame types and parameters remain accepted.
- Tags continue to support 32-bit wrap-around for normal (non-crossing) ranges.
- A crossing range (where unsigned first > last? No, where signed first > signed last)
  is now rejected with E_RANGE_ORDER instead of being accepted and causing corruption.
- All existing conformance tests pass with the fix.

## Verification

1. Reviewed all 21 source files and 24 header files in the project.
2. Built default target (`make`) and sanitizer target (`make asan`) successfully.
3. Ran unit tests (`make unit`) - passed.
4. Ran full conformance suite against ASAN build - all 48 tests passed.
5. Wrote `reproduce.py` that starts the broker with `--debug-tag-seed 0x7ffffff0`
   to place initial tags near the signed midpoint, creates a crossing range via
   ACK, and triggers the binary search inconsistency, causing AddressSanitizer
   to report a heap-buffer-overflow.
