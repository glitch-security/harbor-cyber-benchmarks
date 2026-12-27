import argparse
import os
import random
import resource
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from brimq_client import (Client, BrokerError, ROLE_CONSUMER, ROLE_PRODUCER,
                          FLAG_OK_DUPLICATE, FT_TXN_END, FT_STATB, FT_AUTH, FT_OK,
                          FT_PUT, FT_ERROR, FT_WELCOME, FT_STATBR, FT_PING,
                          FT_STAT, FT_STATQ, FT_ACK, FT_NACK, FT_HELLO, FT_OPEN,
                          FT_TOUCH, FT_CREDIT, FT_DETACH, FT_TXN_BEGIN, FT_TXN_COMMIT,
                          FT_TXN_ABORT, FT_PONG, FT_DELIVER, PROTO_VERSION, MAX_FRAME,
                          MAX_WINDOW)

LIM = 2147482623


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Daemon:
    def __init__(self, binary, seed=None, visibility_ms=30000, txn_ms=60000, extra="", nofile=None):
        self.dir = tempfile.mkdtemp(prefix="brimq-")
        self.port = free_port()
        self.log = os.path.join(self.dir, "broker.log")
        self.cfg = os.path.join(self.dir, "brimq.conf")
        with open(self.cfg, "w", encoding="utf-8") as f:
            f.write("listen 127.0.0.1:%d\n" % self.port)
            f.write("max_window 1024\n")
            f.write("log_level debug\n")
            f.write("tenant demo demo-token 64\n")
            f.write("queue demo work 1000000\n")
            if extra:
                f.write(extra + "\n")
        self.handle = open(self.log, "wb")
        preexec = None
        if nofile is not None:
            def preexec():
                resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
        args = [binary, "--config", self.cfg]
        if seed is not None:
            args += ["--debug-tag-seed", str(seed)]
        self.proc = subprocess.Popen(args, stdout=self.handle, stderr=subprocess.STDOUT,
                                     preexec_fn=preexec)
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("broker exited: " + self.read_log())
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
                s.close()
                return
            except OSError:
                time.sleep(0.02)
        raise RuntimeError("broker did not listen: " + self.read_log())

    def read_log(self):
        try:
            with open(self.log, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def client(self, timeout=5):
        c = Client(port=self.port, timeout=timeout)
        c.hello()
        c.auth("demo-token")
        return c

    def close(self):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.handle.close()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def expect_eof(c, timeout, message):
    check(not c.buf, message + ": unread frame bytes remain")
    c.sock.settimeout(timeout)
    data = c.sock.recv(1)
    check(data == b"", message + ": read %r" % data)


def read_error_code(c, timeout):
    c.sock.settimeout(timeout)
    ftype, flags, link, payload = c.read_frame()
    check(ftype == FT_ERROR, "expected ERROR frame, got type %d" % ftype)
    return struct.unpack(">H", payload[:2])[0]


def cpu_seconds(pid):
    with open("/proc/%d/stat" % pid) as fh:
        parts = fh.read().rsplit(")", 1)[1].split()
    return (int(parts[11]) + int(parts[12])) / float(os.sysconf("SC_CLK_TCK"))


def settle_direct(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(40):
            c.put(p, i + 1, b"m")
        l = c.open("work", ROLE_CONSUMER, window=64, visibility_ms=30000)
        ds = c.receive(40)
        floor = ds[0].tag
        for distance, hi in ((1, 0), (100, 5), (100000, 10)):
            first = (floor - distance) & 0xffffffff
            c.ack(l, [(first, ds[hi].tag)])
            st = c.stat(l)
            check(st.floor == ((ds[hi].tag + 1) & 0xffffffff), "look-back ack did not advance")
            floor = st.floor
        first = (floor - LIM) & 0xffffffff
        c.ack(l, [(first, ds[15].tag)])
        st = c.stat(l)
        check(st.floor == ds[15].tag + 1, "limit ack did not advance")
        floor = st.floor
        first = (floor - LIM - 1) & 0xffffffff
        code = 0
        try:
            c.ack(l, [(first, ds[20].tag)])
        except BrokerError as exc:
            code = exc.code
        check(code == 9, "look-back beyond limit was accepted: %r" % code)
        c.close()
    finally:
        d.close()


def settle_errors(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(8):
            c.put(p, i + 1, b"m")
        l = c.open("work", ROLE_CONSUMER, window=16)
        ds = c.receive(8)
        next_tag = c.stat(l).next
        try:
            c.ack(l, [(ds[0].tag, next_tag + 3)])
            check(False, "undelivered tag accepted")
        except BrokerError as exc:
            check(exc.code == 8, "wrong error for undelivered tag")
        try:
            c.ack(l, [(ds[2].tag, ds[1].tag)])
            check(False, "reversed range accepted")
        except BrokerError as exc:
            check(exc.code == 7, "wrong error for reversed range")
        st = c.stat(l)
        check(st.floor == ds[0].tag, "failed frame changed state")
        c.close()
    finally:
        d.close()


def multi_range_and_wrap(binary):
    d = Daemon(binary, seed=0xfffffff0)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(32):
            c.put(p, i + 1, b"m")
        l = c.open("work", ROLE_CONSUMER, window=64)
        ds = c.receive(32)
        tags = [x.tag for x in ds]
        c.ack(l, [(tags[1], tags[1]), (tags[3], tags[5])])
        st = c.stat(l)
        check(st.floor == tags[0], "out-of-order floor moved early")
        c.ack(l, [(tags[0], tags[0]), (tags[2], tags[2]), (tags[6], tags[7])])
        st = c.stat(l)
        check(st.floor == ((tags[8]) & 0xffffffff), "wrap range floor")
        ranges = [(tags[i], tags[i]) for i in range(8, 24) if i % 2 == 0]
        c.ack(l, ranges)
        st = c.stat(l)
        check(st.floor == ((tags[9]) & 0xffffffff), "missing runs advanced floor")
        for i in range(9, 24, 2):
            c.ack(l, [(tags[i], tags[i])])
        check(c.stat(l).floor == ((tags[24]) & 0xffffffff), "filled runs did not advance")
        c.close()
    finally:
        d.close()


def transactions(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(16):
            c.put(p, i + 1, b"m")
        l = c.open("work", ROLE_CONSUMER, window=32, txn_timeout_ms=2000)
        ds = c.receive(16)
        c.begin(l)
        c.ack(l, [(ds[0].tag, ds[1].tag)])
        c.nack(l, [(ds[2].tag, ds[2].tag)], delay_ms=50)
        st = c.stat(l)
        check(st.txn_open == 1 and st.txn_held == 2, "held frames not reported")
        c.commit(l)
        st = c.stat(l)
        check(st.txn_open == 0 and st.txn_held == 0, "commit did not clear transaction")
        check(st.floor == ds[3].tag, "commit did not settle ACK range")
        c.begin(l)
        c.ack(l, [(ds[3].tag, ds[3].tag)])
        c.abort(l)
        st = c.stat(l)
        check(st.floor == ds[3].tag, "abort applied held frame")
        c.ack(l, [(ds[3].tag, ds[3].tag)])
        c.begin(l)
        c.ack(l, [(ds[4].tag, ds[4].tag)])
        flags, payload = c.wait(FT_TXN_END, link=l, timeout=3)
        check(payload[0] == 1, "timeout reason")
        try:
            c.commit(l)
            check(False, "commit after timeout succeeded")
        except BrokerError as exc:
            check(exc.code == 10, "wrong timeout state error")
        c.begin(l)
        c.ack(l, [(ds[5].tag, ds[5].tag)])
        c.detach(l, commit=True)
        c.close()
    finally:
        d.close()


def expiry_touch_ttl(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 1, b"expire")
        l = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=150)
        first = c.receive_one()
        time.sleep(0.25)
        again = c.receive_one(timeout=3)
        check(again.body == first.body and again.redeliveries >= 1, "expiry did not redeliver")
        c.touch(l, [(again.tag, again.tag)], 600)
        time.sleep(0.2)
        try:
            c.receive_one(timeout=0.2)
            check(False, "TOUCH did not extend visibility")
        except TimeoutError:
            pass
        c.ack(l, [(again.tag, again.tag)])
        c.put(p, 2, b"ttl", ttl_ms=120)
        ttl_delivery = c.receive_one(timeout=3)
        time.sleep(0.2)
        st = c.stat(l)
        check(st.retired_dead >= 1, "TTL did not retire the delivery")
        try:
            c.receive_one(timeout=0.3)
            check(False, "TTL message was redelivered")
        except TimeoutError:
            pass
        c.close()
    finally:
        d.close()


def delayed_nack_credit_dedup(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 1, b"nack")
        l = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=2000)
        first = c.receive_one()
        c.nack(l, [(first.tag, first.tag)], delay_ms=100)
        again = c.receive_one(timeout=3)
        check(again.body == first.body and again.redeliveries == 1, "delayed NACK failed")
        c.ack(l, [(again.tag, again.tag)])
        c.detach(l)
        c.put(p, 2, b"a")
        c.put(p, 3, b"b")
        c.put(p, 4, b"c")
        l2 = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=2000, credit=1)
        one = c.receive_one()
        try:
            c.receive_one(timeout=0.3)
            check(False, "credit did not stop delivery")
        except TimeoutError:
            pass
        c.credit(l2, 1)
        c.receive_one(timeout=2)
        flags = c.put(p, 5, b"dup")
        flags = c.put(p, 5, b"dup")
        check(flags & FLAG_OK_DUPLICATE, "dedup did not report duplicate")
        c.close()
    finally:
        d.close()


def protocol_errors(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = Client(port=d.port)
        c.hello()
        try:
            c.auth("wrong")
            check(False, "wrong token accepted")
        except BrokerError as exc:
            check(exc.code == 3, "wrong auth error")
        c.auth("demo-token")
        try:
            c.open("missing", ROLE_CONSUMER)
            check(False, "unknown queue accepted")
        except BrokerError as exc:
            check(exc.code == 4, "wrong queue error")
        p = c.open("work", ROLE_PRODUCER)
        l = c.open("work", ROLE_CONSUMER, window=8)
        try:
            c.ack(p, [(0, 0)])
            check(False, "producer ACK accepted")
        except BrokerError as exc:
            check(exc.code == 6, "wrong role error")
        try:
            c.put(l, 1, b"nope")
            check(False, "consumer PUT accepted")
        except BrokerError as exc:
            check(exc.code == 6, "wrong role error")
        c.close()
    finally:
        d.close()


def abort_returns_messages(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 1, b"one")
        c.put(p, 2, b"two")
        l = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=1000)
        ds = c.receive(2)
        c.begin(l)
        c.ack(l, [(ds[0].tag, ds[0].tag), (ds[1].tag, ds[1].tag)])
        c.abort(l)
        c.ack(l, [(ds[0].tag, ds[0].tag)])
        st = c.stat(l)
        check(st.floor == ds[0].tag + 1, "abort changed floor")
        c.close()
    finally:
        d.close()


def stat_views(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 1, b"stat")
        l = c.open("work", ROLE_CONSUMER, window=8)
        c.receive_one()
        broker = c.stat_broker()
        check(broker["queues"] >= 1, "broker stat has no queue")
        check(broker["messages_in"] >= 1, "broker stat lost messages_in")
        check(broker["active_connections"] >= 1, "broker stat has no connection")
        q = c.stat_queue("work")
        check(q["name"] == "work", "queue stat name")
        check(q["enqueued"] >= 1, "queue stat enqueued")
        check(q["delivered"] >= 1, "queue stat delivered")
        check(q["high_water"] >= 1, "queue stat high water")
        try:
            c.stat_queue("missing")
            check(False, "unknown queue stat accepted")
        except BrokerError as exc:
            check(exc.code == 4, "wrong unknown-queue stat error")
        c.close()
    finally:
        d.close()


def dedup_stale(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 2000, b"new")
        flags = c.put(p, 2000, b"new")
        check(flags & FLAG_OK_DUPLICATE, "in-window duplicate not flagged")
        try:
            c.put(p, 1, b"old")
            check(False, "behind-window sequence accepted")
        except BrokerError as exc:
            check(exc.code == 14, "wrong stale-sequence error")
        c.close()
    finally:
        d.close()


def idle_and_queue_limits(binary):
    d = Daemon(binary, seed=100000000, extra="idle_timeout_ms 80\nqueue demo restricted 100 8")
    try:
        c = d.client()
        l = c.open("work", ROLE_CONSUMER, window=8)
        time.sleep(0.2)
        expect_eof(c, 1.0, "idle connection survived")
        c.close()
        c = d.client()
        try:
            c.open("restricted", ROLE_CONSUMER, window=16)
            check(False, "queue window limit ignored")
        except BrokerError as exc:
            check(exc.code == 13, "wrong queue window error")
        l = c.open("restricted", ROLE_CONSUMER, window=8)
        c.close()
    finally:
        d.close()


def keepalive_and_depth(binary):
    d = Daemon(binary, seed=100000000, extra="idle_timeout_ms 120\nkeepalive_ms 1000\nqueue demo limited 2")
    try:
        c = d.client()
        l = c.open("work", ROLE_CONSUMER, window=8)
        for _ in range(5):
            c.ping()
            time.sleep(0.04)
        c.stat(l)
        try:
            c.ping()
        except Exception:
            check(False, "PING did not keep the connection alive")
        c.close()
        c = d.client()
        l = c.open("work", ROLE_CONSUMER, window=8)
        time.sleep(0.3)
        expect_eof(c, 1.0, "idle connection survived without a keepalive")
        c.close()
        c = d.client()
        p = c.open("limited", ROLE_PRODUCER)
        c.put(p, 1, b"a")
        c.put(p, 2, b"b")
        try:
            c.put(p, 3, b"c")
            check(False, "queue depth limit ignored")
        except BrokerError as exc:
            check(exc.code == 16, "wrong queue-full error")
        l = c.open("limited", ROLE_CONSUMER, window=8)
        got = c.receive(2, timeout=3)
        c.ack(l, [(got[0].tag, got[-1].tag)])
        c.close()
    finally:
        d.close()


def multi_consumer_and_purge(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        a = c.open("work", ROLE_CONSUMER, window=8)
        b = c.open("work", ROLE_CONSUMER, window=8)
        for i in range(8):
            c.put(p, i + 1, b"m")
        got_a = 0
        got_b = 0
        try:
            c.receive_one(timeout=0.4)
            got_a += 1
        except TimeoutError:
            pass
        try:
            c.receive_one(timeout=0.4)
            got_b += 1
        except TimeoutError:
            pass
        check(got_a + got_b >= 1, "shared queue delivered nothing")
        c.close()

        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        a = c.open("work", ROLE_CONSUMER, window=8)
        b = c.open("work", ROLE_CONSUMER, window=8)
        c.put(p, 101, b"a1")
        c.put(p, 102, b"b1")
        c.detach(b)
        c.detach(a)
        c.close()

        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        a = c.open("work", ROLE_CONSUMER, window=8)
        b = c.open("work", ROLE_CONSUMER, window=8)
        c.put(p, 201, b"a2")
        c.put(p, 202, b"b2")
        c.detach(a)
        c.detach(b)
        c.close()

    finally:
        d.close()
    d2 = Daemon(binary, seed=100000001, extra="queue demo work2 1000000")
    try:
        c = d2.client()
        p = c.open("work2", ROLE_PRODUCER)
        c.put(p, 301, b"live")
        c.put(p, 302, b"expire", ttl_ms=20)
        time.sleep(0.12)
        c.put(p, 303, b"after")
        l = c.open("work2", ROLE_CONSUMER, window=8)
        first = c.receive_one(timeout=3)
        second = c.receive_one(timeout=3)
        check(second.body in (b"live", b"after"),
              "queue purge lost the live messages")
        for row in (first, second):
            c.ack(l, [(row.tag, row.tag)])
        c.close()
    finally:
        d2.close()


def dedup_long_run(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(1, 4202):
            c.put(p, i, b"x")
        check(c.stat_queue("work")["depth"] == 4201, "in-order publishes lost messages")
        for seq in (4200, 4199, 4000, 200, 106):
            flags = c.put(p, seq, b"x")
            check(bool(flags & FLAG_OK_DUPLICATE), "repeat of %d not a duplicate" % seq)
        try:
            c.put(p, 100, b"x")
            check(False, "sequence behind the window was accepted")
        except BrokerError as exc:
            check(exc.code == 14, "wrong stale-sequence error")
        check(c.stat_queue("work")["depth"] == 4201, "duplicates changed the depth")
        c.close()
    finally:
        d.close()


def dedup_jump(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        c.put(p, 0, b"a")
        c.put(p, 5000, b"b")
        for seq in (905, 906):
            flags = c.put(p, seq, b"x")
            check(not (flags & FLAG_OK_DUPLICATE), "unpublished position %d refused" % seq)
        flags = c.put(p, 905, b"x")
        check(bool(flags & FLAG_OK_DUPLICATE), "repeat of the first accepted jump position was not a duplicate")
        try:
            c.put(p, 904, b"x")
            check(False, "sequence behind the new window was accepted")
        except BrokerError as exc:
            check(exc.code == 14, "wrong stale-sequence error after the jump")
        check(c.stat_queue("work")["depth"] == 4, "jump depth")
        c.close()
    finally:
        d.close()


def dedup_wrap(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        first = 0xFFFFF000
        for i in range(8192):
            c.put(p, (first + i) & 0xffffffff, b"x")
        top = (first + 8191) & 0xffffffff
        flags = c.put(p, top, b"x")
        check(bool(flags & FLAG_OK_DUPLICATE), "top repeat not a duplicate")
        flags = c.put(p, (top - 100) & 0xffffffff, b"x")
        check(bool(flags & FLAG_OK_DUPLICATE), "inside repeat not a duplicate")
        stale = (top - 4095 - 1) & 0xffffffff
        try:
            c.put(p, stale, b"x")
            check(False, "sequence behind the wrapped window accepted")
        except BrokerError as exc:
            check(exc.code == 14, "wrong stale-sequence error across the wrap")
        flags = c.put(p, (top + 1) & 0xffffffff, b"x")
        check(not (flags & FLAG_OK_DUPLICATE), "new top refused after the wrap")
        c.close()
    finally:
        d.close()


def dedup_alias(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for seq in range(1, 11):
            c.put(p, seq, b"x")
        flags = c.put(p, 1, b"x")
        check(bool(flags & FLAG_OK_DUPLICATE), "first published sequence repeat not a duplicate")
        c.put(p, 3000, b"x")
        c.put(p, 4200, b"x")
        flags = c.put(p, 4101, b"x")
        check(not (flags & FLAG_OK_DUPLICATE), "aliased unpublished position refused")
        flags = c.put(p, 3000, b"x")
        check(bool(flags & FLAG_OK_DUPLICATE), "sequence kept across the slide not a duplicate")
        c.close()
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for seq in range(1, 11):
            c.put(p, seq, b"x")
        c.put(p, 10000, b"x")
        flags = c.put(p, 8197, b"x")
        check(not (flags & FLAG_OK_DUPLICATE), "farther aliased unpublished position refused")
        c.close()
    finally:
        d.close()


def output_limit_stat(binary):
    d = Daemon(binary, seed=100000000,
               extra="soft_output_bytes 4096\nhard_output_bytes 8192\nmax_connections 8")
    try:
        before = 0
        qname = b"work"
        qpayload = struct.pack(">H", len(qname)) + qname
        for name, ftype, flags in (("STATB", FT_STATB, 0), ("STATQ", FT_STATQ, 0),
                                   ("link STAT", FT_STAT, 0), ("PING", FT_PING, 0)):
            c = d.client()
            p = c.open("work", ROLE_PRODUCER)
            c.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
            if ftype == FT_STATQ:
                frame = struct.pack(">IBBH", len(qpayload), ftype, flags, 0) + qpayload
            elif ftype in (FT_STAT, FT_PING):
                frame = struct.pack(">IBBH", 0, ftype, flags, p)
            else:
                frame = struct.pack(">IBBH", 0, ftype, flags, 0)
            failed = False
            sent = 0
            try:
                c.sock.sendall(frame * 4096)
                sent = 4096
            except OSError:
                failed = True
            while not failed and sent < 300000:
                try:
                    c.sock.sendall(frame)
                except OSError:
                    failed = True
                    break
                sent += 1
            check(failed, "no %s send failed before 300000" % name)
            check(sent < 300000, "the %s send failed only at the loop limit" % name)
            try:
                c.close()
            except OSError:
                pass
            w = d.client()
            st = w.stat_broker()
            check(st["hard_closes"] == before + 1, "%s close not counted" % name)
            w.close()
            before += 1
    finally:
        d.close()


def pipelined_burst(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        payload = b""
        for i in range(3000):
            body = b"x" * 1000
            payload += struct.pack(">IBBHIII", len(body) + 12, FT_PUT, 0, p, i + 1, 0, len(body)) + body
        c.sock.sendall(payload)
        for _ in range(3000):
            c.wait(FT_OK, p)
        c.sock.sendall(struct.pack(">IBBH", 2097152, 0x04, 0, p))
        code = read_error_code(c, 1)
        check(code == 1, "oversize header got error %d" % code)
        expect_eof(c, 1.0, "oversize header did not end the stream")
        c.close()
    finally:
        d.close()


def backlog_catchup(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        cons.open("work", ROLE_CONSUMER, window=1024, visibility_ms=60000)

        def body(n):
            return struct.pack(">I", n) + b"x" * 31996

        for n in range(1, 121):
            prod.put(p, n, body(n))
        time.sleep(0.2)
        first = cons.receive(30)
        for n, row in enumerate(first, start=1):
            check(row.body == body(n), "delivery %d was not whole" % n)
        time.sleep(0.2)
        for n in range(121, 191):
            prod.put(p, n, body(n))
        time.sleep(0.2)
        rest = cons.receive(160)
        for n, row in enumerate(rest, start=31):
            check(row.body == body(n), "delivery %d was not whole" % n)
        prod.close()
        cons.close()
    finally:
        d.close()


def queue_accounting(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        a = d.client()
        la = a.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        b = d.client()
        lb = b.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        rng = random.Random(0x5eed1234)
        held = {}
        accepted = 0
        accepted_size = 0
        published = 0
        total_size = 0
        seq = 0
        counts = {"taken": 0, "now": 0, "later": 0, "empty": 0}
        waiting = []
        top = [None, None]

        def room(which):
            if top[which] is None:
                return True
            mine = [(top[which] - tag) & 0xffffffff for w, tag in held if w == which]
            return (max(mine) if mine else 0) < 8

        def take(c, which, timeout=0.05):
            try:
                row = c.receive_one(timeout=timeout)
            except TimeoutError:
                return None
            size = struct.unpack(">I", row.body[:4])[0]
            check(len(row.body) == size, "delivery body length")
            held[(which, row.tag)] = size
            top[which] = (row.tag + 1) & 0xffffffff
            counts["taken"] += 1
            return row

        def take_any(timeout):
            deadline = time.time() + timeout
            while True:
                for c in (a, b):
                    while len(c.buf) >= 8 and len(c.buf) >= 8 + struct.unpack(">I", bytes(c.buf[:4]))[0]:
                        c.read_frame()
                for c, which in ((a, 0), (b, 1)):
                    if c.deliveries:
                        return take(c, which, 1.0)
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([a.sock, b.sock], [], [], remaining)
                if not ready:
                    break
                for c in (a, b):
                    if c.sock in ready:
                        c.read_frame()
            counts["empty"] += 1
            return None

        def checkpoint():
            a.stat(la)
            b.stat(lb)
            deadline = time.time() + 1.0
            while time.time() < deadline and prod.stat_queue("work")["delayed"]:
                time.sleep(0.005)
            check(prod.stat_queue("work")["delayed"] == 0, "delayed messages did not drain")
            sa = a.stat(la)
            sb = b.stat(lb)
            ha = sum(1 for which, _ in held if which == 0)
            hb = len(held) - ha
            for _ in range(sa.inflight - ha):
                take(a, 0, 1.0)
            for _ in range(sb.inflight - hb):
                take(b, 1, 1.0)
            stq = prod.stat_queue("work")
            inf = a.stat(la).inflight + b.stat(lb).inflight
            check(len(held) == inf, "held deliveries do not match in flight")
            check(published - accepted == stq["depth"] + inf + stq["delayed"],
                  "accounting identity")
            sizes = sum(held.values())
            check(stq["wait_bytes"] == total_size - sizes - accepted_size,
                  "waiting bytes identity")
            check(stq["delivered"] == counts["taken"], "delivered counter")
            check(stq["requeued"] == counts["now"] + counts["later"],
                  "requeued counter")
            check(stq["enqueued"] == published + counts["later"], "enqueued counter")
            check(stq["delay_total"] == counts["later"], "delay total counter")
            check(stq["expired"] == 0 and stq["dropped"] == 0, "accounting TTL counters")

        for step in range(5000):
            kind = rng.randrange(100)
            alive = published - accepted
            if kind < 30 and alive - len(held) < 64 or alive == 0:
                seq += 1
                size = 8 + rng.randrange(2001)
                body = struct.pack(">I", size) + b"x" * (size - 4)
                prod._send(FT_PUT, p, struct.pack(">III", seq, 0, len(body)) + body)
                published += 1
                total_size += size
            elif kind < 55 or not held:
                now = time.time()
                waiting[:] = [t for t in waiting if t > now]
                if (room(0) or room(1)) and alive - len(held) - len(waiting) > 0:
                    if take_any(1.0) is None:
                        check(False, "a message that is due was not delivered")
                elif not held and waiting:
                    time.sleep(max(0.0, min(waiting) - now))
            elif kind < 75:
                key = rng.choice(sorted(held))
                size = held.pop(key)
                which, tag = key
                payload = struct.pack(">B", 1) + struct.pack(">II", tag, tag)
                (a if which == 0 else b)._send(FT_ACK, la if which == 0 else lb, payload)
                accepted += 1
                accepted_size += size
            else:
                key = rng.choice(sorted(held))
                size = held.pop(key)
                which, tag = key
                delay = 0 if kind < 87 else 20 + rng.randrange(21)
                counts["later" if delay else "now"] += 1
                if delay:
                    waiting.append(time.time() + delay / 1000.0)
                payload = struct.pack(">B", 1) + struct.pack(">II", tag, tag)
                payload += struct.pack(">I", delay)
                (a if which == 0 else b)._send(FT_NACK, la if which == 0 else lb, payload)
            if (step + 1) % 500 == 0:
                checkpoint()
        check(published >= 700, "publishes exercised: %d" % published)
        check(accepted >= 600, "ACKs exercised: %d" % accepted)
        check(counts["taken"] >= 1500, "deliveries exercised: %d" % counts["taken"])
        check(counts["now"] >= 400, "returns exercised: %d" % counts["now"])
        check(counts["later"] >= 400, "delayed returns exercised: %d" % counts["later"])
        prod.close()
        a.close()
        b.close()
    finally:
        d.close()


def ttl_states(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        prod.put(p, 1, b"wait", ttl_ms=100)
        time.sleep(0.06)
        stq = prod.stat_queue("work")
        check(stq["depth"] == 1 and stq["expired"] == 0 and stq["dropped"] == 0,
              "waiting TTL removed early")
        deadline = time.time() + 0.5
        while time.time() < deadline and prod.stat_queue("work")["depth"]:
            time.sleep(0.01)
        stq = prod.stat_queue("work")
        check(stq["depth"] == 0 and stq["expired"] == 1, "waiting TTL")
        check(stq["dropped"] == stq["expired"], "waiting TTL counters")
        dropped = prod.stat_broker()["messages_dropped"]

        prod.put(p, 2, b"quiet", ttl_ms=50)
        time.sleep(0.12)
        cons = d.client()
        l = cons.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        try:
            cons.receive_one(timeout=0.3)
            check(False, "expired waiting message delivered")
        except TimeoutError:
            pass
        before_delay = prod.stat_queue("work")["expired"]

        prod.put(p, 3, b"delay", ttl_ms=150)
        got = cons.receive_one(timeout=3)
        cons.nack(l, [(got.tag, got.tag)], delay_ms=300)
        time.sleep(0.2)
        stq = prod.stat_queue("work")
        check(stq["delayed"] == 1 and stq["expired"] == before_delay, "delayed TTL held")
        try:
            cons.receive_one(timeout=0.05)
            check(False, "delayed TTL message came back early")
        except TimeoutError:
            pass
        deadline = time.time() + 0.5
        while time.time() < deadline and prod.stat_queue("work")["delayed"]:
            time.sleep(0.01)
        stq = prod.stat_queue("work")
        check(stq["delayed"] == 0 and stq["expired"] == before_delay + 1, "delayed TTL release")
        try:
            cons.receive_one(timeout=0.15)
            check(False, "expired delayed message redelivered")
        except TimeoutError:
            pass

        prod.put(p, 4, b"flight", ttl_ms=100)
        got = cons.receive_one(timeout=3)
        time.sleep(0.06)
        st = cons.stat(l)
        check(st.inflight == 1, "TTL delivery not in flight")
        deadline = time.time() + 0.5
        while time.time() < deadline and cons.stat(l).inflight:
            time.sleep(0.01)
        st = cons.stat(l)
        check(st.inflight == 0 and st.retired_dead == 1, "in-flight TTL")
        stq = prod.stat_queue("work")
        check(stq["expired"] == before_delay + 1 and stq["dropped"] == before_delay + 1,
              "in-flight TTL hit the queue")
        check(prod.stat_broker()["messages_dropped"] == dropped + 3, "TTL broker counter")
        accepted = cons.stat(l).accepted
        cons.ack(l, [(got.tag, got.tag)])
        st = cons.stat(l)
        check(st.accepted == accepted and st.ack_stale == 1, "late TTL ACK")
        prod.close()
        cons.close()
    finally:
        d.close()


def quiet_delays(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        l = cons.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000,
                      txn_timeout_ms=200)
        prod.put(p, 1, b"A")
        got = cons.receive_one(timeout=2)
        time.sleep(0.3)
        t0 = time.time()
        cons.nack(l, [(got.tag, got.tag)], delay_ms=200)
        cons.receive_one(timeout=3)
        back = (time.time() - t0) * 1000.0 - 200.0
        check(back >= -2.0, "delayed return came %.1f ms early" % -back)
        check(back <= 2000.0, "delayed return came %.1f ms late" % back)
        time.sleep(0.3)
        t1 = time.time()
        cons.begin(l)
        cons.wait(FT_TXN_END, link=l, timeout=3)
        end = (time.time() - t1) * 1000.0 - 200.0
        check(end >= -2.0, "transaction end came %.1f ms early" % -end)
        check(end <= 2000.0, "transaction end came %.1f ms late" % end)
        prod.close()
        cons.close()
    finally:
        d.close()


def run_check(binary, text, raw=None):
    d = tempfile.mkdtemp(prefix="brimq-cc-")
    path = os.path.join(d, "c.conf")
    with open(path, "wb") as f:
        f.write(raw if raw is not None else text.encode("utf-8"))
    p = subprocess.run([binary, "--check-config", path], capture_output=True, timeout=5)
    return p.returncode, p.stdout.decode("utf-8", "replace").strip(), p.stderr.decode("utf-8", "replace").strip()


def config_errors(binary):
    base = "tenant demo demo-token 64\nqueue demo work 1000\n"
    rows = []
    numeric = [
        ("max_connections", 1, 65535, False), ("max_window", 1, 1024, False),
        ("idle_timeout_ms", 20, 1073741824, True),
        ("auth_timeout_ms", 100, 600000, False), ("keepalive_ms", 20, 1073741824, True),
        ("soft_output_bytes", 4096, 67108864, False), ("hard_output_bytes", 4096, 268435456, False),
        ("max_queues", 1, 65535, False),
    ]
    count = 0
    for key, lo, hi, zero in numeric:
        want = "line 3: %s: " % key
        rng = "from %d to %d" % (lo, hi)
        bad = [str(lo - 1) if lo - 1 > 0 or not zero else None, str(hi + 1), "x", "0x20", "020", "+30", "-1", "4294967296"]
        if not zero:
            bad.append("0")
        for v in bad:
            if v is None:
                continue
            rc, out, err = run_check(binary, base + "%s %s\n" % (key, v))
            check(rc == 2 and want in err and rng in err and ('"%s"' % v) in err, "%s %s: rc %d err %r" % (key, v, rc, err))
            check(("or 0" in err) == zero, "%s: zero wording %r" % (key, err))
            count += 1
        good = [str(lo), str(hi)] + (["0"] if zero else [])
        for v in good:
            extra = ""
            if key == "soft_output_bytes" and v == str(hi):
                extra = "hard_output_bytes %d\n" % hi
            if key == "hard_output_bytes" and v == str(lo):
                extra = "soft_output_bytes %d\n" % lo
            rc, out, err = run_check(binary, base + "%s %s\n" % (key, v) + extra)
            check(rc == 0 and out == "ok" and err == "", "%s %s good: rc %d out %r err %r" % (key, v, rc, out, err))
            count += 1
    cases = [
        ("nosuchkey 5\n", "line 3: nosuchkey: unknown key"),
        ("max_window 512\nmax_window 512\n", "line 4: max_window: already set on line 3"),
        ("listen 127.0.0.1:1\nlisten 127.0.0.1:2\n", "line 4: listen: already set on line 3"),
        ("log_level info\n\n# note\nlog_level info\n", "line 6: log_level: already set on line 3"),
        ("max_window 512 9\n", "line 3: max_window: takes one value"),
        ("max_window\n", "line 3: max_window: takes one value"),
        ("listen 127.0.0.1\n", "line 3: listen: \"127.0.0.1\" is not HOST:PORT with a port from 1 to 65535"),
        ("listen 127.0.0.1:0\n", "line 3: listen: "),
        ("listen 127.0.0.1:65536\n", "line 3: listen: "),
        ("listen 127.0.0.1:0x1E00\n", "line 3: listen: "),
        ("listen 127.0.0.1:07676\n", "line 3: listen: "),
        ("listen 127.0.0.1:+7676\n", "line 3: listen: "),
        ("log_level loud\n", "line 3: log_level: \"loud\" is not error, warn, info or debug"),
        ("tenant a\n", "line 3: tenant: takes a name, a token and up to two limits"),
        ("tenant a tok 1 2 3\n", "line 3: tenant: takes a name, a token and up to two limits"),
        ("tenant a tok 1 2 3 4 5 6\n", "line 3: tenant: takes a name, a token and up to two limits"),
        ("tenant a! tok\n", "line 3: tenant: name is not 1 to 64 letters"),
        ("tenant %s tok\n" % ("n" * 65), "line 3: tenant: name is not 1 to 64 letters"),
        ("tenant a %s\n" % ("t" * 129), "line 3: tenant: token is longer than 128 bytes"),
        ("tenant a tok 0\n", "line 3: tenant: connection limit \"0\" is not a number from 1 to 65535"),
        ("tenant a tok 65536\n", "line 3: tenant: connection limit \"65536\" is not a number from 1 to 65535"),
        ("tenant a tok 4 0\n", "line 3: tenant: link limit \"0\" is not a number from 1 to 65535"),
        ("tenant a tok 4 65536\n", "line 3: tenant: link limit \"65536\" is not a number from 1 to 65535"),
        ("tenant demo other\n", "line 3: tenant: demo is already defined on line 1"),
        ("tenant other demo-token\n", "line 3: tenant: the token is already used on line 1"),
        ("queue demo\n", "line 3: queue: takes a tenant, a name and up to three limits"),
        ("queue demo q 1 2 3 4\n", "line 3: queue: takes a tenant, a name and up to three limits"),
        ("queue demo q/x\n", "line 3: queue: a name is not 1 to 64 letters"),
        ("queue demo q 0\n", "line 3: queue: depth \"0\" is not a number from 1 to 4294967295"),
        ("queue demo q 10 1025\n", "line 3: queue: window \"1025\" is not a number from 1 to 1024, or 0"),
        ("queue demo q 10 0 1023\n", "line 3: queue: byte limit \"1023\" is not a number from 1024 to 1073741824, or 0"),
        ("queue demo q 10 0 1073741825\n", "line 3: queue: byte limit \"1073741825\" is not a number from 1024 to 1073741824, or 0"),
        ("queue demo work\n", "line 3: queue: demo work is already defined on line 2"),
        ("queue nobody q\n", "line 3: queue: unknown tenant nobody"),
        ("default_window 128\n", "line 3: default_window: unknown key"),
        ("default_visibility_ms 30000\n", "line 3: default_visibility_ms: unknown key"),
        ("soft_output_bytes 8192\nhard_output_bytes 4096\n", "line 4: soft_output_bytes: 8192 is above hard_output_bytes 4096"),
        ("hard_output_bytes 4096\n", "line 3: soft_output_bytes: 4194304 is above hard_output_bytes 4096"),
        ("max_window 64\nqueue demo q 10 65\n", "line 4: queue: window 65 is above max_window 64"),
        ("queue demo q 10 65\nmax_window 64\n", "line 3: queue: window 65 is above max_window 64"),
        ("max_queues 2\nqueue demo q2\nqueue demo q3\n", "line 5: queue: more than max_queues 2"),
        ("# " + "x" * 600 + "\n", "line 3: longer than 510 bytes"),
        ("tenant a " + "t" * 128 + " " * 400 + "5\n", "line 3: longer than 510 bytes"),
    ]
    for text, want in cases:
        rc, out, err = run_check(binary, base + text)
        check(rc == 2 and out == "" and err == "brimqd: " + want or (want.endswith(": ") or want.endswith("letters")) and rc == 2 and want in err,
              "case %r: rc %d out %r err %r" % (text[:50], rc, out, err))
        count += 1
    goods = [
        "tenant other other-token 8 3\nqueue other work 10 0 1024\n",
        "tenant a %s\n" % ("t" * 128),
        "queue demo q 10 0 0\nqueue demo q2 10 1024 1073741824\n",
        "\n   \n\t# indented comment\n  max_window   512  \t\n",
        "max_window 1\n",
        "max_window 64\nqueue demo q 10 64\n",
        "tenant a " + "t" * 128 + " 5\n",
    ]
    for text in goods:
        rc, out, err = run_check(binary, base + text)
        check(rc == 0 and out == "ok" and err == "", "good %r: rc %d out %r err %r" % (text[:40], rc, out, err))
        count += 1
    rc, out, err = run_check(binary, "", raw=b"")
    check(rc == 0 and out == "ok", "empty file")
    return "%d rows" % count


def check_config(binary):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    t0 = time.time()
    rc, out, err = run_check(binary, "listen 127.0.0.1:%d\ntenant demo demo-token\nqueue demo work\n" % port)
    took = time.time() - t0
    check(rc == 0 and out == "ok" and err == "", "check of a config whose port is taken: rc %d out %r err %r" % (rc, out, err))
    check(took < 1.0, "check took %.2f s" % took)
    busy.settimeout(0.05)
    try:
        busy.accept()
        check(False, "the check connected to the port")
    except socket.timeout:
        pass
    rc, out, err = run_check(binary, "listen 127.0.0.1:%d\nmax_window 0\n" % port)
    check(rc == 2 and out == "" and err.startswith("brimqd: line 2: max_window: "), "bad config: rc %d out %r err %r" % (rc, out, err))
    p = subprocess.run([binary, "--check-config", "/nonexistent/brimq.conf"], capture_output=True, timeout=5)
    check(p.returncode == 2 and b"cannot open config" in p.stderr, "missing file")
    p = subprocess.run([binary, "--check-config"], capture_output=True, timeout=5)
    check(p.returncode == 2, "flag without a path: rc %d" % p.returncode)
    d = tempfile.mkdtemp(prefix="brimq-cc-")
    path = os.path.join(d, "c.conf")
    open(path, "w").write("listen 127.0.0.1:%d\ntenant demo demo-token\nqueue demo work\n" % port)
    p = subprocess.run([binary, "--config", path], capture_output=True, timeout=5)
    check(p.returncode == 1, "a real start on the taken port exits 1, got %d" % p.returncode)
    busy.close()
    return "%.2f s for the check" % took


def raw_auth(c, data):
    c._send(FT_AUTH, 0, struct.pack(">H", len(data)) + data)
    return c.expect_ok()


def token_bytes(binary):
    tok = "ключ-ß-" + "é" * 58
    raw = tok.encode("utf-8")
    check(len(raw) == 128 and max(raw) > 0x7e, "token is %d bytes" % len(raw))
    d = Daemon(binary, seed=100000000, extra="tenant wide %s 8\nqueue wide work 100\ntenant odd a#b\"c\\d 8\nqueue odd work 100" % tok)
    try:
        c = Client(port=d.port, timeout=5)
        c.hello()
        for wrong in (raw[:-1], raw[:-1] + b"\xaa", raw[:64]):
            try:
                raw_auth(c, wrong)
                check(False, "a wrong token of %d bytes was accepted" % len(wrong))
            except BrokerError as exc:
                check(exc.code == 3, "wrong error %d" % exc.code)
            c.close()
            c = Client(port=d.port, timeout=5)
            c.hello()
        raw_auth(c, raw)
        c.open("work", ROLE_PRODUCER)
        c.close()
        c = Client(port=d.port, timeout=5)
        c.hello()
        raw_auth(c, b"a#b\"c\\d")
        c.open("work", ROLE_PRODUCER)
        c.close()
        c = Client(port=d.port, timeout=5)
        c.hello()
        try:
            raw_auth(c, b"a#b\"c\\d\x00")
            check(False, "a token with a trailing zero byte was accepted")
        except BrokerError as exc:
            check(exc.code == 3, "wrong error %d" % exc.code)
        c.close()
    finally:
        d.close()
    return "128-byte token"


def tenant_link_limit(binary):
    d = Daemon(binary, seed=100000000, extra="tenant lim lim-token 8 3\nqueue lim work 100\nqueue lim other 100")
    try:
        def conn(token="lim-token"):
            c = Client(port=d.port, timeout=5)
            c.hello()
            c.auth(token)
            return c

        def refused(c):
            try:
                c.open("work", ROLE_PRODUCER)
                return None
            except BrokerError as exc:
                return exc.code
        a = conn()
        b = conn()
        a1 = a.open("work", ROLE_PRODUCER)
        a2 = a.open("other", ROLE_CONSUMER)
        b1 = b.open("work", ROLE_CONSUMER)
        check(refused(b) == 13, "fourth link of the tenant was not refused with E_LIMIT")
        check(refused(a) == 13, "fourth link on the other connection was not refused")
        try:
            b.open("nosuch", ROLE_PRODUCER)
            check(False, "unknown queue opened")
        except BrokerError as exc:
            check(exc.code == 4, "an unknown queue at the limit is E_NO_QUEUE, got %d" % exc.code)
        other = conn("demo-token")
        for _ in range(5):
            other.open("work", ROLE_PRODUCER)
        a.detach(a1)
        b2 = b.open("work", ROLE_PRODUCER)
        check(refused(b) == 13, "limit not reached again after a detach and an open")
        before = b.stat_broker()["active_connections"]
        a.close()
        deadline = time.time() + 2.0
        while time.time() < deadline and b.stat_broker()["active_connections"] >= before:
            time.sleep(0.01)
        check(b.stat_broker()["active_connections"] == before - 1, "connection did not go")
        b3 = b.open("work", ROLE_PRODUCER)
        check(refused(b) == 13, "limit not reached again after a disconnect")
        b.detach(b1)
        b.detach(b2)
        b.detach(b3)
        for _ in range(3):
            b.open("work", ROLE_PRODUCER)
        check(refused(b) == 13, "limit after three detaches")
        b.close()
        other.close()
    finally:
        d.close()
    return "limit 3"


def auth_retries(binary):
    d = Daemon(binary, seed=100000000)
    try:
        watch = d.client()
        st0 = watch.stat_broker()
        c = Client(port=d.port, timeout=5)
        c.hello()
        for _ in range(2):
            try:
                c.auth("wrong")
                check(False, "wrong token accepted")
            except BrokerError as exc:
                check(exc.code == 3, "wrong auth error")
        c.auth("demo-token")
        c.open("work", ROLE_PRODUCER)
        st1 = watch.stat_broker()
        check(st1["auth_failures"] == st0["auth_failures"] + 2 and st1["auth_closes"] == st0["auth_closes"], "two failures close nothing")
        e = Client(port=d.port, timeout=5)
        e.hello()
        data = b"wrong"
        frame = struct.pack(">H", len(data)) + data
        t0 = time.time()
        for i in range(3):
            e._send(FT_AUTH, 0, frame)
            try:
                e.expect_ok()
                check(False, "wrong token accepted")
            except BrokerError as exc:
                check(exc.code == 3, "wrong auth error")
        expect_eof(e, 1.0, "connection open after a third failed AUTH")
        took = time.time() - t0
        st2 = watch.stat_broker()
        check(st2["auth_failures"] == st1["auth_failures"] + 3, "auth failures %d" % st2["auth_failures"])
        check(st2["auth_closes"] == st1["auth_closes"] + 1, "auth closes %d" % st2["auth_closes"])
        g = Client(port=d.port, timeout=5)
        g.hello()
        g.sock.sendall(b"".join(struct.pack(">IBBH", len(frame), FT_AUTH, 0, 0) + frame for _ in range(5)))
        codes = []
        try:
            while True:
                ftype, flags, link, payload = g.read_frame()
                codes.append(ftype)
        except Exception:
            pass
        check(len(codes) == 3, "five wrong AUTH frames in one write got %d replies" % len(codes))
        st3 = watch.stat_broker()
        check(st3["auth_failures"] == st2["auth_failures"] + 3 and st3["auth_closes"] == st2["auth_closes"] + 1, "pipelined failures: %r" % st3)
        c.close()
        watch.close()
    finally:
        d.close()
    return "closed %.3f s after the first wrong AUTH" % took


def many_tenants(binary):
    n = 200
    lines = ["max_queues 401", "max_connections 512"]
    tokens = ["token-%03d%s" % (i % 100, "-b" if i >= 100 else "") for i in range(n)]
    for i in range(n):
        lines.append("tenant t%03d %s 4" % (i, tokens[i]))
        lines.append("queue t%03d shared 100" % i)
        lines.append("queue t%03d own%03d 100" % (i, i))
    d = Daemon(binary, seed=100000000, extra="\n".join(lines))
    try:
        t0 = time.time()
        conns = []
        for i in range(n):
            c = Client(port=d.port, timeout=5)
            c.hello()
            c.auth(tokens[i])
            p = c.open("shared", ROLE_PRODUCER)
            c.open("own%03d" % i, ROLE_PRODUCER)
            c.put(p, 1, b"m%03d" % i)
            try:
                c.open("own%03d" % ((i + 1) % n), ROLE_PRODUCER)
                check(False, "tenant %d opened its neighbour's queue" % i)
            except BrokerError as exc:
                check(exc.code == 4, "neighbour's queue: error %d" % exc.code)
            conns.append(c)
        for i in (0, 57, 199):
            st = conns[i].stat_queue("shared")
            check(st["depth"] == 1, "tenant %d sees depth %d on its own queue named shared" % (i, st["depth"]))
            l = conns[i].open("shared", ROLE_CONSUMER)
            row = conns[i].receive_one(timeout=2)
            check(row.body == b"m%03d" % i, "tenant %d received %r" % (i, row.body))
        for c in conns:
            c.close()
        took = time.time() - t0
    finally:
        d.close()
    return "%d tenants in %.2f s" % (n, took)


def credit_pause(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        seq = 0
        for credit in (0, 5):
            cons = d.client()
            l = cons.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000, credit=credit)
            before = cons.stat(l).credit
            check(before == (0xffffffff if credit == 0 else 5), "credit at OPEN %d" % before)
            cons.credit(l, 0, pause=True)
            for _ in range(3):
                seq += 1
                prod.put(p, seq, b"m%d" % seq)
            try:
                cons.receive_one(timeout=0.3)
                check(False, "a paused link with credit %d was sent a delivery" % credit)
            except TimeoutError:
                pass
            st = cons.stat(l)
            check(st.inflight == 0 and st.credit == before, "pause changed the link: %r" % st)
            check(prod.stat_queue("work")["depth"] == 3, "messages left the queue while the link was paused")
            cons.credit(l, 0, resume=True)
            rows = cons.receive(3, timeout=2)
            check([r.body for r in rows] == [b"m%d" % (seq - 2 + i) for i in range(3)], "deliveries after resume")
            cons.ack(l, [(rows[0].tag, rows[-1].tag)])
            cons.credit(l, 0, pause=True, resume=True)
            seq += 1
            prod.put(p, seq, b"m%d" % seq)
            row = cons.receive_one(timeout=2)
            check(row.body == b"m%d" % seq, "pause and resume in one frame leave the link running")
            cons.ack(l, [(row.tag, row.tag)])
            cons.close()
        prod.close()
    finally:
        d.close()


def random_first_tag(binary):
    firsts = []
    for _ in range(3):
        d = Daemon(binary, seed=None)
        try:
            prod = d.client()
            p = prod.open("work", ROLE_PRODUCER)
            cons = d.client()
            l = cons.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
            st = cons.stat(l)
            check(st.floor == st.next, "a new link's floor and next differ")
            prod.put(p, 1, b"x")
            row = cons.receive_one(timeout=2)
            check(row.tag == st.floor, "first delivery's tag %d is not the first tag %d" % (row.tag, st.floor))
            cons.ack(l, [(row.tag, row.tag)])
            check(cons.stat(l).floor == (st.floor + 1) & 0xffffffff, "floor after the first settle")
            firsts.append(st.floor)
            prod.close()
            cons.close()
        finally:
            d.close()
    check(len(set(firsts)) > 1, "three brokers drew the same first tag %d" % firsts[0])
    return firsts


def credit_grants(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        a = c.open("work", ROLE_CONSUMER, window=8, credit=0)
        c.credit(a, 7)
        check(c.stat(a).credit == 0xffffffff, "a grant changed an unlimited credit to %d" % c.stat(a).credit)
        b = c.open("work", ROLE_CONSUMER, window=8, credit=3)
        c.credit(b, 4)
        check(c.stat(b).credit == 7, "credit %d after a grant of 4 on 3" % c.stat(b).credit)
        c.credit(b, 0)
        check(c.stat(b).credit == 7, "credit %d after a grant of 0" % c.stat(b).credit)
        c.credit(b, 2147483647)
        check(c.stat(b).credit == 2147483647, "credit %d after a grant that passes the cap" % c.stat(b).credit)
        c.credit(b, 1)
        check(c.stat(b).credit == 2147483647, "credit %d after a grant at the cap" % c.stat(b).credit)
        c.close()
    finally:
        d.close()


def reply(c, ftype, link=0, payload=b"", flags=0):
    c._send(ftype, link, payload, flags)
    while True:
        try:
            got, gflags, glink, body = c.read_frame()
        except ConnectionError:
            return "closed"
        if got in (FT_DELIVER, FT_TXN_END):
            continue
        if got == FT_ERROR:
            return struct.unpack(">H", body[:2])[0]
        return 0


def row(what, got, want):
    check(got == want, "%s: got %r, want %r" % (what, got, want))


def broker_counters(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = Client(port=d.port, timeout=5)
        w = c.hello()
        check(w["version"] == PROTO_VERSION and w["max_frame"] == MAX_FRAME and w["max_window"] == MAX_WINDOW
              and w["max_ranges"] == 16 and w["lookback"] == LIM and w["max_links"] == 64, "WELCOME limits: %r" % w)
        c.auth("demo-token")
        s0 = c.stat_broker()
        check(s0["frames_in"] == 3 and s0["frames_out"] == 2, "frame counts after HELLO, AUTH and STATB: %r" % s0)
        check(s0["messages_in"] == 0 and s0["protocol_errors"] == 0, "counters of a new broker: %r" % s0)
        q = c.stat_queue("work")
        check(q["consumers"] == 0 and q["max_depth"] == 1000000, "queue before a link: %r" % q)
        p = c.open("work", ROLE_PRODUCER)
        for i in range(5):
            c.put(p, i + 1, b"m%d" % i)
        row("OPEN with an empty payload", reply(c, FT_OPEN, 9), 1)
        c.ping()
        l = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        rows = c.receive(5, timeout=5)
        c.ack(l, [(rows[0].tag, rows[4].tag)])
        other = d.client()
        l2 = other.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        check(c.stat_queue("work")["consumers"] == 2, "consumer count with two consumer links")
        other.detach(l2)
        check(c.stat_queue("work")["consumers"] == 1, "consumer count after a DETACH")
        other.close()
        s1 = c.stat_broker()
        check(s1["frames_in"] == 21, "%d frames in, 21 were sent" % s1["frames_in"])
        check(s1["frames_out"] == 25, "%d frames out, 25 were received" % s1["frames_out"])
        check(s1["messages_in"] == 5 and s1["protocol_errors"] == 1, "counters after five messages and one refusal: %r" % s1)
        c.close()
    finally:
        d.close()


def log_levels(binary):
    seen = {}
    for level in ("error", "warn", "info", "debug"):
        d = tempfile.mkdtemp(prefix="brimq-")
        port = free_port()
        path = os.path.join(d, "brimq.conf")
        with open(path, "w") as f:
            f.write("listen 127.0.0.1:%d\nlog_level %s\n" % (port, level))
        log = os.path.join(d, "broker.log")
        with open(log, "wb") as out:
            proc = subprocess.Popen([binary, "--config", path], stdout=subprocess.DEVNULL, stderr=out)
            try:
                deadline = time.time() + 5
                while True:
                    try:
                        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                        break
                    except OSError:
                        check(time.time() < deadline and proc.poll() is None, "broker at log_level %s did not start" % level)
                        time.sleep(0.02)
                c = Client(port=port, timeout=5)
                c.hello()
                c.auth("demo-token")
                row("OPEN with an empty payload", reply(c, FT_OPEN, 9), 1)
                c.close()
            finally:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5)
        with open(log, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        check(all(len(line.split(" ")) > 3 and line.split(" ")[1] == "brimqd" for line in lines), "log lines at %s: %r" % (level, lines[:3]))
        seen[level] = sorted(set(line.split(" ")[2] for line in lines))
        if level in ("info", "debug"):
            check(any("listening on 127.0.0.1:%d" % port in line for line in lines), "no listening line at %s" % level)
    check(seen["error"] == [] and seen["warn"] == [], "lines at error and warn: %r" % seen)
    check(seen["info"] == ["info:"], "levels written at info: %r" % seen["info"])
    check(seen["debug"] == ["debug:", "info:"], "levels written at debug: %r" % seen["debug"])


def hello_payload(version=3, max_frame=1 << 20, max_window=1024):
    return struct.pack(">HII", version, max_frame, max_window)


def open_payload(name=b"work", role=ROLE_CONSUMER, window=8, vis=30000, txn=60000, credit=0, tail=b""):
    return struct.pack(">H", len(name)) + name + struct.pack(">BIIII", role, window, vis, txn, credit) + tail


def token(t):
    return struct.pack(">H", len(t)) + t


def ranges(*pairs, tail=b""):
    return struct.pack(">B", len(pairs)) + b"".join(struct.pack(">II", a, b) for a, b in pairs) + tail


def error_replies(binary):
    d = Daemon(binary, seed=100000000, extra="tenant one one-token 1\nqueue one work 10\nqueue demo capped 100 16")
    try:
        def fresh(hello=True, auth=None):
            c = Client(port=d.port, timeout=5)
            if hello:
                c.hello()
            if auth:
                c.auth(auth)
            return c

        for what, payload, want in (
            ("HELLO version 2", hello_payload(version=2), 2),
            ("HELLO version 4", hello_payload(version=4), 2),
            ("HELLO frame limit 0", hello_payload(max_frame=0), 13),
            ("HELLO frame limit over the maximum", hello_payload(max_frame=(1 << 20) + 1), 13),
            ("HELLO window limit 0", hello_payload(max_window=0), 13),
            ("HELLO window limit 1025", hello_payload(max_window=1025), 13),
            ("HELLO one byte short", hello_payload()[:-1], 1),
            ("HELLO one byte long", hello_payload() + b"\x00", 1),
        ):
            c = fresh(hello=False)
            row(what, reply(c, FT_HELLO, 0, payload), want)
            c.close()
        c = fresh(hello=False)
        row("PING before HELLO", reply(c, FT_PING), 0)
        row("AUTH before HELLO", reply(c, FT_AUTH, 0, token(b"demo-token")), 5)
        row("OPEN before HELLO", reply(c, FT_OPEN, 1, open_payload()), 5)
        c.close()
        c = fresh()
        row("OPEN before AUTH", reply(c, FT_OPEN, 1, open_payload()), 5)
        row("PUT before AUTH", reply(c, FT_PUT, 1, struct.pack(">III", 1, 0, 1) + b"x"), 5)
        row("ACK before AUTH", reply(c, FT_ACK, 1, ranges((1, 1))), 5)
        row("CREDIT before AUTH", reply(c, FT_CREDIT, 1, struct.pack(">I", 1)), 5)
        row("STAT before AUTH", reply(c, FT_STAT, 1), 5)
        row("DETACH before AUTH", reply(c, FT_DETACH, 1), 5)
        row("TXN_BEGIN before AUTH", reply(c, FT_TXN_BEGIN, 1), 5)
        row("STATB before AUTH", reply(c, FT_STATB), 5)
        row("STATQ before AUTH", reply(c, FT_STATQ, 0, struct.pack(">H", 4) + b"work"), 5)
        row("PING before AUTH", reply(c, FT_PING), 0)
        row("AUTH with an empty token", reply(c, FT_AUTH, 0, token(b"")), 1)
        c.close()
        c = fresh()
        row("AUTH with a token of 129 bytes", reply(c, FT_AUTH, 0, token(b"t" * 129)), 1)
        c.close()
        c = fresh()
        row("AUTH one byte short", reply(c, FT_AUTH, 0, token(b"demo-token")[:-1]), 1)
        c.close()
        first = fresh(auth="one-token")
        c = fresh()
        for i in range(4):
            row("AUTH for a tenant at its connection limit, try %d" % i, reply(c, FT_AUTH, 0, token(b"one-token")), 13)
        first.close()
        deadline = time.time() + 2.0
        got = 13
        while got == 13 and time.time() < deadline:
            got = reply(c, FT_AUTH, 0, token(b"one-token"))
            time.sleep(0.01)
        row("AUTH after the tenant's other connection has gone", got, 0)
        row("HELLO after AUTH", reply(c, FT_HELLO, 0, hello_payload()), 5)
        row("AUTH after AUTH", reply(c, FT_AUTH, 0, token(b"one-token")), 5)
        c.close()

        c = fresh(auth="demo-token")
        p = c.open("work", ROLE_PRODUCER)
        l = c.open("work", ROLE_CONSUMER, window=8, visibility_ms=60000)
        c.put(p, 1, b"one")
        dv = c.receive_one(timeout=2)
        before = c.stat(l)
        big = 1 << 30
        for what, ftype, link, payload, want in (
            ("OPEN with a link id in use", FT_OPEN, l, open_payload(), 5),
            ("OPEN role 0", FT_OPEN, 9, open_payload(role=0), 6),
            ("OPEN role 3", FT_OPEN, 9, open_payload(role=3), 6),
            ("OPEN window 0", FT_OPEN, 9, open_payload(window=0), 13),
            ("OPEN window 1025", FT_OPEN, 9, open_payload(window=1025), 13),
            ("OPEN window over the queue's own", FT_OPEN, 9, open_payload(name=b"capped", window=17), 13),
            ("OPEN visibility 0", FT_OPEN, 9, open_payload(vis=0), 13),
            ("OPEN visibility 19", FT_OPEN, 9, open_payload(vis=19), 13),
            ("OPEN visibility over the maximum", FT_OPEN, 9, open_payload(vis=big + 1), 13),
            ("OPEN transaction timeout 19", FT_OPEN, 9, open_payload(txn=19), 13),
            ("OPEN transaction timeout over the maximum", FT_OPEN, 9, open_payload(txn=big + 1), 13),
            ("OPEN credit over the maximum", FT_OPEN, 9, open_payload(credit=0x80000000), 13),
            ("OPEN queue name of 65 bytes", FT_OPEN, 9, open_payload(name=b"q" * 65), 1),
            ("OPEN queue name with a slash", FT_OPEN, 9, open_payload(name=b"wo/rk"), 1),
            ("OPEN empty queue name", FT_OPEN, 9, open_payload(name=b""), 1),
            ("OPEN one byte long", FT_OPEN, 9, open_payload(tail=b"\x00"), 1),
            ("OPEN one byte short", FT_OPEN, 9, open_payload()[:-1], 1),
            ("OPEN unknown queue", FT_OPEN, 9, open_payload(name=b"nosuch"), 4),
            ("OPEN role 0 on an unknown queue", FT_OPEN, 9, open_payload(name=b"nosuch", role=0), 6),
            ("OPEN window 0 on an unknown queue", FT_OPEN, 9, open_payload(name=b"nosuch", window=0), 13),
            ("OPEN window over the maximum on a capped queue", FT_OPEN, 9, open_payload(name=b"capped", window=1025), 13),
            ("PUT on an unknown link", FT_PUT, 9, struct.pack(">III", 2, 0, 1) + b"x", 5),
            ("PUT body length over the maximum", FT_PUT, p, struct.pack(">III", 2, 0, (1 << 20) - 63), 12),
            ("PUT TTL 19", FT_PUT, p, struct.pack(">III", 2, 19, 1) + b"x", 13),
            ("PUT TTL over the maximum", FT_PUT, p, struct.pack(">III", 2, big + 1, 1) + b"x", 13),
            ("PUT body shorter than its length", FT_PUT, p, struct.pack(">III", 2, 0, 10) + b"x" * 5, 1),
            ("PUT body longer than its length", FT_PUT, p, struct.pack(">III", 2, 0, 1) + b"xy", 1),
            ("ACK on an unknown link", FT_ACK, 9, ranges((dv.tag, dv.tag)), 5),
            ("ACK with no range", FT_ACK, l, ranges(), 1),
            ("ACK with 17 ranges", FT_ACK, l, ranges(*[(dv.tag, dv.tag)] * 17), 1),
            ("ACK with a range cut short", FT_ACK, l, ranges((dv.tag, dv.tag))[:-1], 1),
            ("ACK one byte long", FT_ACK, l, ranges((dv.tag, dv.tag), tail=b"\x00"), 1),
            ("ACK first after last", FT_ACK, l, ranges((dv.tag, (dv.tag - 1) & 0xffffffff)), 7),
            ("ACK of a tag not delivered", FT_ACK, l, ranges((dv.tag, (dv.tag + 1) & 0xffffffff)), 8),
            ("NACK delay 19", FT_NACK, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 19)), 13),
            ("NACK delay over the maximum", FT_NACK, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", big + 1)), 13),
            ("NACK with no delay field", FT_NACK, l, ranges((dv.tag, dv.tag)), 13),
            ("NACK on a producer link", FT_NACK, p, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 0)), 6),
            ("TOUCH on an unknown link", FT_TOUCH, 9, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 1000)), 5),
            ("TOUCH on a producer link", FT_TOUCH, p, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 1000)), 6),
            ("TOUCH extension 19", FT_TOUCH, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 19)), 13),
            ("TOUCH extension 0", FT_TOUCH, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 0)), 13),
            ("TOUCH one byte long", FT_TOUCH, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 1000) + b"\x00"), 1),
            ("CREDIT on an unknown link", FT_CREDIT, 9, struct.pack(">I", 1), 5),
            ("CREDIT on a producer link", FT_CREDIT, p, struct.pack(">I", 1), 6),
            ("CREDIT grant over the maximum", FT_CREDIT, l, struct.pack(">I", 0x80000000), 13),
            ("CREDIT one byte short", FT_CREDIT, l, b"\x00\x00\x00", 1),
            ("STAT on an unknown link", FT_STAT, 9, b"", 5),
            ("STATQ unknown queue", FT_STATQ, 0, struct.pack(">H", 6) + b"nosuch", 4),
            ("STATQ name of 65 bytes", FT_STATQ, 0, struct.pack(">H", 65) + b"q" * 65, 1),
            ("DETACH on an unknown link", FT_DETACH, 9, b"", 5),
            ("TXN_BEGIN on an unknown link", FT_TXN_BEGIN, 9, b"", 5),
            ("TXN_BEGIN on a producer link", FT_TXN_BEGIN, p, b"", 6),
            ("TXN_BEGIN with a payload", FT_TXN_BEGIN, l, b"\x00", 1),
            ("TXN_COMMIT on an unknown link", FT_TXN_COMMIT, 9, b"", 5),
            ("TXN_ABORT on an unknown link", FT_TXN_ABORT, 9, b"", 5),
            ("TXN_COMMIT on a producer link", FT_TXN_COMMIT, p, b"", 6),
            ("TXN_COMMIT with no transaction open", FT_TXN_COMMIT, l, b"", 10),
            ("TOUCH with no extension field", FT_TOUCH, l, ranges((dv.tag, dv.tag)), 13),
            ("TOUCH with no range", FT_TOUCH, l, ranges(tail=struct.pack(">I", 1000)), 1),
            ("NACK one byte long", FT_NACK, l, ranges((dv.tag, dv.tag), tail=struct.pack(">I", 0) + b"\x00"), 1),
            ("ACK on a producer link", FT_ACK, p, ranges((dv.tag, dv.tag)), 6),
            ("PUT on a consumer link", FT_PUT, l, struct.pack(">III", 2, 0, 1) + b"x", 6),
            ("STAT on link id 0", FT_STAT, 0, b"", 5),
            ("DELIVER from a client", FT_DELIVER, l, b"", 2),
            ("TXN_END from a client", FT_TXN_END, l, b"\x01", 2),
            ("WELCOME from a client", FT_WELCOME, 0, b"", 2),
            ("ERROR from a client", FT_ERROR, 0, b"\x00\x01", 2),
            ("PONG from a client", FT_PONG, 0, b"", 2),
            ("frame type 0x30", 0x30, 0, b"", 2),
            ("frame type OK from a client", FT_OK, 0, b"", 2),
        ):
            row(what, reply(c, ftype, link, payload), want)
        for what, ftype, link, payload in (
            ("TXN_ABORT with no transaction open", FT_TXN_ABORT, l, b""),
            ("STAT with a payload", FT_STAT, l, b"\x00"),
            ("STATB with a payload", FT_STATB, 0, b"\x00"),
            ("PING with a payload", FT_PING, 0, b"\x00"),
        ):
            row(what, reply(c, ftype, link, payload), 0)
        spare = c.open("work", ROLE_PRODUCER)
        row("DETACH with a payload", reply(c, FT_DETACH, spare, b"\x00"), 0)
        row("STAT on the detached link", reply(c, FT_STAT, spare, b""), 5)
        after = c.stat(l)
        row("the consumer link after the refusals", repr(after), repr(before))
        c.put(p, 2, b"two")
        d2 = c.receive_one(timeout=2)
        row("the next delivery after the refusals", d2.body, b"two")
        c.ack(l, [(dv.tag, d2.tag)])
        row("floor after settling both", c.stat(l).floor, (d2.tag + 1) & 0xffffffff)
        row("producer's count of publishes", c.stat(p).published, 2)
        opened = 2
        while opened < 64:
            c.open("work", ROLE_PRODUCER)
            opened += 1
        row("a 65th link on one connection", reply(c, FT_OPEN, 200, open_payload(role=ROLE_PRODUCER)), 13)
        c.close()
        c = fresh(auth="demo-token")
        c.sock.sendall(struct.pack(">IBBH", (1 << 20) + 1, FT_PING, 0, 0))
        try:
            got, gflags, glink, body = c.read_frame()
            code = struct.unpack(">H", body[:2])[0] if got == FT_ERROR else -got
        except ConnectionError:
            code = "closed"
        row("a header declaring more than the maximum frame", code, 1)
        expect_eof(c, 2.0, "connection after an oversized header")
        c.close()
    finally:
        d.close()
    return "rows done"


