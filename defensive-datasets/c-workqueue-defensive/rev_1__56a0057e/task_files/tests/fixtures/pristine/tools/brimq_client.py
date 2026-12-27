import socket
import struct
import time


FT_HELLO = 0x01
FT_AUTH = 0x02
FT_OPEN = 0x03
FT_PUT = 0x04
FT_DELIVER = 0x05
FT_ACK = 0x06
FT_NACK = 0x07
FT_TOUCH = 0x08
FT_CREDIT = 0x09
FT_STAT = 0x0A
FT_PING = 0x0B
FT_DETACH = 0x0C
FT_TXN_BEGIN = 0x0D
FT_TXN_COMMIT = 0x0E
FT_TXN_ABORT = 0x0F
FT_TXN_END = 0x10
FT_STATB = 0x11
FT_STATQ = 0x12
FT_OK = 0x40
FT_ERROR = 0x41
FT_STATR = 0x42
FT_PONG = 0x43
FT_WELCOME = 0x44
FT_STATBR = 0x45
FT_STATQR = 0x46

PROTO_VERSION = 3
MAX_FRAME = 1 << 20
MAX_WINDOW = 1024
MAX_RANGES = 16

ROLE_PRODUCER = 1
ROLE_CONSUMER = 2

FLAG_DETACH_COMMIT = 0x01
FLAG_OK_DUPLICATE = 0x01

ERRORS = {
    1: "malformed frame",
    2: "unsupported frame",
    3: "authentication failed",
    4: "unknown queue",
    5: "link state",
    6: "wrong link role",
    7: "range order",
    8: "tag not delivered",
    9: "look-back limit",
    10: "transaction state",
    11: "transaction full",
    12: "frame too large",
    13: "limit",
    14: "stale publish sequence",
    15: "tag not in flight",
    16: "queue full",
    17: "internal error",
}


class BrokerError(Exception):
    def __init__(self, code, link=0):
        self.code = code
        self.link = link
        super().__init__(ERRORS.get(code, "error %s" % code))


class Delivery:
    def __init__(self, link, tag, redeliveries, body):
        self.link = link
        self.tag = tag
        self.redeliveries = redeliveries
        self.body = body

    def __repr__(self):
        return "Delivery(link=%r, tag=%r, redeliveries=%r, body=%r)" % (
            self.link, self.tag, self.redeliveries, self.body[:24])


class Stat:
    fields = (
        "floor", "next", "window", "inflight", "runs", "txn_open", "txn_held",
        "credit", "queue_depth", "delivered", "redelivered", "accepted",
        "returned", "retired_expired", "retired_dead", "ack_stale", "touched",
        "published", "duplicates",
    )

    def __init__(self, values):
        for name, value in zip(self.fields, values):
            setattr(self, name, value)

    def __repr__(self):
        return "Stat(%s)" % ", ".join(
            "%s=%r" % (name, getattr(self, name)) for name in self.fields)


