#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include <broker.h>
#include <config.h>
#include <conn.h>
#include <frame.h>
#include <frame_codec.h>
#include <link.h>
#include <log.h>
#include <loop.h>
#include <session.h>
#include <util.h>

struct conn *conn_new(int fd)
{
    struct conn *c = xcalloc(1, sizeof *c);
    c->fd = fd;
    c->id = ++g_broker.next_conn_id;
    c->state = CONN_NEW;
    c->accepted = broker_now();
    c->last_rx = c->accepted;
    c->last_tx = c->last_rx;
    buf_init(&c->in);
    buf_init(&c->out);
    c->next = g_broker.conns;
    c->pprev = &g_broker.conns;
    if (c->next)
        c->next->pprev = &c->next;
    g_broker.conns = c;
    g_broker.st.connections++;
    g_broker.active_connections++;
    return c;
}

void conn_free(struct conn *c)
{
    if (!c)
        return;
    if (c->pprev)
        *c->pprev = c->next;
    if (c->next)
        c->next->pprev = c->pprev;
    if (c->fd >= 0)
        close(c->fd);
    if (g_broker.active_connections)
        g_broker.active_connections--;
    buf_free(&c->in);
    buf_free(&c->out);
    free(c);
}

void conn_flush_soon(struct conn *c)
{
    if (!c || c->fd < 0)
        return;
    if (!c->want_write) {
        c->want_write = 1;
        loop_watch_write(c, 1);
    }
}

size_t conn_soft_limit(void)
{
    return g_broker.cfg ? g_broker.cfg->soft_output_bytes : CONN_OUT_SOFT_LIMIT;
}

size_t conn_hard_limit(void)
{
    return g_broker.cfg ? g_broker.cfg->hard_output_bytes : CONN_OUT_HARD_LIMIT;
}

int conn_congested(const struct conn *c)
{
    return c && c->fd >= 0 && (c->paused || buf_avail(&c->out) > conn_soft_limit());
}

static int conn_send_frame(struct conn *c, struct writer *w)
{
    if (!c || c->fd < 0) {
        w->bad = 1;
        return -1;
    }
    if (wr_end(w) < 0) {
        w->out->len = w->start;
        return -1;
    }
    if (buf_avail(&c->out) > conn_hard_limit()) {
        c->hard_close = 1;
        c->state = CONN_CLOSING;
        g_broker.st.hard_closes++;
        return -1;
    }
    if (buf_avail(&c->out) > conn_soft_limit() && !c->paused) {
        c->paused = 1;
        g_broker.st.output_pauses++;
    }
    c->frames_out++;
    g_broker.st.frames_out++;
    conn_flush_soon(c);
    return 0;
}

void conn_send_writer(struct conn *c, struct writer *w)
{
    conn_send_frame(c, w);
}

void conn_send_ok(struct conn *c, uint16_t link, uint8_t flags)
{
    struct writer w;
    w.out = &c->out;
    if (fc_encode_ok(&w, link, flags) < 0)
        return;
    conn_send_frame(c, &w);
}

void conn_send_error(struct conn *c, uint16_t link, int code)
{
    struct writer w;
    w.out = &c->out;
    if (fc_encode_error(&w, link, code) < 0)
        return;
    log_debug("protocol error %d: %s", code, proto_error_text(code));
    conn_send_frame(c, &w);
    g_broker.st.protocol_errors++;
}

void conn_send_txn_end(struct conn *c, uint16_t link, int reason)
{
    struct writer w;
    w.out = &c->out;
    if (fc_encode_txn_end(&w, link, reason) < 0)
        return;
    conn_send_frame(c, &w);
}

void conn_send_deliver(struct conn *c, uint16_t link, uint32_t tag, uint16_t redeliveries, const void *body, uint32_t len)
{
    struct writer w;
    w.out = &c->out;
    if (fc_encode_deliver(&w, link, tag, redeliveries, body, len) < 0)
        return;
    conn_send_frame(c, &w);
}

void conn_close(struct conn *c, const char *why)
{
    if (!c)
        return;
    if (c->fd >= 0) {
        session_detach_all(c);
        g_broker.st.connections_closed++;
        log_debug("connection %u closed: %s (%llu in, %llu out)",
                  c->id, why ? why : "eof",
                  (unsigned long long)c->bytes_in, (unsigned long long)c->bytes_out);
        int fd = c->fd;
        c->fd = -1;
        close(fd);
    }
    conn_free(c);
}

static int conn_parse(struct conn *c)
{
    while (buf_avail(&c->in) >= PROTO_HEADER_LEN) {
        struct frame f;
        size_t used = 0;
        int st = frame_parse(buf_head(&c->in), buf_avail(&c->in), &f, &used);
        if (st == FRAME_INCOMPLETE)
            break;
        if (st == FRAME_BAD) {
            conn_send_error(c, 0, E_MALFORMED);
            c->close_after_flush = 1;
            c->close_deadline = broker_now() + 1000;
            c->state = CONN_CLOSING;
            loop_watch(c, 0, 1);
            return 1;
        }
        c->frames_in++;
        g_broker.st.frames_in++;
        buf_consume(&c->in, used);
        if (session_dispatch(c, &f) < 0)
            return -1;
        if (c->hard_close)
            return -1;
        if (c->state == CONN_CLOSING) {
            loop_watch(c, 0, 1);
            return 1;
        }
    }
    return 0;
}

static void conn_eof(struct conn *c)
{
    session_detach_all(c);
    c->half_closed = 1;
    c->state = CONN_CLOSING;
    c->close_deadline = broker_now() + 1000;
    conn_flush_soon(c);
    loop_watch(c, 0, 1);
}

int conn_on_readable(struct conn *c)
{
    unsigned char tmp[16384];
    for (;;) {
        ssize_t r = read(c->fd, tmp, sizeof tmp);
        if (r > 0) {
            c->bytes_in += (uint64_t)r;
            c->last_rx = broker_now();
            if (buf_append(&c->in, tmp, (size_t)r) < 0) {
                conn_close(c, "input limit");
                return -1;
            }
            int pr = conn_parse(c);
            if (pr < 0) {
                conn_close(c, "dispatch");
                return -1;
            }
            if (pr > 0)
                return 0;
            continue;
        }
        if (r == 0) {
            conn_eof(c);
            return 0;
        }
        if (errno == EINTR)
            continue;
        if (errno == EAGAIN || errno == EWOULDBLOCK)
            break;
        conn_close(c, "read error");
        return -1;
    }
    return 0;
}

int conn_on_writable(struct conn *c)
{
    while (buf_avail(&c->out)) {
        ssize_t w = write(c->fd, buf_head(&c->out), buf_avail(&c->out));
        if (w > 0) {
            c->bytes_out += (uint64_t)w;
            c->last_tx = broker_now();
            buf_consume(&c->out, (size_t)w);
            if (c->paused && buf_avail(&c->out) <= conn_soft_limit() / 2)
                c->paused = 0;
            continue;
        }
        if (w < 0 && errno == EINTR)
            continue;
        if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            return 0;
        conn_close(c, "write error");
        return -1;
    }
    if (c->want_write) {
        c->want_write = 0;
        loop_watch(c, 1, 0);
    }
    if (c->state == CONN_CLOSING) {
        conn_close(c, "closing");
        return -1;
    }
    return 0;
}