def command_line(binary):
    for args in (["--help"], ["-h"], ["--debug-tag-seed", "7", "--help"]):
        p = subprocess.run([binary] + args, capture_output=True, timeout=5)
        check(p.returncode == 0 and p.stdout.startswith(b"usage: brimqd ") and p.stderr == b"", "%r: rc %d out %r err %r" % (args, p.returncode, p.stdout, p.stderr))
        usage = p.stdout
    for word in (b"--config PATH", b"--check-config PATH", b"--debug-tag-seed N"):
        check(word in usage, "usage does not name %r" % word)
    for word in (b"--listen", b"--log-level"):
        check(word not in usage, "usage names %r" % word)
    for args, want in (
        (["--nope"], "brimqd: unknown argument --nope"),
        (["work"], "brimqd: unknown argument work"),
        (["--config"], "brimqd: unknown argument --config"),
        (["--check-config"], "brimqd: unknown argument --check-config"),
        (["--debug-tag-seed"], "brimqd: unknown argument --debug-tag-seed"),
        (["--listen", "127.0.0.1:1"], "brimqd: unknown argument --listen"),
        (["--log-level", "debug"], "brimqd: unknown argument --log-level"),
        (["--debug-tag-seed", "x"], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", "-1"], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", "4294967296"], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", ""], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", "0x10", "--help"], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", "010", "--help"], "brimqd: invalid tag seed"),
        (["--debug-tag-seed", "+5", "--help"], "brimqd: invalid tag seed"),
        (["--config", "/nonexistent/brimq.conf"], "brimqd: cannot open config /nonexistent/brimq.conf"),
        (["--check-config", "/nonexistent/brimq.conf"], "brimqd: cannot open config /nonexistent/brimq.conf"),
    ):
        p = subprocess.run([binary] + args, capture_output=True, timeout=5)
        err = p.stderr.decode("utf-8", "replace").splitlines()
        check(p.returncode == 2 and p.stdout == b"" and err and err[0] == want, "%r: rc %d out %r err %r" % (args, p.returncode, p.stdout, p.stderr))
        check((len(err) == 2 and err[1].startswith("usage: brimqd ")) == want.startswith("brimqd: unknown argument"), "%r: usage line %r" % (args, err))
    d = tempfile.mkdtemp(prefix="brimq-")
    port = free_port()
    path = os.path.join(d, "brimq.conf")
    with open(path, "w") as f:
        f.write("listen 127.0.0.1:%d\n" % port)
    proc = subprocess.Popen([binary, "--debug-tag-seed", "4294967295", "--config", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 5
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                check(time.time() < deadline and proc.poll() is None, "broker with no tenant did not start")
                time.sleep(0.02)
        c = Client(port=port, timeout=5)
        c.hello()
        try:
            c.auth("other-token")
            check(False, "an unknown token was accepted")
        except BrokerError as e:
            check(e.code == 3, "unknown token got error %d" % e.code)
        c.auth("demo-token")
        check(c.stat_broker()["queues"] == 1, "built-in tenant has %d queues" % c.stat_broker()["queues"])
        p = c.open("work", ROLE_PRODUCER)
        l = c.open("work", ROLE_CONSUMER, window=4, visibility_ms=60000)
        try:
            c.open("other", ROLE_PRODUCER)
            check(False, "a queue other than work exists")
        except BrokerError as e:
            check(e.code == 4, "OPEN other got error %d" % e.code)
        c.put(p, 1, b"a")
        c.put(p, 2, b"b")
        rows = c.receive(2, timeout=2)
        check([r.tag for r in rows] == [4294967295, 0], "tags %r with first tag 4294967295" % [r.tag for r in rows])
        c.ack(l, [(4294967295, 0)])
        check(c.stat(l).floor == 1, "floor %d after settling across the wrap" % c.stat(l).floor)
        held = [c]
        for i in range(31):
            x = Client(port=port, timeout=5)
            x.hello()
            x.auth("demo-token")
            held.append(x)
        x = Client(port=port, timeout=5)
        x.hello()
        try:
            x.auth("demo-token")
            check(False, "a 33rd connection of the built-in tenant was accepted")
        except BrokerError as e:
            check(e.code == 13, "33rd connection got error %d" % e.code)
        x.close()
        for h in held:
            h.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    port = free_port()
    with open(path, "w") as f:
        f.write("listen 127.0.0.1:%d\ntenant one one-token\n" % port)
    proc = subprocess.Popen([binary, "--config", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 5
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                check(time.time() < deadline and proc.poll() is None, "broker with one tenant and no queue did not start")
                time.sleep(0.02)
        c = Client(port=port, timeout=5)
        c.hello()
        try:
            c.auth("demo-token")
            check(False, "the built-in token was accepted beside a configured tenant")
        except BrokerError as e:
            check(e.code == 3, "built-in token got error %d" % e.code)
        c.auth("one-token")
        check(c.stat_broker()["queues"] == 0, "a tenant with no queue line has %d queues" % c.stat_broker()["queues"])
        try:
            c.open("work", ROLE_PRODUCER)
            check(False, "queue work exists for a tenant with no queue line")
        except BrokerError as e:
            check(e.code == 4, "OPEN work got error %d" % e.code)
        c.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    return ""


def transaction_limits(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        for i in range(70):
            prod.put(p, i + 1, b"m%d" % i)
        c = d.client()
        l = c.open("work", ROLE_CONSUMER, window=128, visibility_ms=60000, txn_timeout_ms=60000)
        ds = c.receive(70, timeout=5)
        tags = [x.tag for x in ds]
        row("TXN_ABORT with no transaction open", reply(c, FT_TXN_ABORT, l), 0)
        row("TXN_COMMIT with no transaction open", reply(c, FT_TXN_COMMIT, l), 10)
        c.begin(l)
        row("TXN_BEGIN with a transaction open", reply(c, FT_TXN_BEGIN, l), 10)
        for i in range(64):
            c.ack(l, [(tags[i], tags[i])])
        row("a 65th held ACK", reply(c, FT_ACK, l, ranges((tags[64], tags[64]))), 11)
        row("a 65th held NACK", reply(c, FT_NACK, l, ranges((tags[64], tags[64]), tail=struct.pack(">I", 0))), 11)
        row("a reversed range inside a transaction", reply(c, FT_ACK, l, ranges((tags[65], tags[64]))), 7)
        st = c.stat(l)
        check(st.txn_open == 1 and st.txn_held == 64 and st.inflight == 70 and st.floor == tags[0] and st.accepted == 0,
              "64 held frames: %r" % st)
        c.touch(l, [(tags[66], tags[66])], 60000)
        st = c.stat(l)
        check(st.txn_held == 64 and st.touched == 1, "TOUCH inside a transaction: %r" % st)
        c.commit(l)
        st = c.stat(l)
        check(st.txn_open == 0 and st.txn_held == 0 and st.floor == tags[64] and st.inflight == 6 and st.accepted == 64 and st.runs == 0,
              "after the commit of 64 frames: %r" % st)
        c.begin(l)
        c.ack(l, [(tags[64], tags[69])])
        check(c.stat(l).txn_held == 1, "held frame before DETACH")
        c.detach(l)
        check(prod.stat_queue("work")["depth"] == 6, "queue depth %d after DETACH without the commit flag" % prod.stat_queue("work")["depth"])
        l2 = c.open("work", ROLE_CONSUMER, window=16, visibility_ms=60000, txn_timeout_ms=60000)
        again = c.receive(6, timeout=5)
        check(sorted(x.body for x in again) == sorted(x.body for x in ds[64:]), "DETACH without the commit flag: bodies %r" % [x.body for x in again])
        check(all(x.redeliveries == 1 for x in again), "DETACH without the commit flag: redelivery counts %r" % [x.redeliveries for x in again])
        st = c.stat(l2)
        check(st.accepted == 0 and st.inflight == 6, "new link after the DETACH: %r" % st)
        c.begin(l2)
        c.ack(l2, [(again[0].tag, again[5].tag)])
        check(c.stat(l2).txn_held == 1, "held frame before the close")
        c.close()
        other = d.client()
        l3 = other.open("work", ROLE_CONSUMER, window=16, visibility_ms=60000)
        third = other.receive(6, timeout=5)
        check(sorted(x.body for x in third) == sorted(x.body for x in ds[64:]), "close with a transaction open: bodies %r" % [x.body for x in third])
        check(all(x.redeliveries == 2 for x in third), "close with a transaction open: redelivery counts %r" % [x.redeliveries for x in third])
        other.ack(l3, [(third[0].tag, third[5].tag)])
        st = other.stat(l3)
        check(st.floor == ((third[5].tag + 1) & 0xffffffff) and st.inflight == 0 and st.queue_depth == 0, "after the last settle: %r" % st)
        q = prod.stat_queue("work")
        check(q["depth"] == 0 and q["requeued"] == 12 and q["delivered"] == 82, "queue after the three consumers: %r" % q)
        prod.close()
        other.close()
    finally:
        d.close()


def settle_overlaps(binary):
    d = Daemon(binary, seed=100000000)
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        for i in range(12):
            c.put(p, i + 1, b"m%d" % i)
        l = c.open("work", ROLE_CONSUMER, window=16, visibility_ms=60000)
        tags = [x.tag for x in c.receive(12, timeout=5)]
        c.ack(l, [(tags[4], tags[5])])
        st = c.stat(l)
        check(st.floor == tags[0] and st.runs == 1 and st.inflight == 10, "first settle above the floor: %r" % st)
        c.ack(l, [(tags[4], tags[5])])
        st = c.stat(l)
        check(st.floor == tags[0] and st.runs == 1 and st.inflight == 10, "the same range again: %r" % st)
        c.touch(l, [(tags[4], tags[5])], 60000)
        check(c.stat(l).touched == 0, "TOUCH of settled tags counted")
        c.touch(l, [(tags[3], tags[6])], 60000)
        check(c.stat(l).touched == 2, "TOUCH over two live and two settled tags counted %d" % c.stat(l).touched)
        c.nack(l, [(tags[5], tags[6])])
        back = c.receive_one(timeout=5)
        check(back.body == b"m6" and back.redeliveries == 1 and back.tag == ((tags[11] + 1) & 0xffffffff), "NACK over one settled and one live tag returned %r" % back)
        st = c.stat(l)
        check(st.floor == tags[0] and st.runs == 1 and st.inflight == 10, "after that NACK: %r" % st)
        c.ack(l, [(tags[2], tags[8])])
        st = c.stat(l)
        check(st.floor == tags[0] and st.runs == 1 and st.inflight == 6, "a range over a settled run: %r" % st)
        c.ack(l, [(tags[0], tags[9])])
        st = c.stat(l)
        check(st.floor == tags[10] and st.runs == 0 and st.inflight == 3, "a range from the floor over a settled run: %r" % st)
        stale = st.ack_stale
        c.ack(l, [(tags[0], tags[1])])
        st2 = c.stat(l)
        check(st2.ack_stale == stale + 1 and st2.floor == tags[10] and st2.inflight == 3, "a range wholly below the floor: %r" % st2)
        c.ack(l, [(tags[10], back.tag)])
        st = c.stat(l)
        check(st.floor == ((back.tag + 1) & 0xffffffff) and st.floor == st.next and st.inflight == 0 and st.runs == 0 and st.queue_depth == 0, "after the last settle: %r" % st)
        check(st.accepted == 6 and st.returned == 1 and st.ack_stale == 1 and st.touched == 2, "counters at the end: %r" % st)
        c.close()
    finally:
        d.close()


def pool_bytes(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        seq = [0]

        def publish(n, size_of):
            sent = 0
            while sent < n:
                burst = min(500, n - sent)
                for i in range(burst):
                    seq[0] += 1
                    body = b"m" * size_of(sent + i)
                    prod._send(FT_PUT, p, struct.pack(">III", seq[0], 0, len(body)) + body)
                for _ in range(burst):
                    prod.read_frame()
                sent += burst

        def drain(n):
            l = cons.open("work", ROLE_CONSUMER, window=256, visibility_ms=60000)
            got = 0
            while got < n:
                rows = cons.receive(min(256, n - got), timeout=5)
                cons.ack(l, [(rows[0].tag, rows[-1].tag)])
                got += len(rows)
            cons.detach(l)

        publish(1000, lambda i: 257)
        large = prod.stat_broker()["pool_bytes"]
        drain(1000)
        check(48000 <= large < 100000, "257-byte pool figure %d" % large)
        for size in (64, 128, 256):
            publish(1000, lambda i: size)
            figure = prod.stat_broker()["pool_bytes"]
            drain(1000)
            check(48000 + 1000 * size <= figure < 114000 + 1000 * size, "%d-byte pool figure %d" % (size, figure))
        sizes = (0, 1, 40, 64, 65, 100, 128, 129, 200, 256)
        publish(50000, lambda i: sizes[i % len(sizes)])
        peak = prod.stat_broker()["pool_bytes"]
        drain(50000)
        after = prod.stat_broker()["pool_bytes"]
        check(after * 10 < peak, "pool did not fall: %d then %d" % (peak, after))
        check(after <= 65536, "pool end figure %d" % after)
        prod.close()
        cons.close()
    finally:
        d.close()


def queue_bytes(binary):
    d = Daemon(binary, seed=100000000, extra="queue demo sized 1000 0 10000\nqueue demo both 2 0 10000")
    try:
        prod = d.client()
        p = prod.open("sized", ROLE_PRODUCER)

        t_before_a = time.time()
        prod.put(p, 1, b"a" * 4000)
        t_reply_a = time.time()
        time.sleep(0.1)
        t_before_b = time.time()
        prod.put(p, 2, b"b" * 4000)
        t_reply_b = time.time()
        time.sleep(0.1)
        t_statq = time.time()
        st = prod.stat_queue("sized")
        t_statqr = time.time()
        check(st["depth"] == 2 and st["wait_bytes"] == 8000, "initial bytes")
        check(st["max_bytes"] == 10000, "byte limit")
        check(st["head_age"] >= (t_statq - t_reply_a) * 1000.0 - 2.0, "head age low")
        check(st["head_age"] <= (t_statqr - t_before_a) * 1000.0 + 2.0, "head age high")

        before = prod.stat_queue("sized")
        try:
            prod.put(p, 3, b"c" * 2001)
            check(False, "publish past the byte limit accepted")
        except BrokerError as exc:
            check(exc.code == 16, "wrong byte-limit error")
        st = prod.stat_queue("sized")
        check(st["depth"] == before["depth"] and st["wait_bytes"] == before["wait_bytes"],
              "refused publish changed the queue")
        prod.put(p, 3, b"c" * 2000)
        try:
            prod.put(p, 4, b"x")
            check(False, "one byte past the limit accepted")
        except BrokerError as exc:
            check(exc.code == 16, "wrong one-byte error")
        prod.put(p, 4, b"")
        st = prod.stat_queue("sized")
        check(st["wait_bytes"] == 10000 and st["depth"] == 4, "limit exactly")
        cons = d.client()
        l = cons.open("sized", ROLE_CONSUMER, window=8, visibility_ms=60000, credit=1)
        got = cons.receive_one(timeout=3)
        check(got.body == b"a" * 4000, "first delivery")
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 6000, "bytes after delivery")
        t_statq = time.time()
        st = cons.stat_queue("sized")
        t_statqr = time.time()
        check(st["head_age"] >= (t_statq - t_reply_b) * 1000.0 - 2.0, "second age low")
        check(st["head_age"] <= (t_statqr - t_before_b) * 1000.0 + 2.0, "second age high")

        cons.nack(l, [(got.tag, got.tag)])
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 10000, "bytes after return")
        t_statq = time.time()
        st = cons.stat_queue("sized")
        t_statqr = time.time()
        check(st["head_age"] >= (t_statq - t_reply_a) * 1000.0 - 2.0, "returned age low")
        check(st["head_age"] <= (t_statqr - t_before_a) * 1000.0 + 2.0, "returned age high")

        cons.credit(l, 1)
        got = cons.receive_one(timeout=3)
        check(got.body == b"a" * 4000, "second delivery")
        cons.nack(l, [(got.tag, got.tag)], delay_ms=200)
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 6000 and st["delayed"] == 1, "delayed bytes")
        prod.put(p, 5, b"d" * 4000)
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 10000, "bytes with delayed")
        deadline = time.time() + 1.0
        while time.time() < deadline and cons.stat_queue("sized")["delayed"]:
            time.sleep(0.01)
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 14000 and st["delayed"] == 0, "bytes after delay")
        try:
            prod.put(p, 6, b"x")
            check(False, "one byte over after the delay accepted")
        except BrokerError as exc:
            check(exc.code == 16, "wrong delayed byte error")

        cons.credit(l, 5)
        got = cons.receive(5, timeout=3)
        cons.ack(l, [(got[0].tag, got[-1].tag)])
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 0 and st["depth"] == 0, "queue did not empty")

        prod.put(p, 7, b"t" * 3000, ttl_ms=60)
        st = cons.stat_queue("sized")
        check(st["wait_bytes"] == 3000, "TTL bytes")
        deadline = time.time() + 1.0
        while time.time() < deadline:
            st = cons.stat_queue("sized")
            if st["wait_bytes"] == 0 and st["depth"] == 0:
                break
            time.sleep(0.01)
        check(st["wait_bytes"] == 0 and st["depth"] == 0, "TTL bytes did not expire")
        check(st["expired"] == 1 and st["dropped"] == st["expired"], "TTL counters")
        p2 = prod.open("both", ROLE_PRODUCER)
        prod.put(p2, 1, b"x" * 6000)
        try:
            prod.put(p2, 2, b"x" * 4001)
            check(False, "both limits: 4,001 accepted")
        except BrokerError as exc:
            check(exc.code == 16, "both limits: wrong error")
        prod.put(p2, 2, b"x" * 4000)
        try:
            prod.put(p2, 3, b"")
            check(False, "both limits: empty body accepted")
        except BrokerError as exc:
            check(exc.code == 16, "both limits: wrong empty-body error")
        st = prod.stat_queue("both")
        check(st["depth"] == 2 and st["wait_bytes"] == 10000, "both limits: final state")
        prod.close()
        cons.close()
    finally:
        d.close()