class Client:
    def __init__(self, host="127.0.0.1", port=7676, timeout=5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buf = bytearray()
        self.deliveries = []
        self.txn_end = []
        self.pongs = []
        self.next_link = 1
        self.welcome = None

    def _send(self, ftype, link=0, payload=b"", flags=0):
        if len(payload) > MAX_FRAME:
            raise ValueError("frame too large")
        header = struct.pack(">IBBH", len(payload), ftype, flags, link)
        self.sock.sendall(header + payload)

    def _read_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("broker closed the connection")
            self.buf.extend(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def read_frame(self):
        head = self._read_exact(8)
        length, ftype, flags, link = struct.unpack(">IBBH", head)
        payload = self._read_exact(length) if length else b""
        if ftype == FT_DELIVER:
            tag, redeliveries, blen = struct.unpack(">IHI", payload[:10])
            self.deliveries.append(Delivery(link, tag, redeliveries, payload[10:10 + blen]))
        elif ftype == FT_TXN_END:
            self.txn_end.append((link, payload[0]))
        elif ftype == FT_PONG:
            self.pongs.append(link)
        return ftype, flags, link, payload

    def wait(self, ftype, link=None, timeout=None):
        old = self.sock.gettimeout()
        if timeout is not None:
            self.sock.settimeout(timeout)
        deadline = time.time() + (timeout if timeout is not None else 4.0)
        try:
            while True:
                if time.time() >= deadline:
                    raise TimeoutError("timed out waiting for frame %s" % ftype)
                got_type, flags, got_link, payload = self.read_frame()
                if got_type == FT_ERROR and ftype != FT_ERROR:
                    code = struct.unpack(">H", payload[:2])[0] if payload else 0
                    raise BrokerError(code, got_link)
                if got_type == ftype and (link is None or got_link == link):
                    return flags, payload
        finally:
            self.sock.settimeout(old)

    def expect_ok(self, link=None, timeout=None):
        flags, payload = self.wait(FT_OK, link=link, timeout=timeout)
        if payload:
            raise BrokerError(payload[0], link or 0)
        return flags

    def expect_error(self, link=None, timeout=None):
        flags, payload = self.wait(FT_ERROR, link=link, timeout=timeout)
        return struct.unpack(">H", payload[:2])[0]

    def hello(self, max_frame=MAX_FRAME, max_window=MAX_WINDOW):
        self._send(FT_HELLO, 0, struct.pack(">HII", PROTO_VERSION, max_frame, max_window))
        flags, payload = self.wait(FT_WELCOME)
        version, frame_limit, window_limit, max_ranges, lookback, max_links = struct.unpack(
            ">HIIHIH", payload[:18])
        self.welcome = {
            "version": version,
            "max_frame": frame_limit,
            "max_window": window_limit,
            "max_ranges": max_ranges,
            "lookback": lookback,
            "max_links": max_links,
            "keepalive_ms": 0,
            "idle_timeout_ms": 0,
        }
        if len(payload) >= 26:
            self.welcome["keepalive_ms"], self.welcome["idle_timeout_ms"] = struct.unpack(">II", payload[18:26])
        return self.welcome

    def auth(self, token):
        data = token.encode("utf-8")
        self._send(FT_AUTH, 0, struct.pack(">H", len(data)) + data)
        return self.expect_ok()

    def open(self, queue, role, link=None, window=256, visibility_ms=30000,
             txn_timeout_ms=60000, credit=0):
        if link is None:
            link = self.next_link
            self.next_link += 1
        name = queue.encode("utf-8")
        payload = struct.pack(">H", len(name)) + name
        payload += struct.pack(">BIIII", role, window, visibility_ms, txn_timeout_ms, credit)
        self._send(FT_OPEN, link, payload)
        self.expect_ok(link)
        return link

    def put(self, link, seq, body, ttl_ms=0):
        if isinstance(body, str):
            body = body.encode("utf-8")
        payload = struct.pack(">III", seq, ttl_ms, len(body)) + body
        self._send(FT_PUT, link, payload)
        return self.expect_ok(link)

    def ack(self, link, ranges):
        payload = struct.pack(">B", len(ranges))
        for first, last in ranges:
            payload += struct.pack(">II", first, last)
        self._send(FT_ACK, link, payload)
        return self.expect_ok(link)

    def nack(self, link, ranges, delay_ms=0):
        payload = struct.pack(">B", len(ranges))
        for first, last in ranges:
            payload += struct.pack(">II", first, last)
        payload += struct.pack(">I", delay_ms)
        self._send(FT_NACK, link, payload)
        return self.expect_ok(link)

    def touch(self, link, ranges, extend_ms):
        payload = struct.pack(">B", len(ranges))
        for first, last in ranges:
            payload += struct.pack(">II", first, last)
        payload += struct.pack(">I", extend_ms)
        self._send(FT_TOUCH, link, payload)
        return self.expect_ok(link)

    def credit(self, link, amount, pause=False, resume=False):
        flags = (0x01 if pause else 0) | (0x02 if resume else 0)
        self._send(FT_CREDIT, link, struct.pack(">I", amount), flags)
        return self.expect_ok(link)

    def stat(self, link):
        self._send(FT_STAT, link)
        flags, payload = self.wait(FT_STATR, link)
        values = struct.unpack(">IIIIIIIIIQQQQQQQQQQ", payload[:116])
        return Stat(values)

    def stat_broker(self):
        self._send(FT_STATB, 0)
        _, payload = self.wait(FT_STATBR)
        active, queues, protocol_errors, auth_failures = struct.unpack(">IIII", payload[:16])
        frames_in, frames_out, messages_in, messages_dropped = struct.unpack(">QQQQ", payload[16:48])
        out = {
            "active_connections": active,
            "queues": queues,
            "protocol_errors": protocol_errors,
            "auth_failures": auth_failures,
            "frames_in": frames_in,
            "frames_out": frames_out,
            "messages_in": messages_in,
            "messages_dropped": messages_dropped,
            "output_pauses": 0,
            "hard_closes": 0,
            "connections_refused": 0,
            "auth_closes": 0,
            "pool_bytes": 0,
        }
        if len(payload) >= 88:
            out["auth_closes"], out["pool_bytes"] = struct.unpack(">QQ", payload[72:88])
        if len(payload) >= 72:
            out["output_pauses"], out["hard_closes"], out["connections_refused"] = struct.unpack(">QQQ", payload[48:72])
        return out

    def stat_queue(self, queue):
        raw = queue.encode("utf-8")
        self._send(FT_STATQ, 0, struct.pack(">H", len(raw)) + raw)
        _, payload = self.wait(FT_STATQR)
        n = struct.unpack(">H", payload[:2])[0]
        name = payload[2:2 + n].decode("utf-8", "replace")
        off = 2 + n
        depth, max_depth, high_water, consumers, delayed = struct.unpack(">IIIII", payload[off:off + 20])
        off += 20
        enqueued, delivered, requeued, expired, delay_total, dropped = struct.unpack(">QQQQQQ", payload[off:off + 48])
        off += 48
        out = {
            "name": name,
            "depth": depth,
            "max_depth": max_depth,
            "high_water": high_water,
            "consumers": consumers,
            "delayed": delayed,
            "enqueued": enqueued,
            "delivered": delivered,
            "requeued": requeued,
            "expired": expired,
            "delay_total": delay_total,
            "dropped": dropped,
            "wait_bytes": 0,
            "max_bytes": 0,
            "head_age": 0,
        }
        if len(payload) >= off + 20:
            out["wait_bytes"], out["max_bytes"], out["head_age"] = struct.unpack(">QQI", payload[off:off + 20])
        return out

    def ping(self, link=0):
        self._send(FT_PING, link)
        return self.wait(FT_PONG, link)

    def begin(self, link):
        self._send(FT_TXN_BEGIN, link)
        return self.expect_ok(link)

    def commit(self, link):
        self._send(FT_TXN_COMMIT, link)
        return self.expect_ok(link)

    def abort(self, link):
        self._send(FT_TXN_ABORT, link)
        return self.expect_ok(link)

    def detach(self, link, commit=False):
        self._send(FT_DETACH, link, b"", FLAG_DETACH_COMMIT if commit else 0)
        return self.expect_ok(link)

    def receive(self, count, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        old = self.sock.gettimeout()
        try:
            while len(self.deliveries) < count:
                if deadline is not None:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        raise TimeoutError("timed out waiting for deliveries")
                    self.sock.settimeout(remaining)
                self.read_frame()
        finally:
            self.sock.settimeout(old)
        out = self.deliveries[:count]
        del self.deliveries[:count]
        return out

    def receive_one(self, timeout=None):
        return self.receive(1, timeout)[0]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def stat_value(stat, name):
    return getattr(stat, name)


def execute(fn, *args, **kwargs):
    return fn(*args, **kwargs)
