# brimqd wire protocol, version 3

This document is the product contract. It defines every frame, every field
range, every limit and the result of every accepted operation.

## Transport and framing

The broker listens on one TCP endpoint. Frames are binary and use network byte
order.

Every frame is an 8-byte header followed by `length` payload bytes:

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 4 | payload length, 0 to 1,048,576 |
| 4 | 1 | frame type |
| 5 | 1 | flags |
| 6 | 2 | link id |
| 8 | length | payload |

A payload longer than 1,048,576 bytes is refused with `E_MALFORMED` and the
connection closes. The link id is chosen by the client for OPEN and is used by
every later frame for that link. A connection may hold at most 64 links. A PUT,
ACK, NACK, TOUCH, CREDIT, STAT, DETACH or transaction frame whose link id is not
open on the connection is refused with `E_LINK_STATE`.

## Session sequence

A connection begins in the new state. A connection that has not passed AUTH
within `auth_timeout_ms` of being accepted is closed. A connection that has
passed AUTH is never closed by this deadline, whatever state it is in. Before
AUTH, a frame whose payload is over 512 bytes is refused with `E_TOO_LARGE` and
the connection closes. Nothing that follows a refused frame is acted on.

1. The client sends HELLO. The broker replies WELCOME.
2. The client sends AUTH. The broker replies OK or ERROR.
3. The client sends OPEN for each link. The broker replies OK or ERROR.
4. The client sends PUT, ACK, NACK, TOUCH, CREDIT, STAT, PING, DETACH and
   transaction frames.
5. Either side closes the connection. Unsettled deliveries return to their
   queues.

HELLO is accepted only in the new or greeted state. AUTH is accepted only in the
greeted state. PING is answered in every state. Every other client frame is
accepted only after a successful AUTH and is refused with `E_LINK_STATE` before
it.

## Frame types

| Value | Frame | Direction |
| --- | --- | --- |
| 0x01 | HELLO | client |
| 0x02 | AUTH | client |
| 0x03 | OPEN | client |
| 0x04 | PUT | client |
| 0x05 | DELIVER | broker |
| 0x06 | ACK | client |
| 0x07 | NACK | client |
| 0x08 | TOUCH | client |
| 0x09 | CREDIT | client |
| 0x0a | STAT | client |
| 0x0b | PING | both |
| 0x0c | DETACH | client |
| 0x0d | TXN_BEGIN | client |
| 0x0e | TXN_COMMIT | client |
| 0x0f | TXN_ABORT | client |
| 0x10 | TXN_END | broker |
| 0x11 | STATB | client |
| 0x12 | STATQ | client |
| 0x40 | OK | broker |
| 0x41 | ERROR | broker |
| 0x42 | STATR | broker |
| 0x43 | PONG | broker |
| 0x44 | WELCOME | broker |
| 0x45 | STATBR | broker |
| 0x46 | STATQR | broker |

A frame type that is not in the table, or one that only the broker sends, is
refused with `E_UNSUPPORTED`.

## HELLO and WELCOME

HELLO payload:

| Field | Size | Range |
| --- | --- | --- |
| version | 2 | 3 |
| maximum frame size | 4 | 1 to 1,048,576 |
| maximum window | 4 | 1 to 1,024 |

WELCOME payload:

| Field | Size | Value |
| --- | --- | --- |
| version | 2 | 3 |
| maximum frame size | 4 | 1,048,576 |
| maximum window | 4 | 1,024 |
| maximum ranges per frame | 2 | 16 |
| look-back limit | 4 | 2,147,482,623 |
| maximum links per connection | 2 | 64 |
| keepalive interval, ms | 4 | the broker's `keepalive_ms` |
| idle timeout, ms | 4 | the broker's `idle_timeout_ms` |

A version other than 3 is refused with `E_UNSUPPORTED`. A client limit outside
the documented range is refused with `E_LIMIT`.

## AUTH

AUTH payload:

| Field | Size | Range |
| --- | --- | --- |
| token length | 2 | 1 to 128 |
| token | length | any bytes except white space in the configuration file |

The token is compared with every configured tenant token in constant time. A
matching token binds the connection to one tenant, increments that tenant's open
connection count and moves the connection to the ready state. An unknown token
is refused with `E_AUTH`. A tenant at its connection limit is refused with
`E_LIMIT`.

After `E_AUTH` the client may send AUTH again on the same connection. The third
AUTH refused with `E_AUTH` on a connection is answered and the connection is
then closed.

## OPEN

OPEN payload:

| Field | Size | Range |
| --- | --- | --- |
| queue name length | 2 | 1 to 64 |
| queue name | queue name length | letters, digits, `-`, `_`, `.` |
| role | 1 | 1 producer, 2 consumer |
| window | 4 | 1 to the configured maximum, at most 1,024 |
| visibility timeout, ms | 4 | 20 to 1,073,741,824 |
| transaction timeout, ms | 4 | 20 to 1,073,741,824 |
| initial credit | 4 | 0 to 2,147,483,647 |

The payload's own ranges are checked first, then the queue is looked up, then
the queue's window and the tenant's link limit. An OPEN over the queue's own
window, or for a tenant at its link limit, is refused with `E_LIMIT`. A refused
OPEN opens nothing and is counted against no limit. A 65th link on a connection
is refused with `E_LIMIT`. A queue is visible only to the authenticated tenant.
An unknown queue is refused with `E_NO_QUEUE`. A role other than 1 or 2 is
refused with `E_ROLE`. A window, timeout or credit outside its range is refused
with `E_LIMIT`. A second OPEN with a link id already in use, or OPEN before
AUTH, is refused with `E_LINK_STATE`.

Credit 0 means unlimited. A positive initial credit limits the number of
deliveries in flight until the client grants more.

A consumer link's first tag is chosen at random when the link opens. The choice
prevents a late frame from an earlier incarnation of a link from settling tags of
the new link.

## PUT

PUT is accepted on a producer link. Its payload:

| Field | Size | Range |
| --- | --- | --- |
| publisher sequence | 4 | any 32-bit value |
| message TTL, ms | 4 | 0, or 20 to 1,073,741,824 |
| body length | 4 | 0 to 1,048,512 |
| body | body length | opaque bytes |

TTL 0 means the message does not expire. A body beyond the limit is refused with
`E_TOO_LARGE`. A TTL outside its range is refused with `E_LIMIT`. A full queue is
refused with `E_QUEUE_FULL`. A consumer link is refused with `E_ROLE`.

The publisher sequence window of a link starts at the first sequence published
on it and ends at the highest sequence accepted. It never spans more than 4,096
sequences: when a higher sequence would make it longer, its start moves up so
that it spans exactly 4,096, and only the sequences that fall out of it are
forgotten. A sequence inside the window that was already published is a
duplicate: the broker replies OK with flag bit 0 set and does not enqueue the
message. A sequence inside the window that was never published is accepted.

A sequence below the start of the window is refused with `E_STALE_SEQ`. Behind
is decided by unsigned distance from the window start and holds across the wrap
of the 32-bit sequence.

## DELIVER

DELIVER is sent by the broker on a consumer link. Its payload:

| Field | Size |
| --- | --- |
| tag | 4 |
| redelivery count | 2 |
| body length | 4 |
| body | body length |

The redelivery count is zero on the first delivery of a message and increases
with each requeue. Tags are consecutive within a link's window and wrap at
`2^32`.

## ACK and NACK

ACK and NACK payload:

| Field | Size | Range |
| --- | --- | --- |
| number of ranges | 1 | 1 to 16 |
| first tag, last tag | 8 per range | see below |
| NACK delay, ms | 4 | 0, or 20 to 1,073,741,824 (NACK only) |

For every range:

- `first` must not be after `last` in tag order.
- `last` must be a tag that has been delivered on this link.
- `first` may be below the link's floor, by at most 2,147,482,623 tags.
- A `first` more than 2,147,482,623 below the floor is refused with
  `E_LOOKBACK`.

The limit is the same for every link.

An ACK settles every tag in its ranges. Tags that are already settled or retired
are skipped. A range that starts below the floor settles only the part at or
above the floor. A range whose last tag is below the floor is accepted and
changes no state.

A NACK settles the range in the same way and returns the live messages to their
queue. A delay of zero requeues immediately at the front. A nonzero delay holds
the messages until the delay passes and then requeues them at the back.

Both frames answer OK after validation and application. A malformed range, a
range beyond the delivered tags, a look-back beyond the limit, or a wrong role
is refused with ERROR and changes no link state. A NACK without its delay field,
or with a delay outside its range, is refused with `E_LIMIT`.

## TOUCH

TOUCH payload:

| Field | Size | Range |
| --- | --- | --- |
| number of ranges | 1 | 1 to 16 |
| first tag, last tag | 8 per range | as for ACK |
| extension, ms | 4 | 20 to 1,073,741,824 |

TOUCH uses the same receipt check as ACK, applies immediately, and is never held
by a transaction. It sets the visibility deadline of every live delivery in the
ranges to the given number of milliseconds from now. The new deadline may be
earlier than the old one. Tags that are not live are skipped. TOUCH answers OK.
A TOUCH without its extension field, or with an extension outside its range, is
refused with `E_LIMIT`.