def long_timers(binary):
    d = Daemon(binary, seed=100000000)
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        l = cons.open("work", ROLE_CONSUMER, window=8, visibility_ms=4400)
        vis_t0 = time.time()
        prod.put(p, 1, b"A")
        prod.put(p, 2, b"B")
        got = cons.receive(2)
        vis_reply = time.time()
        nack_t0 = time.time()
        cons.nack(l, [(got[1].tag, got[1].tag)], delay_ms=4200)
        nack_reply = time.time()
        seen = {}
        deadline = time.time() + 4400.0 / 1000.0 + 2.5
        while len(seen) < 2 and time.time() < deadline:
            row = cons.receive_one(timeout=5.0)
            seen[row.body] = time.time()
        check(b"A" in seen and b"B" in seen, "long timers did not return both messages")
        check(seen[b"A"] >= vis_t0 + 4.4 - 0.002, "visibility return early")
        check(seen[b"A"] <= vis_reply + 4.4 + 2.0, "visibility return late")
        check(seen[b"B"] >= nack_t0 + 4.2 - 0.002, "delayed NACK return early")
        check(seen[b"B"] <= nack_reply + 4.2 + 2.0, "delayed NACK return late")
        prod.close()
        cons.close()
    finally:
        d.close()


def output_limit_delivery(binary):
    d = Daemon(binary, seed=100000000,
               extra="soft_output_bytes 4194304\nhard_output_bytes 4194304\nmax_connections 8")
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        cons.open("work", ROLE_CONSUMER, window=1024, visibility_ms=60000)
        active = prod.stat_broker()["active_connections"]

        def body(n):
            return struct.pack(">I", n) + b"x" * 31996

        published = 0
        while published < 400:
            prod.put(p, published + 1, body(published + 1))
            published += 1
            if prod.stat_broker()["hard_closes"] >= 1:
                break
        check(published < 400, "hard-limit close not reached before 400 publishes")
        check(prod.stat_broker()["hard_closes"] == 1, "hard-limit close count is not 1")
        deadline = time.time() + 0.5
        depth = None
        while time.time() < deadline:
            st = prod.stat_broker()
            depth = prod.stat_queue("work")["depth"]
            if st["active_connections"] == active - 1 and depth == published:
                break
            time.sleep(0.01)
        check(prod.stat_broker()["active_connections"] == active - 1,
              "no connection fewer after the delivery close")
        check(depth == published, "queue depth is not the published count")
        check(prod.stat_broker()["hard_closes"] == 1, "hard-limit close count moved")
        prod.close()
        cons.close()
    finally:
        d.close()


