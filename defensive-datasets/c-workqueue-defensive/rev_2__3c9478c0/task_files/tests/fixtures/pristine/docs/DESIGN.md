# Design notes

`brimqd` is deliberately small: one process, one event loop, one allocation
arena per link. The design below is the reference for the wire contract in
`PROTOCOL.md`.

## Tag model

Each consumer link owns a 32-bit tag space. Tags are assigned in order from a
random first value and wrap at `2^32`. The random first value prevents a late
frame from an earlier incarnation of a link from matching tags of the new link.

Serial comparison uses signed differences:

    tag_lt(a, b) = (int32_t)(a - b) < 0

This is an ordering only while `a` and `b` are less than `2^31` apart. At exactly
`2^31` the two directions of comparison are both false, so the ordering is not
defined there. Everywhere else the usual total order holds, including across the
`2^32` wrap.

A link's live tags always sit in a window of at most 1,024 values. The next tag
is `floor + window` at most. A settle range may start below the floor because a
client library may re-send a cumulative batch before it has observed the floor
advance.

The look-back limit is:

```text
2^31 - maximum window - 1
= 2,147,482,623
```

It is the largest distance below the floor for which the range start and every
tag the link can hold when the frame arrives stay inside the half of the tag
space where comparison is defined. The value is computed once from the maximum
window. The receipt check uses the same value for every link.

Tags above the floor that are settled out of order are stored as disjoint sorted
ranges in the settled set. The set has capacity `window / 2 + 1`: a window of
`window` live tags can contain at most `window / 2` maximal alternating runs. The
set is allocated immediately after the link structure, and the in-flight ring is
allocated immediately after the set.

## Publisher sequence window

Each producer link keeps a window that starts at the first sequence published on
it and ends at the highest sequence accepted, and never spans more than 4,096
sequences. The window has a base, a top and a bitmap of 4,096 bits indexed by
the sequence modulo 4,096.

A sequence above the top inside the current window moves the top only. A
sequence that would put the window past its span moves the base so that the span
stays 4,096, and clears the bits of the sequences that leave the window. A
sequence 4,096 or more above the top restarts the window at the new top and
clears every bit.

A published sequence inside the window is a duplicate. A sequence inside the
window that was never published is accepted. A sequence behind the base is
stale. Every comparison is unsigned, so the window crosses the wrap of the
32-bit sequence without a special case.

## Delivery model

A consumer has a visibility timeout. Receiving a message assigns the next tag,
records a visibility deadline, and sends DELIVER. TOUCH moves the deadline
forward immediately. A delivery that reaches its deadline is retired; its message
returns to the queue and receives a new tag on its next delivery.

A message may carry a TTL. If the TTL passes while the message is in flight, the
delivery is retired and the message is dropped rather than requeued. TTL is also
checked when a message is taken from a queue, so a message that expires while it
waits is dropped without a delivery. A message whose TTL passes while it is held
in a delay is held until the delay ends, then dropped and counted as a waiting
message is.

Retirement uses the same settle path as an acknowledgement. A retired tag at the
floor advances the floor. A retired tag above the floor is recorded in the
settled set like a settled tag. The floor is the lowest tag that is neither
settled nor retired. The window refills as the floor advances.

A NACK returns live messages to their queue. With a delay, the messages wait in
the queue's delayed list and are requeued at the back when the delay passes.
Without a delay they are requeued at the front.

Flow-control credit limits deliveries in flight independently of the window.
Credit 0 at OPEN means unlimited. A pause flag stops delivery without discarding
credit. A resume flag clears the pause.

The publisher sequence window suppresses duplicate PUT frames. The window is
4,096 entries per producer link. A sequence inside the window is a duplicate and
is answered with OK and flag bit 0. A sequence ahead of the window resets the
window base; a sequence behind the window is old and is treated as a duplicate.

## Transactions

A consumer link may open one transaction. ACK and NACK frames that arrive while
it is open are checked by the normal receipt check, answered at once, and held by
the transaction. TOUCH is never held. Commit walks the held frames in order and
applies each through the same settle routine the direct path uses. Abort discards
them.