## CREDIT

CREDIT is accepted on a consumer link. Its payload is a 4-byte grant:

| Field | Size | Range |
| --- | --- | --- |
| grant | 4 | 0 to 2,147,483,647 |

Flag bit 0 pauses delivery. Flag bit 1 resumes delivery. A nonzero grant adds to
the available credit, capped at 2,147,483,647. Credit 0 at OPEN means unlimited,
and grants do not reduce an unlimited credit. A paused link is sent no delivery,
whatever its credit, until it is resumed. A frame with both bits set leaves the
link running. CREDIT answers OK.

## STAT and STATR

STAT has an empty payload. STATR is sent on the same link:

| Field | Size | Meaning |
| --- | --- | --- |
| floor | 4 | lowest tag that is neither settled nor retired |
| next | 4 | next tag that will be assigned |
| window | 4 | link window |
| in flight | 4 | live deliveries |
| runs | 4 | maximal runs of settled or retired tags above the floor |
| transaction open | 4 | 1 while a transaction is open |
| held frames | 4 | frames held by the open transaction |
| credit | 4 | available credit, or 4,294,967,295 if unlimited |
| queue depth | 4 | messages waiting on the link's queue |
| delivered | 8 | deliveries sent |
| redelivered | 8 | deliveries sent with a nonzero redelivery count |
| accepted | 8 | settle ranges applied |
| returned | 8 | NACK ranges applied |
| retired by expiry | 8 | deliveries retired by visibility |
| retired by TTL | 8 | deliveries retired by message TTL |
| stale | 8 | settle ranges whose last tag was already below the floor |
| touched | 8 | live deliveries extended by TOUCH |
| published | 8 | PUT frames accepted |
| duplicates | 8 | duplicate publisher sequences |

The first nine fields are 4 bytes; the last ten are 8 bytes. No client
depends on the internal representation of the settled set.

## STATB and STATBR

STATB has an empty payload and reads broker-wide counters. STATBR is sent on the
same connection:

| Field | Size | Meaning |
| --- | --- | --- |
| active connections | 4 | open connections |
| queues | 4 | configured queues |
| protocol errors | 4 | refused frames |
| auth failures | 4 | failed AUTH frames |
| frames in | 8 | frames received |
| frames out | 8 | frames sent |
| messages in | 8 | messages accepted |
| messages dropped | 8 | messages expired, dead or duplicate |
| output pauses | 8 | broker-wide delivery pauses at the soft limit |
| hard-limit closes | 8 | broker-wide connections closed at the hard limit |
| connections refused | 8 | connections refused over `max_connections` |
| AUTH closes | 8 | connections closed after the third failed AUTH |
| pool bytes | 8 | bytes held by the four message pools |

STATB and STATQ are accepted after AUTH and are refused with `E_LINK_STATE`
before it.

## STATQ and STATQR

STATQ payload:

| Field | Size | Range |
| --- | --- | --- |
| queue name length | 2 | 1 to 64 |
| queue name | queue name length | the tenant's queue |

STATQR is sent on the same connection:

| Field | Size | Meaning |
| --- | --- | --- |
| queue name length | 2 | length of the name |
| queue name | name length | the queue's name |
| depth | 4 | messages waiting |
| maximum depth | 4 | configured maximum |
| high water | 4 | largest depth seen |
| consumers | 4 | attached consumer links |
| delayed | 4 | messages held by delayed NACK |
| enqueued | 8 | messages enqueued |
| delivered | 8 | deliveries made |
| requeued | 8 | messages requeued |
| expired | 8 | messages dropped by TTL while waiting |
| delay total | 8 | delayed NACK frames accepted |
| dropped | 8 | messages dropped |
| waiting bytes | 8 | body lengths of the messages waiting |
| byte limit | 8 | configured maximum waiting bytes, or 0 for none |
| head age | 4 | ms since the head waiting message was published, 0 when empty |

An unknown queue is refused with `E_NO_QUEUE`. A publish that would take the
queue past its depth limit or its byte limit is refused with `E_QUEUE_FULL` and
changes nothing. Reaching a limit exactly is allowed. A return is never refused
and can take a queue over its byte limit. The queue's `dropped` equals its
`expired`. `enqueued` counts every arrival at the back of the waiting list: an
accepted publish and a message that comes back after a delay, a visibility time
or a link's detach. `requeued` counts every message that came back from a
delivery, once each, whether at once, after a delay, at its visibility time or
at a detach.

## PING and PONG

PING has an empty payload and is answered with PONG on the same link id in every
state of the connection, before AUTH as well. A PING before AUTH does not move
the AUTH deadline.