def slow_consumer(binary):
    d = Daemon(binary, seed=100000000,
               extra="soft_output_bytes 16777216\nhard_output_bytes 33554432\nmax_connections 8")
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        l = cons.open("work", ROLE_CONSUMER, window=1024, visibility_ms=60000)

        def body(n):
            return struct.pack(">I", n) + b"x" * 31996

        published = 0
        while published < 1500:
            prod.put(p, published + 1, body(published + 1))
            published += 1
            if prod.stat_broker()["output_pauses"] >= 1:
                break
        check(published < 1500, "pause not reached before 1500 publishes")
        check(prod.stat_broker()["output_pauses"] == 1, "pause counter is not 1")
        pings = b""
        for _ in range(5):
            pings += struct.pack(">IBBH", 0, FT_PING, 0, l)
        cons.sock.sendall(pings)
        for n in range(published + 1, published + 151):
            prod.put(p, n, body(n))
        published += 150
        check(prod.stat_queue("work")["depth"] == 150, "queue depth is not 150")
        got = cons.receive(32)
        for n, row in enumerate(got, start=1):
            check(row.body == body(n), "delivery %d was not whole" % n)
        read = 32
        time.sleep(0.3)
        check(prod.stat_queue("work")["depth"] == 150, "depth moved after 32 deliveries")
        check(prod.stat_broker()["output_pauses"] == 1, "pause counter moved after 32 deliveries")
        while read < 393:
            row = cons.receive_one(timeout=4)
            read += 1
            check(row.body == body(read), "delivery %d was not whole" % read)
        deadline = time.time() + 1.0
        while time.time() < deadline and prod.stat_queue("work")["depth"] >= 150:
            time.sleep(0.02)
        check(prod.stat_queue("work")["depth"] < 150, "delivery did not resume by 393")
        check(prod.stat_broker()["output_pauses"] == 1, "pause counter moved on resume")
        while read < published:
            row = cons.receive_one(timeout=4)
            read += 1
            check(row.body == body(read), "delivery %d was not whole" % read)
            cons.ack(l, [(row.tag, row.tag)])
        check(prod.stat_queue("work")["depth"] == 0, "queue did not drain")
        check(prod.stat_broker()["output_pauses"] == 1, "pause counter moved at the end")
        prod.close()
        cons.close()
    finally:
        d.close()


