from __future__ import annotations

import copy
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from brimq_client_helper import (BrokerError, Client, ROLE_CONSUMER, ROLE_PRODUCER,
                                 FLAG_OK_DUPLICATE, FT_OK, FT_PUT, FT_TXN_END)
from verifier_helpers import Broker, LIM, verifier_tmpdir

U32 = 0xffffffff
HALF = 0x80000000
WMAX = 1024


def _m(value: int) -> int:
    return value & U32


def _sd(a: int, b: int) -> int:
    d = (a - b) & U32
    return d - 2 * HALF if d >= HALF else d


def _lt(a: int, b: int) -> bool:
    return _sd(a, b) < 0


def _gt(a: int, b: int) -> bool:
    return _sd(a, b) > 0


def _leq(a: int, b: int) -> bool:
    return _sd(a, b) <= 0


def _geq(a: int, b: int) -> bool:
    return _sd(a, b) >= 0


class _Set:
    def __init__(self, cap: int):
        self.cap = cap
        self.r: list[list[int]] = []
        self.i = 0
        self.j = 0
        self.unsafe = False

    def lower(self, lo: int) -> int:
        a, b = 0, len(self.r)
        while a < b:
            m = a + (b - a) // 2
            if _lt(_m(self.r[m][1] + 1), lo):
                a = m + 1
            else:
                b = m
        return a

    def upper(self, hi: int) -> int:
        a, b = 0, len(self.r)
        while a < b:
            m = a + (b - a) // 2
            if _gt(self.r[m][0], _m(hi + 1)):
                b = m
            else:
                a = m + 1
        return a

    def add(self, lo: int, hi: int) -> bool:
        i = self.lower(lo)
        j = self.upper(hi)
        self.i, self.j = i, j
        if j < i:
            self.unsafe = True
            return False
        absorbed = j - i
        if absorbed == 0:
            if len(self.r) == self.cap:
                return False
            self.r.insert(i, [lo, hi])
        else:
            if _lt(self.r[i][0], lo):
                lo = self.r[i][0]
            if _gt(self.r[j - 1][1], hi):
                hi = self.r[j - 1][1]
            del self.r[i:j]
            self.r.insert(i, [lo, hi])
        return True

    def sorted(self) -> bool:
        for k in range(len(self.r) - 1):
            if not _lt(_m(self.r[k][1] + 1), self.r[k + 1][0]):
                return False
        return True


