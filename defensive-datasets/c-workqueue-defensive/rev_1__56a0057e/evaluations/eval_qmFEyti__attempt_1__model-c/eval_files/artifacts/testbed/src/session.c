#include <string.h>

#include <auth.h>
#include <broker.h>
#include <config.h>
#include <conn.h>
#include <credit.h>
#include <dedup.h>
#include <frame.h>
#include <frame_codec.h>
#include <link.h>
#include <log.h>
#include <msg.h>
#include <proto.h>
#include <queue.h>
#include <session.h>
#include <stat.h>
#include <txn.h>
#include <util.h>
#include <validate.h>

#define RC_SILENT (-100)

static struct link *find_link(struct conn *c, uint16_t id)
{
    for (uint32_t i = 0; i < c->nlinks; i++)
        if (c->links[i] && c->links[i]->id == id)
            return c->links[i];
    return NULL;
}

static void send_welcome(struct conn *c)
{
    struct writer w;
    w.out = &c->out;
    if (fc_encode_welcome(&w, g_broker.cfg->keepalive_ms, g_broker.cfg->idle_timeout_ms) == 0)
        conn_send_writer(c, &w);
    else
        c->out.len = w.start;
}

static int handle_hello(struct conn *c, const struct frame *f)
{
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct fc_hello h;
    int rc = fc_decode_hello(&r, &h);
    if (rc)
        return rc;
    if (c->state != CONN_NEW && c->state != CONN_GREETED)
        return E_LINK_STATE;
    c->state = CONN_GREETED;
    send_welcome(c);
    return 0;
}

static int handle_auth(struct conn *c, const struct frame *f)
{
    if (c->state != CONN_GREETED)
        return E_LINK_STATE;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct fc_auth a;
    int rc = fc_decode_auth(&r, &a);
    if (rc)
        return rc;
    struct tenant *t = auth_check(a.token, a.len);
    if (!t) {
        g_broker.st.auth_failures++;
        return E_AUTH;
    }
    if (t->connections >= t->max_connections)
        return E_LIMIT;
    tenant_note_auth(t, 1);
    t->connections++;
    c->tenant = t;
    c->authed = 1;
    c->state = CONN_READY;
    return 0;
}

static int handle_open(struct conn *c, const struct frame *f)
{
    if (c->state != CONN_READY)
        return E_LINK_STATE;
    if (find_link(c, f->link))
        return E_LINK_STATE;
    if (c->nlinks >= PROTO_MAX_LINKS)
        return E_LIMIT;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct link_params p;
    const unsigned char *qname = NULL;
    size_t qlen = 0;
    uint32_t limit = g_broker.cfg->max_window;
    int rc = validate_open(&r, &p, &qname, &qlen, limit);
    if (rc)
        return rc;
    struct queue *q = queue_find(c->tenant, (const char *)qname, qlen);
    if (!q)
        return E_NO_QUEUE;
    if (q->max_window && p.window > q->max_window)
        return E_LIMIT;
    if (c->tenant->max_links && c->tenant->links >= c->tenant->max_links)
        return E_LIMIT;
    struct link *l = link_open(c, f->link, q, &p);
    if (!l)
        return E_INTERNAL;
    c->links[c->nlinks++] = l;
    c->tenant->links++;
    if (p.role == ROLE_CONSUMER)
        queue_pump(q);
    return 0;
}

static int handle_put(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (l->role != ROLE_PRODUCER)
        return E_ROLE;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct fc_put pm;
    int rc = fc_decode_put(&r, &pm);
    if (rc)
        return rc;
    uint32_t seq = pm.seq;
    uint32_t ttl = pm.ttl_ms;
    const unsigned char *body = pm.body;
    uint32_t len = pm.body_len;
    if (!validate_timer_ms(ttl, 1))
        return E_LIMIT;
    l->st.published++;
    int verdict = dedup_check(l->dedup, seq);
    if (verdict == DEDUP_DUPLICATE) {
        l->st.duplicates++;
        g_broker.st.messages_dropped++;
        conn_send_ok(c, l->id, FLAG_OK_DUPLICATE);
        return RC_SILENT;
    }
    if (verdict == DEDUP_STALE)
        return E_STALE_SEQ;
    if (queue_full(l->queue, len))
        return E_QUEUE_FULL;
    struct msg *m = msg_new(l->queue, body, len, ttl, broker_now());
    dedup_record(l->dedup, seq);
    queue_push_back(l->queue, m);
    g_broker.st.messages_in++;
    queue_pump(l->queue);
    return 0;
}

static int handle_settle(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (l->role != ROLE_CONSUMER)
        return E_ROLE;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct settle_frame sf;
    int rc = validate_settle(l, &r, f->type, &sf);
    if (rc)
        return rc;
    for (uint8_t i = 0; i < sf.nranges; i++) {
        if (tag_lt(sf.r[i].last, l->floor)) {
            sf.r[i].first = l->floor - 1;
            sf.r[i].last = l->floor - 1;
        }
    }
    if (txn_open(l)) {
        rc = txn_hold(l, &sf);
        if (rc)
            return rc;
        return 0;
    }
    rc = settle_frame_apply(l, &sf);
    if (rc < 0)
        return E_INTERNAL;
    queue_pump(l->queue);
    return 0;
}

static int handle_touch(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (l->role != ROLE_CONSUMER)
        return E_ROLE;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct settle_frame sf;
    int rc = validate_touch(l, &r, &sf);
    if (rc)
        return rc;
    unsigned touched = 0;
    for (uint8_t i = 0; i < sf.nranges; i++)
        touched += inflight_touch(l, link_off(l, sf.r[i].first), link_off(l, sf.r[i].last), sf.delay_ms);
    l->st.touched += touched;
    return 0;
}