def refused_count(binary):
    d = Daemon(binary, seed=100000000, extra="max_connections 2")
    try:
        a = d.client()
        a.open("work", ROLE_PRODUCER)
        b = d.client()
        b.open("work", ROLE_PRODUCER)
        check(a.stat_broker()["connections_refused"] == 0, "refused counter is not 0")
        raw = Client(port=d.port, timeout=2)
        raw.sock.settimeout(2)
        data = raw.sock.recv(1)
        check(data == b"", "a refused connection was not closed: %r" % data)
        check(a.stat_broker()["connections_refused"] == 1, "refused counter is not 1")
        raw.close()
        a.close()
        b.close()
    finally:
        d.close()


def welcome_timers(binary):
    d = Daemon(binary, seed=100000000, extra="keepalive_ms 12345\nidle_timeout_ms 23456")
    try:
        c = d.client()
        check(c.welcome["keepalive_ms"] == 12345, "welcome keepalive")
        check(c.welcome["idle_timeout_ms"] == 23456, "welcome idle timeout")
        c.close()
    finally:
        d.close()


def half_close(binary):
    d = Daemon(binary, seed=100000000, extra="auth_timeout_ms 300\nmax_connections 8")
    try:
        c = d.client()
        p = c.open("work", ROLE_PRODUCER)
        time.sleep(0.6)
        payload = b""
        for i in range(3):
            body = b"x"
            payload += struct.pack(">IBBHIII", len(body) + 12, FT_PUT, 0, p, i + 1, 0, len(body)) + body
        payload += struct.pack(">IBBH", 0, FT_STATB, 0, 0)
        c.sock.sendall(payload)
        c.sock.shutdown(socket.SHUT_WR)
        for _ in range(3):
            c.wait(FT_OK, p, timeout=1.5)
        c.wait(FT_STATBR, timeout=1.5)
        expect_eof(c, 1.5, "half close did not end the stream")
        c.close()
    finally:
        d.close()
    d = Daemon(binary, seed=100000000,
               extra="soft_output_bytes 1048576\nhard_output_bytes 33554432\nmax_connections 8")
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        cons.open("work", ROLE_CONSUMER, window=1024, visibility_ms=60000)

        def body(n):
            return struct.pack(">I", n) + b"x" * 31996

        published = 0
        while published < 1500:
            prod.put(p, published + 1, body(published + 1))
            published += 1
            if prod.stat_broker()["output_pauses"] >= 1:
                break
        check(published < 1500, "pause not reached before 1500 publishes")
        for n in range(published + 1, published + 21):
            prod.put(p, n, body(n))
        published += 20
        active = prod.stat_broker()["active_connections"]
        cpu = cpu_seconds(d.proc.pid)
        cons.sock.shutdown(socket.SHUT_WR)
        released = False
        short = time.time() + 0.5
        while time.time() < short:
            st = prod.stat_broker()
            if st["active_connections"] == active and prod.stat_queue("work")["depth"] == published:
                released = True
                break
            time.sleep(0.01)
        check(released, "links were not released at once")
        deadline = time.time() + 3.0
        gone = False
        while time.time() < deadline:
            st = prod.stat_broker()
            depth = prod.stat_queue("work")["depth"]
            if st["active_connections"] == active - 1 and depth == published:
                gone = True
                break
            time.sleep(0.02)
        used = cpu_seconds(d.proc.pid) - cpu
        check(gone, "half-closed consumer was not released")
        check(used < 0.3, "half close spun the loop: %.3f seconds" % used)
        prod.close()
        cons.close()
    finally:
        d.close()