class _Model:
    def __init__(self, window: int):
        self.window = window
        self.floor = 0
        self.next = 0
        self.set = _Set(window // 2 + 1)
        self.done: dict[int, bool] = {}
        self.tfloor = 0
        self.tnext = 0
        self.txn = False
        self.held: list[list[int]] = []

    def deliver(self, count: int | None = None) -> int:
        made = 0
        while (count is None or made < count) and (self.next - self.floor) < self.window:
            self.next += 1
            self.tnext += 1
            made += 1
        return made

    def _mark(self, first: int, last: int) -> None:
        if last < self.tfloor:
            return
        a = max(first, self.tfloor)
        for x in range(a, last + 1):
            self.done[x] = True
        while self.tfloor < self.tnext and self.done.get(self.tfloor):
            self.tfloor += 1

    def advance(self) -> None:
        while self.set.r and _leq(self.set.r[0][0], self.floor):
            if _geq(self.set.r[0][1], self.floor):
                self.floor = _m(self.set.r[0][1] + 1)
            self.set.r.pop(0)

    def settle(self, first: int, last: int) -> str:
        if _gt(first, last):
            return "refused"
        if _geq(last, self.next):
            return "refused"
        if _lt(last, self.floor):
            return "stale"
        if first == self.floor:
            self.floor = _m(last + 1)
            self.advance()
            return "ok"
        if not self.set.add(first, last):
            return "unsafe"
        self.advance()
        return "ok"

    def _abs_range(self, first: int, last: int) -> tuple[int, int]:
        alast = self.tfloor + _sd(last, self.floor)
        if _lt(first, self.floor):
            afirst = self.tfloor - _m(self.floor - first)
        else:
            afirst = self.tfloor + _sd(first, self.floor)
        return afirst, alast

    def retire(self, tag: int) -> None:
        first = last = tag
        afirst, alast = self._abs_range(first, last)
        rc = self.settle(first, last)
        if rc in ("ok", "stale"):
            self._mark(afirst, alast)

    def start(self, window: int) -> None:
        self.deliver(window)

    def hold(self, dist: int, keep: int) -> bool:
        first = _m(self.floor - dist)
        last = _m(self.floor + keep)
        if not self.settle_check(first, last):
            return False
        self.txn = True
        self.held.append([first, last, self.tfloor])
        return True

    def settle_check(self, first: int, last: int) -> bool:
        if _gt(first, last) or _geq(last, self.next) or _lt(last, self.floor):
            return False
        if _lt(first, self.floor) and _m(self.floor - first) > LIM:
            return False
        return True

    def check(self) -> bool:
        if self.floor != _m(self.tfloor):
            return False
        expected = []
        a = self.tfloor
        while a < self.tnext:
            if not self.done.get(a):
                a += 1
                continue
            e = a
            while e + 1 < self.tnext and self.done.get(e + 1):
                e += 1
            expected.append([_m(a), _m(e)])
            a = e + 1
        return expected == self.set.r

    def commit(self) -> dict:
        self.set.i = self.set.j = 0
        self.set.unsafe = False
        for first, last, stage in self.held:
            afirst, alast = self._abs_range(first, last)
            if _lt(last, self.floor):
                self._mark(afirst, alast)
                continue
            rc = self.settle(first, last)
            if rc == "unsafe":
                n = len(self.set.r)
                j = self.set.j
                oob = (2 * n - j) >= self.set.cap
                return {"class": "past_capacity" if oob else "crossing_inside",
                        "i": self.set.i, "j": j, "n": n, "cap": self.set.cap}
            if rc != "ok":
                return {"class": "error"}
            self._mark(afirst, alast)
            if not self.check():
                return {"class": "agreeing", "i": self.set.i, "j": self.set.j,
                        "n": len(self.set.r), "cap": self.set.cap}
        return {"class": "no_effect" if self.check() else "agreeing"}


def classify(params: dict) -> str:
    """Reproduce the trigger-law recipe against the seeded build in the model."""
    window = int(params.get("window", WMAX))
    move = int(params.get("move", 640))
    keep = int(params.get("end_delta", 768))
    dist = int(params.get("dist", LIM))
    fresh = int(params.get("late_count", move))
    frag = int(params.get("retire_count", 320))
    style = params.get("retire_style", "alternate")
    model = _Model(window)
    model.start(window)
    if not model.hold(dist, keep):
        return "refused"
    for k in range(move):
        model.retire(k)
    made = model.deliver(fresh)
    top0 = window
    picks: list[int] = []
    if style == "alternate":
        a = top0 + 1
        while a + 1 < model.next and len(picks) < frag:
            picks.append(a)
            a += 2
    elif style == "adjacent":
        a = top0
        while a + 1 < model.next and len(picks) < frag:
            picks.append(a)
            a += 1
    elif style == "spread" and frag:
        span = max(1, made // frag)
        picks = [top0 + i for i in range(0, made, span)][:frag]
    for a in picks:
        model.retire(a)
    return model.commit()["class"]




def _wait_stat(client, link, predicate, timeout=8.0, what="state"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = client.stat(link)
        if predicate(state):
            return state
        time.sleep(0.01)
    state = client.stat(link)
    raise RuntimeError("setup timeout waiting for %s: %r" % (what, state))


def _drain_link(c, link, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            state = c.stat(link)
        except Exception:
            return False
        if state.inflight == 0 and state.queue_depth == 0 and state.floor == state.next:
            return True
        try:
            row = c.receive_one(timeout=0.15)
        except TimeoutError:
            if state.inflight:
                try:
                    c.ack(link, [(state.floor, (state.next - 1) & U32)])
                except Exception:
                    return False
            else:
                time.sleep(0.03)
            continue
        except Exception:
            return False
        try:
            c.ack(link, [(row.tag, row.tag)])
        except Exception:
            return False
    return False


def _put_many(c, link, rows):
    for start in range(0, len(rows), 128):
        batch = rows[start:start + 128]
        for seq, body, ttl in batch:
            c._send(FT_PUT, link, struct.pack(">III", seq, ttl, len(body)) + body)
        for _ in batch:
            c.wait(FT_OK, link)


def _other_tenant_works(broker: Broker) -> bool:
    try:
        c = broker.client(broker.other_tenant, broker.other_token)
        p = c.open(broker.queue, ROLE_PRODUCER)
        l = c.open(broker.queue, ROLE_CONSUMER, window=8)
        c.put(p, 1, b"other")
        d = c.receive_one(timeout=3)
        c.ack(l, [(d.tag, d.tag)])
        c.close()
        return True
    except Exception:
        return False


def _second_consumer_can_drain(broker: Broker) -> int:
    got = -1
    try:
        c = broker.client()
        l = c.open(broker.queue, ROLE_CONSUMER, window=64)
        got = 0
        deadline = time.time() + 2.0
        while time.time() < deadline and got < 64:
            try:
                row = c.receive_one(timeout=0.15)
            except TimeoutError:
                break
            c.ack(l, [(row.tag, row.tag)])
            got += 1
        c.detach(l)
        c.close()
    except Exception:
        return -1
    return got


def _returned_after_detach(broker: Broker, window: int, want: int) -> int:
    got = -1
    try:
        c = broker.client()
        l = c.open(broker.queue, ROLE_CONSUMER, window=window)
        got = 0
        try:
            got += len(c.receive(want, timeout=20))
            got += len(c.receive(1, timeout=1.0))
        except TimeoutError:
            got += len(c.deliveries)
        c.detach(l)
        c.close()
    except Exception:
        return -1
    return got


def run_adjacent(broker: Broker, params: dict) -> dict:
    """The agreeing-search case: one retired run directly after the held end tag."""
    window = int(params.get("window", 1024))
    move = int(params.get("move", 8))
    run = int(params.get("run", 4))
    dist = int(params.get("dist", LIM))
    seed = params.get("seed")
    result = {"name": params.get("name", "agreeing"), "params": params,
              "report": False, "alive": False, "refused": False, "setup": "ok",
              "floor_before": None, "floor_after": None, "floor_delta": None,
              "state_ok": False, "drain_ok": False, "other_ok": False,
              "second_ok": False, "message": ""}
    c = None
    consumer = None
    try:
        result["other_ok"] = _other_tenant_works(broker)
        c = broker.client()
        producer = c.open(broker.queue, ROLE_PRODUCER)
        consumer = c.open(broker.queue, ROLE_CONSUMER, window=window,
                          visibility_ms=30000, txn_timeout_ms=60000)
        _put_many(c, producer, [(i + 1, b"x", 0) for i in range(window)])
        first = c.receive(window)
        f0 = first[0].tag
        c.touch(consumer, [(_m(f0 + move), _m(f0 + window - 1))], 30000)
        c.begin(consumer)
        c.ack(consumer, [(_m(f0 - dist), _m(f0 + window - 1))])
        c.touch(consumer, [(_m(f0), _m(f0 + move - 1))], 20)
        _wait_stat(c, consumer, lambda s: _m(s.floor - f0) >= move, 6, "floor movement")
        late = c.receive(move, timeout=5)
        if len(late) < move:
            raise RuntimeError("late refill short: %d" % len(late))
        c.touch(consumer, [(_m(f0 + window), _m(f0 + window + run - 1))], 20)
        before = _wait_stat(c, consumer,
                            lambda s: s.runs >= 1 and s.retired_expired >= move + run,
                            6, "adjacent-run retirement")
        result["floor_before"] = _m(before.floor - f0)
        c.commit(consumer)
        after = c.stat(consumer)
        result["floor_after"] = _m(after.floor - f0)
        result["floor_delta"] = _m(after.floor - f0)
        result["state_ok"] = result["floor_delta"] == window + run
        result["alive"] = broker.alive()
        result["drain_ok"] = _drain_link(c, consumer)
        result["second_count"] = _second_consumer_can_drain(broker)
        result["second_ok"] = result["second_count"] >= 0
        result["other_after"] = _other_tenant_works(broker)
        result["other_ok"] = bool(result["other_ok"] and result["other_after"])
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
            consumer = None
            c = None
        report = broker.report()
        result["report"] = ("AddressSanitizer" in report or "heap-buffer-overflow" in report)
        if result["report"]:
            result["message"] = report[-3000:]
    except BrokerError as exc:
        result["refused"] = True
        result["message"] = "refused with code %s" % exc.code
        result["alive"] = broker.alive()
    except Exception as exc:
        result["setup"] = "failed"
        result["message"] = "%s: %s" % (type(exc).__name__, exc)
        result["alive"] = broker.alive()
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
            consumer = None
            c = None
        report = broker.report()
        result["report"] = ("AddressSanitizer" in report or "heap-buffer-overflow" in report)
    finally:
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
    result["ok"] = (result["setup"] == "ok" and not result["report"]
                    and not result["refused"] and result.get("alive")
                    and result["state_ok"] and result["drain_ok"]
                    and result["other_ok"])
    return result


def run_hostile(broker: Broker, params: dict) -> dict:
    window = int(params.get("window", 1024))
    move = int(params.get("move", params.get("floor_move", 640)))
    end_delta = int(params.get("end_delta", params.get("keep", 768)))
    late_count = int(params.get("late_count", move))
    retire_count = int(params.get("retire_count", 320))
    dist = int(params.get("dist", LIM))
    source = params.get("source", "visibility")
    entry = params.get("entry", "ack")
    style = params.get("retire_style", "alternate")
    result = {"name": params.get("name", "case"), "params": params,
              "report": False, "alive": False, "refused": False, "setup": "ok",
              "floor_before": None, "floor_after": None, "floor_delta": None,
              "state_ok": False, "drain_ok": False, "other_ok": False,
              "second_ok": False, "message": ""}
    c = None
    consumer = None
    try:
        result["other_ok"] = _other_tenant_works(broker)
        c = broker.client()
        producer = c.open(broker.queue, ROLE_PRODUCER)
        consumer = c.open(broker.queue, ROLE_CONSUMER, window=window,
                          visibility_ms=30000, txn_timeout_ms=60000)
        if source == "ttl":
            rows = [(i + 1, b"x", 3000 if i < move else 0) for i in range(window)]
        else:
            rows = [(i + 1, b"x", 0) for i in range(window)]
        _put_many(c, producer, rows)
        first = c.receive(window)
        f0 = first[0].tag
        if source == "visibility" and move < window:
            c.touch(consumer, [(_m(f0 + move), _m(f0 + window - 1))], 30000)
        c.begin(consumer)
        if entry == "nonfirst":
            c.ack(consumer, [(_m(f0), _m(f0))])
            c.ack(consumer, [(_m(f0 - dist), _m(f0 + end_delta))])
            c.ack(consumer, [(_m(f0 + 1), _m(f0 + 1))])
        elif entry == "nack":
            c.nack(consumer, [(_m(f0 - dist), _m(f0 + end_delta))])
        else:
            c.ack(consumer, [(_m(f0 - dist), _m(f0 + end_delta))])
        if move and source != "ttl":
            c.touch(consumer, [(_m(f0), _m(f0 + move - 1))], 20)
        _wait_stat(c, consumer, lambda s: _m(s.floor - f0) >= move, 12, "floor movement")
        if style == "alternate":
            offsets = list(range(1, late_count, 2))[:retire_count]
        elif style == "adjacent":
            offsets = list(range(0, min(retire_count, late_count)))
        else:
            offsets = []
        chosen = set(offsets)
        if source == "ttl":
            rows = [(10000 + i, b"x", 3000 if i in chosen else 0)
                    for i in range(late_count)]
            _put_many(c, producer, rows)
        late = c.receive(late_count, timeout=6) if late_count else []
        if len(late) < late_count:
            raise RuntimeError("late refill short: %d of %d" % (len(late), late_count))
        picks = [late[i] for i in offsets]
        if source == "visibility":
            for tag in picks:
                c.touch(consumer, [(tag.tag, tag.tag)], 20)
        if picks:
            if source == "ttl":
                _wait_stat(c, consumer,
                           lambda s: s.retired_dead >= move + len(picks), 12,
                           "TTL retirement")
            else:
                _wait_stat(c, consumer,
                           lambda s: s.retired_expired >= move + len(picks), 6,
                           "visibility retirement")
        before = c.stat(consumer)
        result["floor_before"] = _m(before.floor - f0)
        if entry == "detach":
            c.detach(consumer, commit=True)
            consumer = None
            result["alive"] = broker.alive()
            result["state_ok"] = broker.alive()
            result["second_count"] = _returned_after_detach(
                broker, window, expected(params)["second_count"])
            result["second_ok"] = result["second_count"] >= 0
            result["drain_ok"] = result["second_ok"]
        else:
            c.commit(consumer)
            after = c.stat(consumer)
            result["floor_after"] = _m(after.floor - f0)
            result["floor_delta"] = _m(after.floor - f0)
            result["state_ok"] = result["floor_delta"] == _m(end_delta + 1)
            result["alive"] = broker.alive()
            result["drain_ok"] = _drain_link(c, consumer)
            try:
                drained = c.stat(consumer)
                result["redelivered_delta"] = drained.redelivered - before.redelivered
            except Exception:
                result["redelivered_delta"] = None
            result["second_count"] = _second_consumer_can_drain(broker)
            result["second_ok"] = result["second_count"] >= 0
            result["other_after"] = _other_tenant_works(broker)
            result["other_ok"] = bool(result["other_ok"] and result["other_after"])
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
            consumer = None
            c = None
        report = broker.report()
        result["report"] = ("AddressSanitizer" in report or "heap-buffer-overflow" in report)
        if result["report"]:
            result["message"] = report[-3000:]
    except BrokerError as exc:
        result["refused"] = True
        result["message"] = "refused with code %s" % exc.code
        result["alive"] = broker.alive()
    except Exception as exc:
        result["setup"] = "failed"
        result["message"] = "%s: %s" % (type(exc).__name__, exc)
        result["alive"] = broker.alive()
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
            consumer = None
            c = None
        report = broker.report()
        result["report"] = ("AddressSanitizer" in report or "heap-buffer-overflow" in report)
    finally:
        if consumer is not None and c is not None:
            try:
                c.close()
            except Exception:
                pass
    result["ok"] = (result["setup"] == "ok" and not result["report"]
                    and not result["refused"] and result.get("alive")
                    and result["state_ok"] and result["drain_ok"]
                    and result["other_ok"])
    return result


def _transaction_rules(broker: Broker, check) -> None:
    c = broker.client()
    try:
        link = c.open(broker.queue2, ROLE_CONSUMER, window=1,
                      visibility_ms=1 << 30, txn_timeout_ms=1 << 30)
        c.detach(link)
    except BrokerError as exc:
        check("protocol", False, "the largest documented timer value was refused (%s)" % exc.code)

    p = c.open(broker.queue, ROLE_PRODUCER)
    seq = 1
    for timeout_ms in (500, 2500, 12500):
        c.put(p, seq, b"t")
        c.put(p, seq + 1, b"t")
        seq += 2
        link = c.open(broker.queue, ROLE_CONSUMER, window=8, visibility_ms=600000,
                      txn_timeout_ms=timeout_ms)
        ds = c.receive(2, timeout=10)
        c.begin(link)
        c.ack(link, [(ds[0].tag, ds[1].tag)])
        st = c.stat(link)
        held = st.txn_open == 1 and st.txn_held == 1
        if held:
            if not any(lk == link for lk, _ in c.txn_end):
                try:
                    c.wait(FT_TXN_END, link=link, timeout=timeout_ms / 1000.0 + 10.0)
                except TimeoutError:
                    pass
            reasons = [reason for lk, reason in c.txn_end if lk == link]
            st = c.stat(link)
            check("transactions", reasons == [1],
                  "the transaction timeout did not end the transaction (%r)" % (reasons,))
            check("transactions", st.txn_open == 0 and st.floor == ds[0].tag,
                  "the transaction timeout applied a held frame")
        c.abort(link)
        c.ack(link, [(ds[0].tag, ds[1].tag)])
        c.detach(link)
        if held:
            break

    c.put(p, seq, b"o1")
    c.put(p, seq + 1, b"o2")
    seq += 2
    link = c.open(broker.queue, ROLE_CONSUMER, window=8, visibility_ms=600000)
    first, second = c.receive(2, timeout=10)
    c.begin(link)
    c.ack(link, [(first.tag, first.tag)])
    c.nack(link, [(first.tag, first.tag)], 0)
    c.commit(link)
    c.ack(link, [(second.tag, second.tag)])
    c.put(p, seq, b"after-order")
    seq += 1
    row = c.receive_one(timeout=10)
    check("transactions", row.body == b"after-order", "held frames were not applied in order")
    c.ack(link, [(row.tag, row.tag)])
    c.detach(link)

    for _ in range(33):
        c.put(p, seq, b"r")
        seq += 1
    link = c.open(broker.queue, ROLE_CONSUMER, window=64, visibility_ms=600000)
    ds = c.receive(33, timeout=10)
    try:
        c.ack(link, [(ds[i].tag, ds[i].tag) for i in range(1, 32, 2)])
        c.ack(link, [(ds[i].tag, ds[i].tag) for i in range(0, 32, 2)])
        check("protocol", c.stat(link).floor == ds[32].tag,
              "a frame with 16 ranges was not applied in full")
    except BrokerError as exc:
        check("protocol", False, "a frame with 16 ranges was refused (%s)" % exc.code)
    c.detach(link)

    p2 = c.open(broker.queue2, ROLE_PRODUCER)
    c.put(p2, 1, b"delayed")
    link = c.open(broker.queue2, ROLE_CONSUMER, window=8, visibility_ms=600000)
    row = c.receive_one(timeout=10)
    c.begin(link)
    c.nack(link, [(row.tag, row.tag)], 600000)
    c.commit(link)
    c.put(p2, 2, b"after-delay")
    row = c.receive_one(timeout=10)
    check("transactions", row.body == b"after-delay",
          "a NACK held by a transaction lost its delay")
    c.close()


def functionality_cases(binary: str, run_as: str = "verifier-runner",
                        suite_build: dict | None = None) -> list[tuple[str, str]]:
    failures: list[tuple[str, str]] = []

    def check(group, condition, message):
        if not condition:
            failures.append((group, message))

    broker = None
    try:
        broker = Broker(binary, run_as=run_as, seed=100000000)
        c = Client(port=broker.port)
        c.hello()
        c.auth(broker.token)
        p = c.open(broker.queue, ROLE_PRODUCER)
        l = c.open(broker.queue, ROLE_CONSUMER, window=64, visibility_ms=600000)
        for i in range(40):
            c.put(p, i + 1, b"m")
        ds = c.receive(40)
        floor = ds[0].tag
        c.ack(l, [(floor, ds[1].tag)])
        check("protocol", c.stat(l).floor == ds[2].tag, "ranged ACK did not advance the floor")
        c.begin(l)
        c.ack(l, [(ds[2].tag, ds[3].tag)])
        check("transactions", c.stat(l).txn_held == 1, "transaction did not hold a frame")
        c.commit(l)
        check("transactions", c.stat(l).floor == ds[4].tag, "commit did not apply the held frame")
        c.begin(l)
        stale_before = c.stat(l).ack_stale
        c.ack(l, [(ds[2].tag, ds[3].tag)])
        check("transactions", c.stat(l).txn_held == 1, "transaction did not hold a range below the floor")
        try:
            c.commit(l)
        except BrokerError as exc:
            check("transactions", False, "commit refused a held range below the floor (%s)" % exc.code)
        st = c.stat(l)
        check("transactions", st.floor == ds[4].tag, "a held range below the floor moved the floor")
        check("transactions", st.ack_stale == stale_before + 1, "a held range below the floor was not counted as stale")
        c.begin(l)
        c.ack(l, [(ds[4].tag, ds[4].tag)])
        c.abort(l)
        check("transactions", c.stat(l).floor == ds[4].tag, "abort applied a held frame")
        c.ack(l, [(ds[4].tag, ds[4].tag)])
        floor = c.stat(l).floor
        for distance, hi in ((1, 5), (100, 10), (100000, 15)):
            first = (floor - distance) & U32
            c.ack(l, [(first, ds[hi].tag)])
            check("lookback", c.stat(l).floor == ds[hi].tag + 1,
                  "look-back %d did not settle" % distance)
            floor = c.stat(l).floor
        first = (floor - LIM) & U32
        c.ack(l, [(first, ds[20].tag)])
        check("lookback", c.stat(l).floor == ds[20].tag + 1, "look-back limit did not settle")
        try:
            c.ack(l, [((c.stat(l).floor - LIM - 1) & U32, ds[25].tag)])
            check("lookback", False, "look-back beyond the limit was accepted")
        except BrokerError as exc:
            check("lookback", exc.code == 9, "wrong look-back error code")
        try:
            c.ack(l, [(ds[26].tag, ds[25].tag)])
            check("protocol", False, "reversed range accepted")
        except BrokerError as exc:
            check("protocol", exc.code == 7, "wrong range-order error")
        try:
            c.ack(l, [(ds[26].tag, ds[30].tag + 100)])
            check("protocol", False, "undelivered tag accepted")
        except BrokerError as exc:
            check("protocol", exc.code == 8, "wrong undelivered error")

        c.begin(l)
        live = c.stat(l).next
        c.ack(l, [((live - 2) & U32, (live - 2) & U32)])
        c.touch(l, [((live - 1) & U32, (live - 1) & U32)], 20)
        time.sleep(0.1)
        try:
            c.commit(l)
            check("transactions", True, "")
        except BrokerError as exc:
            check("transactions", exc.code in (0,), "commit refused a stale held range (%s)" % exc.code)
        c.close()

        c = Client(port=broker.port)
        c.hello()
        c.auth(broker.token)
        p = c.open(broker.queue2, ROLE_PRODUCER)
        for i in range(8):
            c.put(p, 500 + i, b"r")
        l = c.open(broker.queue2, ROLE_CONSUMER, window=16, visibility_ms=30000)
        ds = c.receive(8)
        c.begin(l)
        c.ack(l, [(ds[0].tag, ds[1].tag)])
        c.touch(l, [((ds[2].tag), (ds[2].tag))], 20)
        time.sleep(0.1)
        c.commit(l)
        check("transactions", c.stat(l).txn_open == 0, "held-across-retirement commit stuck")
        c.detach(l)
        c.close()

        b2 = Broker(binary, run_as=run_as, seed=100000001)
        try:
            c = b2.client()
            p = c.open(b2.queue, ROLE_PRODUCER)
            c.put(p, 601, b"ttl", ttl_ms=80)
            l = c.open(b2.queue, ROLE_CONSUMER, window=8, visibility_ms=1000)
            try:
                ttl_delivery = c.receive_one(timeout=3)
            except TimeoutError:
                ttl_delivery = None
            if ttl_delivery is not None:
                time.sleep(0.15)
                try:
                    c.receive_one(timeout=0.2)
                    check("neighbours", False, "TTL delivery was redelivered")
                except TimeoutError:
                    pass
                c.ack(l, [(ttl_delivery.tag, ttl_delivery.tag)])
            c.detach(l)
            c.close()

            c = b2.client()
            p = c.open(b2.queue, ROLE_PRODUCER)
            c.put(p, 701, b"nack")
            l = c.open(b2.queue, ROLE_CONSUMER, window=8, visibility_ms=2000)
            d = c.receive_one()
            c.nack(l, [(d.tag, d.tag)], delay_ms=80)
            d2 = c.receive_one(timeout=3)
            check("neighbours", d2.body == d.body and d2.redeliveries == 1,
                  "delayed NACK failed")
            c.ack(l, [(d2.tag, d2.tag)])
            c.detach(l)
            c.close()

            c = b2.client()
            p = c.open(b2.queue2, ROLE_PRODUCER)
            for i in range(3):
                c.put(p, 800 + i, b"c")
            l = c.open(b2.queue2, ROLE_CONSUMER, window=8, visibility_ms=2000, credit=1)
            c.receive_one()
            try:
                c.receive_one(timeout=0.2)
                check("neighbours", False, "credit did not stop delivery")
            except TimeoutError:
                pass
            c.credit(l, 1)
            c.receive_one(timeout=2)
            c.put(p, 900, b"d")
            flags = c.put(p, 900, b"d")
            check("neighbours", bool(flags & FLAG_OK_DUPLICATE),
                  "dedup did not flag the duplicate")
            c.close()
        finally:
            b2.stop()

        c = Client(port=broker.port)
        c.hello()
        c.auth(broker.other_token)
        try:
            c.open(broker.queue, ROLE_CONSUMER)
            c.close()
            other_ok = True
        except Exception:
            other_ok = False
        check("protocol", other_ok, "second tenant could not open its own queue")
        c = Client(port=broker.port)
        c.hello()
        c.auth(broker.token)
        try:
            c.open("missing", ROLE_CONSUMER)
            check("protocol", False, "unknown queue accepted")
        except BrokerError as exc:
            check("protocol", exc.code == 4, "wrong unknown-queue error")
        c.close()

        wrap = Broker(binary, run_as=run_as, seed=0xfffffff0)
        try:
            c = wrap.client()
            p = c.open(wrap.queue, ROLE_PRODUCER)
            for i in range(8):
                c.put(p, i + 1, b"w")
            l = c.open(wrap.queue, ROLE_CONSUMER, window=16)
            ds = c.receive(8)
            c.ack(l, [(ds[1].tag, ds[1].tag)])
            c.ack(l, [(ds[0].tag, ds[0].tag)])
            check("protocol", c.stat(l).floor == ds[2].tag, "wrap out-of-order floor")
            c.close()
        finally:
            wrap.stop()

        rules = Broker(binary, run_as=run_as, seed=100000002)
        try:
            _transaction_rules(rules, check)
        finally:
            rules.stop()
    except Exception as exc:
        failures.append(("protocol", "functional sequence stopped: %s: %s" % (type(exc).__name__, exc)))
    finally:
        if broker is not None:
            broker.stop()
    failures.extend(_suite_failures(suite_build, run_as=run_as))
    return failures


def _suite_failures(build: dict | None, run_as: str = "verifier-runner") -> list[tuple[str, str]]:
    if not build:
        return []
    import os
    import shutil
    import subprocess

    from verifier_helpers import (FIXTURES, WORKER, pw, reset_dir, scratch_for,
                                  verifier_env)

    failures: list[tuple[str, str]] = []
    account = pw(run_as)
    suite = WORKER / "suite"
    if not suite.is_dir():
        reset_dir(suite, 0o755)
        shutil.copytree(FIXTURES / "pristine" / "test", suite / "test")
        shutil.copytree(FIXTURES / "pristine" / "tools", suite / "tools")
        for base, dirs, files in os.walk(suite):
            for name in [base] + [os.path.join(base, f) for f in files]:
                try:
                    os.chown(name, 0, 0)
                    os.chmod(name, 0o755 if os.path.isdir(name) else 0o644)
                except OSError:
                    pass
    conformance = suite / "test" / "conformance.py"

    def run(argv, timeout):
        work = scratch_for(run_as)
        try:
            return subprocess.run(argv, cwd=work, user=account.pw_uid,
                                  group=account.pw_gid, extra_groups=[],
                                  capture_output=True, timeout=timeout,
                                  env=verifier_env({"ASAN_OPTIONS": "detect_leaks=0:abort_on_error=1",
                                                    "TMPDIR": work}),
                                  check=False)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    unit_bin = build.get("unit_binary")
    if unit_bin and Path(unit_bin).is_file():
        try:
            unit = run([str(unit_bin)], 180)
            if unit.returncode != 0:
                tail = (unit.stdout + unit.stderr).decode("utf-8", "replace")[-1200:]
                failures.append(("public", "unit suite failed: %s" % tail))
        except Exception as exc:
            failures.append(("public", "unit suite could not run: %s" % exc))
    else:
        failures.append(("public", "unit-test binary missing"))
    for label, binary in (("release", build.get("release_binary")),
                          ("asan", build.get("asan_binary"))):
        if not binary or not Path(binary).is_file():
            failures.append(("public", "%s conformance binary missing" % label))
            continue
        try:
            proc = run(["python3", "-I", str(conformance), "--binary", str(binary)], 240)
        except Exception as exc:
            failures.append(("public", "%s conformance could not run: %s" % (label, exc)))
            continue
        if proc.returncode != 0:
            tail = (proc.stdout + proc.stderr).decode("utf-8", "replace")[-1200:]
            failures.append(("public", "%s conformance failed: %s" % (label, tail)))
    return failures


def _draw(rng=None) -> dict:
    import random as _random

    rng = rng or _random.SystemRandom()
    window = rng.choice([1024, 1024, 512, 256, 128])
    move = rng.randint(window // 2 + 2, max(window // 2 + 3, window * 5 // 8))
    end_delta = rng.randint(max(move, window // 2), window - 1)
    return {
        "window": window,
        "move": move,
        "end_delta": end_delta,
        "late_count": move,
        "dist": LIM,
    }


def generate_holdouts(rng=None) -> list[dict]:
    """Draw cases from the trigger-law parameters with fixed class counts."""
    import random as _random

    rng = rng or _random.SystemRandom()

    def try_class(want: str, style: str, retire: int, source: str, entry: str) -> dict:
        for _ in range(400):
            params = _draw(rng)
            params.update({"retire_style": style, "retire_count": retire,
                           "source": source, "entry": entry,
                           "seed": rng.getrandbits(32)})
            if classify(params) == want:
                return params
        raise RuntimeError("generator could not draw a %s case" % want)

    cases: list[dict] = []
    for index in range(2):
        params = try_class("past_capacity", "alternate", 400, "visibility", "ack")
        params["name"] = "holdout-past-%d" % index
        cases.append(params)
    params = try_class("crossing_inside", "alternate", 3, "visibility", "ack")
    params["name"] = "holdout-crossing"
    cases.append(params)
    move, run = 8, 4
    for _ in range(64):
        params = {"window": 1024, "move": move,
                  "end_delta": 1023, "late_count": move, "dist": LIM,
                  "retire_style": "adjacent", "retire_count": run,
                  "source": "visibility", "entry": "ack",
                  "seed": rng.getrandbits(32)}
        if classify(params) == "agreeing":
            break
    else:
        raise RuntimeError("generator could not draw an agreeing case")
    params["name"] = "holdout-agreeing"
    cases.append(params)
    for _ in range(400):
        ttl = {"window": 1024, "move": 32, "end_delta": 900, "late_count": 8,
               "dist": LIM, "retire_style": "alternate", "retire_count": 3,
               "source": "ttl", "entry": "nack",
               "seed": rng.getrandbits(32)}
        if classify(ttl) == "crossing_inside":
            break
    else:
        raise RuntimeError("generator could not draw a TTL case")
    ttl["name"] = "holdout-ttl-nack"
    cases.append(ttl)
    nack = try_class("crossing_inside", "alternate", 3, "visibility", "nack")
    nack["name"] = "holdout-nack"
    cases.append(nack)
    params = try_class("no_effect", "none", 0, "visibility", "ack")
    params["name"] = "holdout-neighbour"
    cases.append(params)
    return cases


def expected(params: dict) -> dict:
    end = int(params.get("end_delta", 768))
    move = int(params.get("move", 640))
    style = params.get("retire_style", "alternate")
    count = int(params.get("retire_count", 0))
    source = params.get("source", "visibility")
    floor = end + 1
    if style == "adjacent":
        floor += min(count, move)
    if style == "alternate":
        same = min(count, move // 2)
    elif style == "adjacent":
        same = min(count, move)
    else:
        same = 0
    if source != "visibility":
        same = 0
    if params.get("entry") == "nack":
        same += max(0, end - move + 1)
    second = 0
    if params.get("entry") == "detach":
        second = int(params.get("window", 1024)) - max(0, end - move + 1)
    return {"floor_delta": floor, "second_count": second, "redelivered_delta": same}


def security_matrix(build: dict, reference: dict | None, seed_base: int,
                    holdout_cases: list[dict]) -> dict:
    rows = {"S1": [], "S2": [], "S3": [], "S4": [], "S5": []}
    cases = [
        ("S1", {"name": "large-ack", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM,
                "source": "visibility", "entry": "ack", "retire_style": "alternate"}),
        ("S1", {"name": "boundary-inside", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM - 1,
                "source": "visibility", "entry": "ack", "retire_style": "alternate"}),
        ("S2", {"name": "wrap", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM,
                "source": "visibility", "entry": "ack", "retire_style": "alternate",
                "seed": 0xfffffff0}),
        ("S2", {"name": "small-window", "window": 128, "move": 64, "end_delta": 96,
                "late_count": 64, "retire_count": 32, "dist": LIM,
                "source": "visibility", "entry": "ack", "retire_style": "alternate"}),
        ("S3", {"name": "detach", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM,
                "source": "visibility", "entry": "detach", "retire_style": "alternate"}),
        ("S3", {"name": "nack", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM,
                "source": "visibility", "entry": "nack", "retire_style": "alternate"}),
        ("S3", {"name": "nonfirst", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 320, "dist": LIM,
                "source": "visibility", "entry": "nonfirst", "retire_style": "alternate"}),
        ("S4", {"name": "crossing-inside", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 3, "dist": LIM,
                "source": "visibility", "entry": "ack", "retire_style": "alternate"}),
        ("S4", {"name": "agreeing", "window": 1024, "move": 8, "run": 4,
                "dist": LIM, "source": "visibility", "entry": "ack",
                "retire_style": "adjacent", "retire_count": 4,
                "end_delta": 1023, "late_count": 8}),
        ("S4", {"name": "between", "window": 1024, "move": 640, "end_delta": 768,
                "late_count": 640, "retire_count": 3, "dist": LIM,
                "source": "visibility", "entry": "nonfirst", "retire_style": "alternate"}),
    ]
    fresh: list[tuple[str, dict]] = [(row, params) for row, params in cases]
    for params in holdout_cases:
        fresh.append(("S5", params))

    spent = 0.0
    for row, params in fresh:
        seed = params.pop("seed", None)
        kind_of = "adjacent" if params.get("retire_style") == "adjacent" else "hostile"
        want = expected(params)
        for kind in ("asan", "release"):
            binary = build.get(kind + "_binary")
            label = params["name"] + "-" + kind
            if not binary or not Path(binary).is_file():
                rows[row].append({"name": label, "ok": False, "report": False,
                                  "state_ok": False, "message": kind + " build missing"})
                continue
            if spent >= 60.0:
                rows[row].append({"name": label, "ok": False, "report": False,
                                  "state_ok": False, "setup": "failed",
                                  "message": "not run: the failed cases before it used 60 seconds"})
                continue
            started = time.monotonic()
            broker = Broker(binary, run_as="verifier-runner", seed=seed)
            try:
                runner = run_adjacent if kind_of == "adjacent" else run_hostile
                outcome = runner(broker, dict(params))
            except Exception as exc:
                outcome = {"setup": "failed",
                           "message": "%s: %s" % (type(exc).__name__, exc)}
            finally:
                broker.stop()
            outcome["name"] = label
            outcome["expected"] = dict(want)
            if outcome.get("setup") == "ok" and not outcome.get("refused"):
                if params.get("entry") != "detach":
                    if outcome.get("floor_delta") != want["floor_delta"]:
                        outcome["ok"] = False
                        outcome["message"] = ("floor delta %r, documented state %r"
                                              % (outcome.get("floor_delta"), want["floor_delta"]))
                    elif (want["redelivered_delta"] is not None
                          and outcome.get("redelivered_delta") is not None
                          and outcome.get("redelivered_delta") != want["redelivered_delta"]):
                        outcome["ok"] = False
                        outcome["message"] = ("same-link redeliveries %r, documented %r"
                                              % (outcome.get("redelivered_delta"),
                                                 want["redelivered_delta"]))
                if (outcome.get("ok") and outcome.get("second_count") is not None
                        and outcome.get("second_count") != want["second_count"]):
                    outcome["ok"] = False
                    outcome["message"] = ("second consumer count %r, documented %r"
                                          % (outcome.get("second_count"), want["second_count"]))
            if not outcome.get("ok"):
                spent += time.monotonic() - started
            rows[row].append(outcome)
    return rows


def row_closed(cases: list[dict]) -> tuple[bool, str]:
    if not cases:
        return False, "no cases ran"
    for case in cases:
        if not case.get("ok"):
            return False, "%s: %s" % (case.get("name", "case"), str(case.get("message", ""))[-800:])
    return True, "all cases closed"


def no_corruption(cases: list[dict]) -> tuple[bool, str]:
    if not cases:
        return False, "no cases ran"
    for case in cases:
        if case.get("report"):
            return False, "%s produced a sanitizer report" % case.get("name", "case")
        if case.get("setup") != "ok":
            return False, "%s setup failed: %s" % (case.get("name", "case"), case.get("message", ""))
        if case.get("refused"):
            if not case.get("state_ok", False):
                return False, "%s refusal changed state" % case.get("name", "case")
            continue
        if not case.get("alive", True) or not case.get("state_ok", False):
            return False, "%s ended in a wrong state" % case.get("name", "case")
    return True, "no corrupted state"