static int handle_credit(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (l->role != ROLE_CONSUMER)
        return E_ROLE;
    struct reader r;
    reader_init(&r, f->payload, f->plen);
    struct fc_credit cr;
    int rc = fc_decode_credit(&r, f->flags, &cr);
    if (rc)
        return rc;
    if (cr.pause)
        credit_pause(&l->credit);
    if (cr.resume)
        credit_resume(&l->credit);
    if (cr.amount && credit_grant(&l->credit, cr.amount) < 0)
        return E_LIMIT;
    queue_pump(l->queue);
    return 0;
}

static void remove_link(struct conn *c, struct link *l)
{
    for (uint32_t i = 0; i < c->nlinks; i++) {
        if (c->links[i] == l) {
            for (uint32_t j = i + 1; j < c->nlinks; j++)
                c->links[j - 1] = c->links[j];
            c->nlinks--;
            c->links[c->nlinks] = NULL;
            return;
        }
    }
}

static int handle_detach(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (txn_open(l)) {
        if (f->flags & FLAG_DETACH_COMMIT) {
            int rc = txn_commit(l);
            if (rc != 0)
                return rc;
        } else {
            txn_abort(l);
        }
    }
    remove_link(c, l);
    link_close(l);
    c->tenant->links--;
    return 0;
}

static int handle_txn(struct conn *c, const struct frame *f)
{
    struct link *l = find_link(c, f->link);
    if (!l)
        return E_LINK_STATE;
    if (l->role != ROLE_CONSUMER)
        return E_ROLE;
    if (f->plen != 0)
        return E_MALFORMED;
    if (f->type == FT_TXN_BEGIN)
        return txn_begin(l);
    if (f->type == FT_TXN_COMMIT) {
        int rc = txn_commit(l);
        if (rc != 0)
            return rc;
        queue_pump(l->queue);
        return 0;
    }
    txn_abort(l);
    return 0;
}

int session_dispatch(struct conn *c, const struct frame *f)
{
    int rc = 0;
    if (c->state != CONN_READY && f->plen > 512) {
        conn_send_error(c, f->link, E_TOO_LARGE);
        c->state = CONN_CLOSING;
        return 0;
    }

    switch (f->type) {
    case FT_HELLO:
        rc = handle_hello(c, f);
        break;
    case FT_AUTH:
        rc = handle_auth(c, f);
        if (rc == E_AUTH && ++c->auth_refused >= 3) {
            g_broker.st.auth_closes++;
            conn_send_error(c, f->link, E_AUTH);
            c->state = CONN_CLOSING;
            return 0;
        }
        break;
    case FT_OPEN:
        rc = handle_open(c, f);
        break;
    case FT_PUT:
        rc = handle_put(c, f);
        break;
    case FT_ACK:
    case FT_NACK:
        rc = handle_settle(c, f);
        break;
    case FT_TOUCH:
        rc = handle_touch(c, f);
        break;
    case FT_CREDIT:
        rc = handle_credit(c, f);
        break;
    case FT_STAT: {
        struct link *l = find_link(c, f->link);
        if (!l)
            rc = E_LINK_STATE;
        else
            stat_reply(c, l);
        break;
    }
    case FT_STATB:
        if (c->state != CONN_READY)
            rc = E_LINK_STATE;
        else
            stat_broker_reply(c);
        break;
    case FT_STATQ: {
        if (c->state != CONN_READY) {
            rc = E_LINK_STATE;
            break;
        }
        struct reader r;
        reader_init(&r, f->payload, f->plen);
        struct fc_stat st;
        int src = fc_decode_stat(&r, &st);
        if (src) {
            rc = src;
            break;
        }
        struct queue *q = queue_find(c->tenant, (const char *)st.name, st.name_len);
        if (!q) {
            rc = E_NO_QUEUE;
            break;
        }
        stat_queue_reply(c, q);
        break;
    }
    case FT_PING: {
        c->pings_in++;
        struct writer w;
        w.out = &c->out;
        if (fc_encode_pong(&w, f->link) == 0) {
            c->pings_out++;
            conn_send_writer(c, &w);
        } else {
            c->out.len = w.start;
        }
        break;
    }
    case FT_DETACH:
        rc = handle_detach(c, f);
        break;
    case FT_TXN_BEGIN:
    case FT_TXN_COMMIT:
    case FT_TXN_ABORT:
        rc = handle_txn(c, f);
        break;
    default:
        rc = E_UNSUPPORTED;
        break;
    }
    if (rc > 0)
        conn_send_error(c, f->link, rc);
    else if (rc < 0 && rc != RC_SILENT)
        conn_send_error(c, f->link, E_INTERNAL);
    else if (rc == 0 && c->fd >= 0 &&
             (f->type == FT_AUTH || f->type == FT_ACK || f->type == FT_NACK ||
              f->type == FT_TOUCH || f->type == FT_CREDIT || f->type == FT_TXN_BEGIN ||
              f->type == FT_TXN_COMMIT || f->type == FT_TXN_ABORT ||
              f->type == FT_DETACH || f->type == FT_OPEN || f->type == FT_PUT))
        conn_send_ok(c, f->link, 0);
    return c->fd >= 0 ? 0 : -1;
}

void session_detach_all(struct conn *c)
{
    for (uint32_t i = 0; i < c->nlinks; i++) {
        struct link *l = c->links[i];
        if (l) {
            if (l->txn)
                txn_abort(l);
            link_close(l);
            c->tenant->links--;
            c->links[i] = NULL;
        }
    }
    c->nlinks = 0;
    if (c->tenant) {
        if (c->tenant->connections)
            c->tenant->connections--;
        c->tenant = NULL;
    }
}