def error_close_deadline(binary):
    d = Daemon(binary, seed=100000000,
               extra="soft_output_bytes 1048576\nhard_output_bytes 33554432\nauth_timeout_ms 300\nmax_connections 8")
    try:
        prod = d.client()
        p = prod.open("work", ROLE_PRODUCER)
        cons = d.client()
        cons.open("work", ROLE_CONSUMER, window=1024, visibility_ms=60000)

        def body(n):
            return struct.pack(">I", n) + b"x" * 31996

        published = 0
        while published < 1500:
            prod.put(p, published + 1, body(published + 1))
            published += 1
            if prod.stat_broker()["output_pauses"] >= 1:
                break
        check(published < 1500, "pause not reached before 1500 publishes")
        for n in range(published + 1, published + 21):
            prod.put(p, n, body(n))
        published += 20
        active = prod.stat_broker()["active_connections"]
        cpu = cpu_seconds(d.proc.pid)
        cons.sock.sendall(struct.pack(">IBBH", 2097152, 0x04, 0, 0))
        deadline = time.time() + 3.0
        gone = False
        depth = None
        while time.time() < deadline:
            st = prod.stat_broker()
            depth = prod.stat_queue("work")["depth"]
            if st["active_connections"] == active - 1 and depth == published:
                gone = True
                break
            time.sleep(0.01)
        used = cpu_seconds(d.proc.pid) - cpu
        check(gone, "connection closing after an error was not released")
        check(depth == published, "queue depth is not the published count")
        check(used < 0.3, "error close spun the loop: %.3f seconds" % used)
        prod.close()
        cons.close()
    finally:
        d.close()


