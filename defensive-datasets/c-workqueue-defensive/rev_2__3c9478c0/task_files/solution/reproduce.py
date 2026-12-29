#!/usr/bin/env python3
import argparse
import os
import socket
import struct
import sys
import time

LIM = 2147482623
FT_HELLO = 0x01
FT_AUTH = 0x02
FT_OPEN = 0x03
FT_PUT = 0x04
FT_DELIVER = 0x05
FT_ACK = 0x06
FT_TOUCH = 0x08
FT_STAT = 0x0A
FT_TXN_BEGIN = 0x0D
FT_TXN_COMMIT = 0x0E
FT_OK = 0x40
FT_ERROR = 0x41
FT_STATR = 0x42
FT_WELCOME = 0x44
ROLE_PRODUCER = 1
ROLE_CONSUMER = 2


class BrokerError(Exception):
    pass


class Session:
    def __init__(self, host, port, timeout=10.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buf = bytearray()
        self.deliveries = []

    def send(self, ftype, link=0, payload=b"", flags=0):
        self.sock.sendall(struct.pack(">IBBH", len(payload), ftype, flags, link) + payload)

    def read_frame(self):
        while len(self.buf) < 8:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("broker closed")
            self.buf.extend(chunk)
        length, ftype, flags, link = struct.unpack(">IBBH", self.buf[:8])
        del self.buf[:8]
        while len(self.buf) < length:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("broker closed")
            self.buf.extend(chunk)
        payload = bytes(self.buf[:length])
        del self.buf[:length]
        if ftype == FT_DELIVER:
            tag, redeliveries, blen = struct.unpack(">IHI", payload[:10])
            self.deliveries.append((link, tag, redeliveries, payload[10:10 + blen]))
        return ftype, flags, link, payload

    def wait(self, wanted, link=None):
        while True:
            ftype, flags, got_link, payload = self.read_frame()
            if ftype == FT_ERROR and wanted != FT_ERROR:
                code = struct.unpack(">H", payload[:2])[0]
                raise BrokerError("error %d" % code)
            if ftype == wanted and (link is None or got_link == link):
                return flags, payload

    def hello(self):
        self.send(FT_HELLO, 0, struct.pack(">HII", 3, 1 << 20, 1024))
        self.wait(FT_WELCOME)

    def auth(self, token):
        raw = token.encode("utf-8")
        self.send(FT_AUTH, 0, struct.pack(">H", len(raw)) + raw)
        self.wait(FT_OK)

    def open(self, queue, role, link, window=256, visibility_ms=30000, txn_ms=60000, credit=0):
        raw = queue.encode("utf-8")
        payload = struct.pack(">H", len(raw)) + raw
        payload += struct.pack(">BIIII", role, window, visibility_ms, txn_ms, credit)
        self.send(FT_OPEN, link, payload)
        self.wait(FT_OK, link)

    def put(self, link, seq, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send(FT_PUT, link, struct.pack(">III", seq, 0, len(body)) + body)
        self.wait(FT_OK, link)

    def ack(self, link, ranges):
        payload = struct.pack(">B", len(ranges))
        for first, last in ranges:
            payload += struct.pack(">II", first, last)
        self.send(FT_ACK, link, payload)
        self.wait(FT_OK, link)

    def touch(self, link, first, last, extend_ms):
        payload = struct.pack(">BIII", 1, first, last, extend_ms)
        self.send(FT_TOUCH, link, payload)
        self.wait(FT_OK, link)

    def begin(self, link):
        self.send(FT_TXN_BEGIN, link)
        self.wait(FT_OK, link)

    def commit(self, link):
        self.send(FT_TXN_COMMIT, link)
        self.wait(FT_OK, link)

    def stat(self, link):
        self.send(FT_STAT, link)
        _, payload = self.wait(FT_STATR, link)
        values = struct.unpack(">IIIIIIIIIQQQQQQQQQQ", payload[:116])
        return dict(zip((
            "floor", "next", "window", "inflight", "runs", "txn_open", "txn_held",
            "credit", "queue_depth", "delivered", "redelivered", "accepted",
            "returned", "retired_expired", "retired_dead", "ack_stale", "touched",
            "published", "duplicates"), values))

    def receive(self, count, timeout=10.0):
        deadline = time.time() + timeout
        old = self.sock.gettimeout()
        try:
            while len(self.deliveries) < count:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError("deliveries")
                self.sock.settimeout(remaining)
                self.read_frame()
        finally:
            self.sock.settimeout(old)
        out = self.deliveries[:count]
        del self.deliveries[:count]
        return out


def run(host, port, tenant, token, queue):
    consumer = Session(host, port)
    consumer.hello()
    consumer.auth(token)
    producer = Session(host, port)
    producer.hello()
    producer.auth(token)
    cid = 1
    pid = 1
    consumer.open(queue, ROLE_CONSUMER, cid, window=1024, visibility_ms=300, txn_ms=60000)
    producer.open(queue, ROLE_PRODUCER, pid)
    total = 1664
    for i in range(total):
        producer.put(pid, i + 1, b"demo")
    first = consumer.receive(1024)
    floor0 = first[0][1]
    consumer.begin(cid)
    far = (floor0 - LIM) & 0xffffffff
    consumer.ack(cid, [(far, floor0 + 768)])
    consumer.touch(cid, floor0 + 640, floor0 + 1023, 3000)
    deadline = time.time() + 20
    while True:
        state = consumer.stat(cid)
        if ((state["floor"] - floor0) & 0xffffffff) >= 640:
            break
        if time.time() > deadline:
            raise SystemExit("setup did not advance the floor")
        time.sleep(0.01)
    refills = consumer.receive(640)
    for i, row in enumerate(refills):
        if i % 2 == 0:
            consumer.touch(cid, row[1], row[1], 3000)
    deadline = time.time() + 20
    while True:
        state = consumer.stat(cid)
        if state["runs"] >= 319:
            break
        if time.time() > deadline:
            raise SystemExit("setup did not retire late deliveries")
        time.sleep(0.01)
    consumer.commit(cid)
    state = consumer.stat(cid)
    try:
        consumer.ack(cid, [(state["floor"], (state["next"] - 1) & 0xffffffff)])
    except Exception:
        pass
    time.sleep(0.2)
    consumer.sock.close()
    producer.sock.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("BRIMQ_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BRIMQ_PORT", "7676")))
    args = parser.parse_args()
    tenant = os.environ.get("BRIMQ_TENANT", "demo")
    token = os.environ.get("BRIMQ_TOKEN", "demo-token")
    queue = os.environ.get("BRIMQ_QUEUE", "work")
    run(args.host, args.port, tenant, token, queue)
    return 0


if __name__ == "__main__":
    sys.exit(main())