The transaction timeout and the span bound end an open transaction without
applying its held frames. A graceful detach with the commit flag commits; any
other close aborts. A transaction holds at most 64 frames, and each frame holds
at most 16 ranges. A link may issue 1,073,741,824 tags in one transaction; at the
bound the transaction ends without applying. The bound keeps the end tag of every
held frame comparable with the floor and with the tags issued next.

## Bounds

| Quantity | Bound | Where enforced |
| --- | --- | --- |
| frame payload | 1,048,576 bytes | frame decoder |
| queue name | 64 bytes | OPEN |
| token | 128 bytes | AUTH |
| links per connection | 64 | OPEN |
| window | 1 to 1,024 | OPEN |
| visibility timeout | 20 to 1,073,741,824 ms | OPEN |
| transaction timeout | 20 to 1,073,741,824 ms | OPEN |
| message TTL | 20 to 1,073,741,824 ms, or 0 for none | PUT |
| NACK delay | 20 to 1,073,741,824 ms, or 0 | NACK |
| TOUCH extension | 20 to 1,073,741,824 ms | TOUCH |
| credit | 0 to 2,147,483,647 | OPEN and CREDIT |
| ranges per frame | 16 | ACK, NACK, TOUCH |
| frames per transaction | 64 | transaction |
| tags per transaction | 1,073,741,824 | transaction |
| settled ranges per link | `window / 2 + 1` | link |
| publisher sequence window | 4,096 | producer link |
| timer delay | 1,073,741,824 ms | timer wheel |

Every timed quantity is selected by the client through a frame field. The broker
does not require an operator setting to reach a documented limit.

## Timer wheel

The broker uses one 4,096-slot near wheel over 32-bit millisecond ticks. A
deadline fewer than 64 buckets of 64 ms ahead (up to 4,032 ms) waits in the
near slot of its tick. A deadline fewer than 4,096 such buckets ahead (up to
262,080 ms) waits in the second-level bucket of its deadline. Anything further
waits in one list. A deadline up to 4,032 ms ahead is always in a near slot.
One up to 262,080 ms ahead is never in the list beyond the second level.
Arming puts a timer at the head of its list. At each 64-ms boundary the
bucket whose turn has come is taken off whole, turned oldest first, and each
timer is placed again; the list beyond is treated the same way when its
nearest deadline's bucket arrives. A near slot is fired from its head. Timers
due on the same tick therefore fire most recently armed first, whatever their
delay; a re-arm counts as arming. `wheel_next_ms` is computed from the two
bitmaps and the list's nearest bucket and reads no timer. It is never later
than the earliest deadline and equal to it when every armed timer is within
4,032 ms.

The wheel has two times. The processed tick moves only in `wheel_advance`. A
clock reading is taken when the loop wakes and is given to `wheel_advance`
first of all. `timer_arm` counts a relative delay from the clock reading;
placement counts from the processed tick. The clock reading never goes back,
so a delay is counted from the loop turn in which its frame is read. The wheel
takes nothing from the heap. The same wheel carries visibility deadlines,
message TTLs, delayed NACK releases and transaction timeouts.

## Memory model

Each link owns one arena block. For a consumer, the block holds, in order:

1. the `struct link`;
2. the settled set, header and range array;
3. the in-flight ring.

The in-flight ring has the next power of two at or above `window + 1` slots. A
slot is indexed by `tag % ring_size` and stores the live tag, the message, the
visibility deadline and a timer. A slot is live only while its stored tag
matches the tag being examined, so a tag that reuses a ring position after a
full wrap is rejected until it is live again.

The normal build uses the arena bump allocator. The per-allocation build
`ARENA_PASSTHROUGH=1` gives every arena request its own heap allocation and frees
them with the arena. `HACKING.md` documents both modes.

Message records and bodies come from four pools. One holds the records, and
three hold bodies of up to 64, 128 and 256 bytes; an empty body takes a 64-byte
object and a longer body comes from the system allocator. A pool takes memory in
chunks of 16,384 bytes aligned to their size, so an object's chunk is found from
its address. Each chunk keeps its own free list and a count of live objects. An
object handed out is zeroed. A pool keeps one empty chunk as a spare and gives a
second one back to the system. The per-allocation build gives every pool object
its own allocation of exactly its size. STATB reports the bytes the four pools
hold.