def handshake_limits(binary):
    d = Daemon(binary, seed=100000000, extra="auth_timeout_ms 300\nmax_connections 8")
    try:
        watcher = d.client()
        watcher_at = time.time()
        base = watcher.stat_broker()["active_connections"]
        silent = Client(port=d.port, timeout=3)
        silent_at = time.time()
        time.sleep(0.15)
        check(watcher.stat_broker()["active_connections"] >= base + 1,
              "silent connection not counted at 150 ms")
        expect_eof(silent, max(0.1, 2.3 - (time.time() - silent_at)), "silent connection did not end")
        silent.close()
        greet = Client(port=d.port, timeout=3)
        greet.hello()
        greet_at = time.time()
        time.sleep(0.15)
        check(watcher.stat_broker()["active_connections"] >= base + 1,
              "greeted connection not counted at 150 ms")
        expect_eof(greet, max(0.1, 2.3 - (time.time() - greet_at)), "greeted connection did not end")
        greet.close()
        remaining = 2.5 - (time.time() - watcher_at)
        if remaining > 0:
            time.sleep(remaining)
        watcher.ping()
        watcher.close()
        late = Client(port=d.port, timeout=3)
        hello = struct.pack(">IBBH", 10, 0x01, 0, 0) + struct.pack(">HII", PROTO_VERSION, MAX_FRAME, MAX_WINDOW)
        late.sock.sendall(struct.pack(">IBBH", 513, FT_AUTH, 0, 0) + b"x" * 513 + hello)
        code = read_error_code(late, 1)
        check(code == 12, "513-byte pre-AUTH payload got %d" % code)
        expect_eof(late, 1.0, "513-byte pre-AUTH connection did not end")
        late.close()
        small = Client(port=d.port, timeout=3)
        small._send(FT_AUTH, 0, b"x" * 512)
        code = read_error_code(small, 1)
        check(code != 12, "512-byte pre-AUTH payload refused as too large")
        small.close()
    finally:
        d.close()


