#include <stdlib.h>
#include <string.h>

#include <ackset.h>
#include <arena.h>
#include <broker.h>
#include <conn.h>
#include <link.h>
#include <log.h>
#include <msg.h>
#include <queue.h>
#include <txn.h>
#include <util.h>

static uint32_t window_cap(uint32_t window)
{
    return window / 2u + 1u;
}

struct link *link_open(struct conn *c, uint16_t id, struct queue *q, const struct link_params *p)
{
    uint32_t cap = window_cap(p->window);
    size_t asz = p->role == ROLE_CONSUMER ? ackset_bytes(cap) : 0;
    size_t rsz = p->role == ROLE_CONSUMER ? inflight_ring_bytes(p->window) : 0;
    size_t need = sizeof(struct link) + asz + rsz + 64;
    struct arena *a = arena_new(need);
    if (!a)
        return NULL;
    struct link *l = arena_alloc(a, sizeof *l);
    if (!l) {
        arena_free(a);
        return NULL;
    }
    memset(l, 0, sizeof *l);
    l->arena = a;
    l->conn = c;
    l->id = id;
    l->role = p->role;
    l->queue = q;
    l->window = p->window;
    l->visibility_ms = p->visibility_ms;
    l->txn_timeout_ms = p->txn_timeout_ms;
    l->floor = broker_first_tag();
    l->next = l->floor;
    credit_init(&l->credit, p->credit ? p->credit : CREDIT_UNLIMITED);
    l->dedup = xcalloc(1, sizeof *l->dedup);
    dedup_init(l->dedup);
    if (p->role == ROLE_CONSUMER) {
        l->acked = arena_alloc(a, asz);
        l->ring = arena_alloc(a, rsz);
        if (!l->acked || !l->ring) {
            free(l->dedup);
            arena_free(a);
            return NULL;
        }
        ackset_init(l->acked, cap);
        memset(l->ring, 0, rsz);
        queue_attach(q, l);
    }
    return l;
}

void link_close(struct link *l)
{
    if (!l)
        return;
    if (l->txn)
        txn_abort(l);
    if (l->queue && l->role == ROLE_CONSUMER) {
        inflight_drain(l);
        queue_detach(l->queue, l);
    }
    free(l->dedup);
    struct arena *a = l->arena;
    arena_free(a);
}

unsigned link_off(const struct link *l, tag_t t)
{
    if (tag_lt(t, l->floor))
        return 0;
    uint32_t d = t - l->floor;
    if (d > l->window)
        return l->window;
    return d;
}

void link_advance_floor(struct link *l)
{
    while (l->acked && l->acked->n > 0 && tag_lt(l->acked->r[0].hi, l->floor))
        ackset_pop_front(l->acked);
    while (l->acked && l->acked->n > 0 &&
           tag_leq(l->acked->r[0].lo, l->floor) &&
           tag_geq(l->acked->r[0].hi, l->floor)) {
        l->floor = l->acked->r[0].hi + 1;
        ackset_pop_front(l->acked);
        while (l->acked->n > 0 && tag_lt(l->acked->r[0].hi, l->floor))
            ackset_pop_front(l->acked);
    }
}

int link_settle(struct link *l, tag_t first, tag_t last, const struct disposition *d)
{
    if (tag_gt(first, last))
        return ERR_PROTO;
    if (tag_geq(last, l->next))
        return ERR_PROTO;
    if (tag_lt(last, l->floor)) {
        l->st.ack_stale++;
        return 0;
    }
    /* The part of a settle below the floor is already settled/retired and
     * must be skipped (PROTOCOL.md).  Clamp first up to the floor so the
     * ackset, whose ordered binary search assumes a total order, never
     * receives a tag outside [floor, next); an unclamped far look-back
     * first corrupts the ackset index set and overruns its buffer. */
    if (tag_lt(first, l->floor))
        first = l->floor;
    struct disposition fallback = { DISP_ACCEPT, 0 };
    inflight_release(l, link_off(l, first), link_off(l, last), d ? d : &fallback);
    if (first == l->floor)
        l->floor = last + 1;
    else if (ackset_add(l->acked, first, last) < 0)
        return ERR_INTERNAL;
    link_advance_floor(l);
    l->st.accepted++;
    return 0;
}

int link_can_deliver(const struct link *l)
{
    if (!l || !l->conn || l->role != ROLE_CONSUMER)
        return 0;
    if (!credit_available(&l->credit))
        return 0;
    if ((uint32_t)(l->next - l->floor) >= l->window)
        return 0;
    if (conn_congested(l->conn))
        return 0;
    return 1;
}

void link_deliver(struct link *l, struct msg *m)
{
    if (!link_can_deliver(l)) {
        queue_push_front(l->queue, m);
        return;
    }
    tag_t t = l->next++;
    if (l->txn)
        txn_note_delivery(l);
    inflight_put(l, t, m);
    l->st.delivered++;
    if (m->redeliveries)
        l->st.redelivered++;
    credit_take(&l->credit);
    conn_send_deliver(l->conn, l->id, t, m->redeliveries, m->body, m->len);
    if (m->redeliveries < 0xffffu)
        m->redeliveries++;
    conn_flush_soon(l->conn);
}

void link_retire(struct link *l, tag_t t, int kind)
{
    struct disposition d = { kind, 0 };
    if (link_settle(l, t, t, &d) < 0)
        log_warn("retirement failed for tag %u", t);
}

uint32_t link_runs(const struct link *l)
{
    return l->acked ? l->acked->n : 0;
}

uint32_t link_outstanding(const struct link *l)
{
    return l->ring ? inflight_count((struct link *)l) : 0;
}