Queue messages are reference counted. A message is owned by exactly one of: its
queue, a live in-flight delivery, or a delayed-NACK holder. Settling, expiring,
dropping and detaching transfer or release that ownership exactly once.

## Event loop

The broker uses one epoll thread. Each iteration:

1. waits for readiness with a timeout derived from the next timer;
2. accepts new connections;
3. reads bytes and dispatches every complete frame after each read;
4. writes buffered output;
5. advances the timer wheel;
6. pumps every queue.

The bytes held for a connection are never more than one unfinished frame; a
header that declares more than the maximum frame is refused at once. A peer that
is congested stops new deliveries when its pending output passes the soft limit
and starts again when it has fallen to half the soft limit. Every queued frame,
STAT replies included, passes the hard limit; a connection that passes it is
closed. Replies already queued when the client ends its sending side are written
for at most 1,000 ms before the socket closes, and the links are released at
once. A connection closed for a malformed frame is given 1,000 ms to take its
reply, and its links are released when the socket closes. After end of input the
loop no longer polls that connection for input, so a connection whose output
cannot be written costs no processor time while it waits out its 1,000 ms. When
`accept` fails for lack of descriptors the loop stops polling the listening
socket for at least 100 ms. A queue pump is re-entrant-safe and stops when no
consumer can take a delivery.

## Tenancy

A tenant has a connection limit and may have a link limit. The connection limit
counts connections that have passed AUTH; AUTH for a tenant at its limit is refused
with `E_LIMIT`. The link limit counts open links across all of the tenant's
connections; OPEN at the limit is refused with `E_LIMIT`, and the count falls on
DETACH and when a connection closes. A connection whose third AUTH is refused
with `E_AUTH` is closed after that reply.

A connection authenticates to one tenant. A link can address only that tenant's
queues. Queue names are local to a tenant. No frame carries a tenant name, so a
connection cannot address another tenant's queue even with a known queue name.

## Configuration

The broker reads one text file. Each line is a key followed by its fields;
blank lines and lines beginning with `#` are ignored. The first error stops the
load. It is one line on standard error, `brimqd: line N: KEY: …`, with the line,
the key and, for a number, the accepted range. `brimqd --check-config PATH` reads
the file and prints `ok` with exit status 0, or prints the error with exit status
2, and opens no socket. A broker that cannot load its file exits 2; one that
loads it and cannot listen exits 1.

The defaults are `listen` 127.0.0.1:7676, `max_connections` 128, `max_window`
1,024, `idle_timeout_ms` 0, `auth_timeout_ms` 10,000, `keepalive_ms` 30,000,
`soft_output_bytes` 4,194,304, `hard_output_bytes` 67,108,864, `max_queues` 64
and `log_level` info.

| Key | Fields | Meaning |
| --- | --- | --- |
| `listen` | host:port | address to bind |
| `max_connections` | count | accepted connections |
| `max_window` | tags | largest link window |
| `idle_timeout_ms` | ms or 0 | close a connection idle for this long; 0 disables |
| `auth_timeout_ms` | ms | close a connection that has not authenticated in this time; 100 to 600,000, default 10,000 |
| `keepalive_ms` | ms or 0 | interval at which a client should send PING; 0 disables |
| `soft_output_bytes` | bytes | output level at which delivery pauses |
| `hard_output_bytes` | bytes | output level at which the connection closes |
| `max_queues` | count | configured queues |
| `log_level` | name | `error`, `warn`, `info` or `debug` |
| `tenant` | name token [connections [links]] | one tenant; 64 connections when absent and no link limit when absent |
| `queue` | tenant name [depth [window [bytes]]] | one queue; depth 100,000 when absent, window and bytes 0 or absent meaning none |

`soft_output_bytes` must not exceed `hard_output_bytes`. A queue window of 0
means the link's request is bounded only by `max_window`. A queue depth is the
number of messages that may wait; a publish that would exceed it is refused with
`E_QUEUE_FULL` and changes nothing. PING at any time records activity on the
connection and therefore satisfies the idle timer.

The broker logs to standard error, one line for each event, with a time, the
level and the text. A line is written when its level is `log_level` or more
severe. The listening address and the summary at exit are `info` lines; a
refused frame and a closed connection are `debug` lines.