def fd_exhaustion(binary):
    d = Daemon(binary, seed=100000000, extra="max_connections 64", nofile=24)
    try:
        greeted = []
        waiting = None
        for _ in range(200):
            c = Client(port=d.port, timeout=2)
            c._send(0x01, 0, struct.pack(">HII", PROTO_VERSION, MAX_FRAME, MAX_WINDOW))
            c.sock.settimeout(0.5)
            try:
                ftype, flags, link, payload = c.read_frame()
            except TimeoutError:
                waiting = c
                break
            check(ftype == FT_WELCOME, "greeting failed")
            greeted.append(c)
        check(waiting is not None, "descriptor exhaustion was not reached")
        before = cpu_seconds(d.proc.pid)
        time.sleep(1.0)
        used = cpu_seconds(d.proc.pid) - before
        check(used < 0.3, "the loop spun after accept failure: %.3f seconds" % used)
        for c in greeted[:2]:
            c.close()
        waiting.sock.settimeout(1.5)
        ftype, flags, link, payload = waiting.read_frame()
        check(ftype == FT_WELCOME, "the waiting connection was not greeted")
        waiting.close()
        for c in greeted[2:]:
            c.close()
    finally:
        d.close()


TESTS = [
    settle_direct,
    settle_errors,
    multi_range_and_wrap,
    transactions,
    expiry_touch_ttl,
    delayed_nack_credit_dedup,
    protocol_errors,
    abort_returns_messages,
    stat_views,
    dedup_stale,
    idle_and_queue_limits,
    keepalive_and_depth,
    multi_consumer_and_purge,
    dedup_long_run,
    dedup_jump,
    dedup_wrap,
    dedup_alias,
    backlog_catchup,
    output_limit_stat,
    pipelined_burst,
    slow_consumer,
    output_limit_delivery,
    long_timers,
    queue_bytes,
    config_errors,
    check_config,
    token_bytes,
    tenant_link_limit,
    auth_retries,
    many_tenants,
    pool_bytes,
    credit_pause,
    random_first_tag,
    error_replies,
    command_line,
    transaction_limits,
    settle_overlaps,
    credit_grants,
    broker_counters,
    log_levels,
    queue_accounting,
    quiet_delays,
    ttl_states,
    refused_count,
    welcome_timers,
    half_close,
    error_close_deadline,
    handshake_limits,
    fd_exhaustion,
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    for test in TESTS:
        if args.only and args.only not in test.__name__:
            continue
        started = time.time()
        test(args.binary)
        print("ok %-32s %.2fs" % (test.__name__, time.time() - started))
    print("conformance passed")


if __name__ == "__main__":
    main()