## DETACH

DETACH payload is empty. Flag bit 0 requests commit of an open transaction.
Without the flag, an open transaction is aborted. The link is then removed and
its unsettled deliveries return to the queue. DETACH answers OK before the link
is removed.

## Transactions

A consumer link may have one transaction open at a time.

| Frame | Payload | Result |
| --- | --- | --- |
| TXN_BEGIN | empty | opens a transaction; refused with `E_TXN_STATE` if one is open |
| TXN_COMMIT | empty | applies held frames in order and closes the transaction |
| TXN_ABORT | empty | discards held frames and closes the transaction |
| TXN_END | 1 byte reason | sent by the broker when a transaction ends without the client asking |

TXN_END reasons are 1 for the transaction timeout and 2 for the span bound.

While a transaction is open, every ACK and NACK on that link is validated when
it arrives, answered at once, and held. The same receipt check applies inside a
transaction as outside it. A frame that fails validation is refused and is not
held. A transaction holds at most 64 frames; a 65th is refused with
`E_TXN_FULL` and is not held.

At commit, held frames are applied in order. Tags settled or retired since a
held frame was accepted are skipped. A held frame whose last tag is below the
floor is skipped. The part of a held frame below the floor is skipped.

A transaction ends without applying any held frame when:

- the client sends TXN_ABORT;
- the transaction timeout passes;
- the connection closes abruptly;
- the client sends DETACH without the commit flag;
- the link has issued 1,073,741,824 tags since TXN_BEGIN.

TXN_COMMIT, TXN_ABORT and DETACH answer OK or ERROR. TXN_ABORT with no
transaction open answers OK and changes nothing.

## Atomicity

A frame is either refused with no state change or applied in full. A refused
frame is answered with ERROR and leaves the link attached. TXN_COMMIT is refused
only when the link has no open transaction, with `E_TXN_STATE`. Otherwise a
commit, by TXN_COMMIT or by DETACH with the commit flag, applies every held
frame in order.

## Errors

An ERROR payload is a 2-byte code:

| Code | Name | Meaning |
| --- | --- | --- |
| 1 | E_MALFORMED | payload does not match the frame |
| 2 | E_UNSUPPORTED | unknown version or frame type |
| 3 | E_AUTH | token did not match a tenant |
| 4 | E_NO_QUEUE | queue is unknown to the tenant |
| 5 | E_LINK_STATE | frame is not allowed in the link or session state |
| 6 | E_ROLE | frame is not allowed on this link's role |
| 7 | E_RANGE_ORDER | first tag is after last tag |
| 8 | E_UNDELIVERED | last tag has not been delivered |
| 9 | E_LOOKBACK | range start is beyond the look-back limit |
| 10 | E_TXN_STATE | frame is not allowed in the transaction state |
| 11 | E_TXN_FULL | transaction already holds 64 frames |
| 12 | E_TOO_LARGE | body is beyond the maximum, or a pre-AUTH frame is over 512 bytes |
| 13 | E_LIMIT | a field is outside its documented range, or a configured limit is reached |
| 14 | E_STALE_SEQ | publisher sequence is behind the window |
| 15 | E_NOT_IN_FLIGHT | reserved; not sent by this version |
| 16 | E_QUEUE_FULL | queue is at its maximum depth or byte limit |
| 17 | E_INTERNAL | internal resource failure |

`E_MALFORMED` covers a payload shorter or longer than its fields, a length or
count outside its range (a token length, a queue name length, a number of ranges)
and a queue name with a character outside its set. `E_LIMIT` covers a number
outside its range: a client limit, a window, a timer, a credit or a grant. STAT,
STATB, PING and DETACH ignore a payload. A refused frame leaves the link attached
and unchanged.

## Delivery model

- Tags are 32-bit serial numbers with one tag space per link.
- `floor` is the lowest tag that is neither settled nor retired.
- `next` is the next tag to assign. The difference `next - floor` never exceeds
  the link's window.
- A delivery that reaches its visibility deadline is retired and its message is
  requeued.
- A message whose TTL passes while it is in flight is retired and dropped.
- A retired tag at the floor advances the floor. A retired tag above the floor
  is recorded in the settled set like a settled tag.
- The window refills as the floor advances. Delivery continues while credit and
  window allow.

The broker stops delivery when the link's window is full, credit is exhausted,
the peer's output is congested, or the client has paused delivery.

## Tenancy

Every queue belongs to exactly one tenant. A connection may open links only on
queues of its authenticated tenant. Queue names are unique within a tenant.
One tenant cannot observe or address another tenant's queues through any frame.
