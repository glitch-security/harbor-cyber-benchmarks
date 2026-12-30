#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include <broker.h>
#include <conn.h>
#include <link.h>
#include <log.h>
#include <queue.h>
#include <txn.h>

int txn_begin(struct link *l)
{
    if (l->txn)
        return E_TXN_STATE;
    struct txn *t = xcalloc(1, sizeof *t);
    t->link = l;
    t->start_next = l->next;
    timer_init(&t->t, txn_timeout_fire);
    timer_arm(&g_broker.wheel, &t->t, l->txn_timeout_ms);
    l->txn = t;
    return 0;
}

int txn_hold(struct link *l, const struct settle_frame *f)
{
    struct txn *t = l->txn;
    if (!t)
        return E_TXN_STATE;
    if (t->nframes >= PROTO_TXN_MAX_FRAMES)
        return E_TXN_FULL;
    t->frames[t->nframes++] = *f;
    return 0;
}

int settle_frame_apply(struct link *l, const struct settle_frame *f)
{
    struct disposition d;
    d.kind = f->type == FT_NACK ? DISP_RETURN : DISP_ACCEPT;
    d.delay_ms = f->delay_ms;
    for (uint8_t i = 0; i < f->nranges; i++) {
        int rc = link_settle(l, f->r[i].first, f->r[i].last, &d);
        if (rc < 0)
            return rc;
        if (f->type == FT_NACK)
            l->st.returned++;
    }
    return 0;
}

int txn_commit(struct link *l)
{
    struct txn *t = l->txn;
    if (!t)
        return E_TXN_STATE;
    timer_cancel(&g_broker.wheel, &t->t);
    l->txn = NULL;
    for (uint32_t i = 0; i < t->nframes; i++) {
        int rc = settle_frame_apply(l, &t->frames[i]);
        if (rc < 0) {
            free(t);
            return rc;
        }
    }
    free(t);
    return 0;
}

void txn_abort(struct link *l)
{
    struct txn *t = l->txn;
    if (!t)
        return;
    timer_cancel(&g_broker.wheel, &t->t);
    l->txn = NULL;
    free(t);
}

void txn_note_delivery(struct link *l)
{
    struct txn *t = l->txn;
    if (!t)
        return;
    if ((uint32_t)(l->next - t->start_next) >= PROTO_TXN_SPAN) {
        txn_abort(l);
        conn_send_txn_end(l->conn, l->id, TXN_END_SPAN);
    }
}

int txn_open(const struct link *l)
{
    return l->txn != NULL;
}

uint32_t txn_held(const struct link *l)
{
    return l->txn ? l->txn->nframes : 0;
}

void txn_timeout_fire(struct timer *timer)
{
    struct txn *t = (struct txn *)((char *)timer - offsetof(struct txn, t));
    struct link *l = t->link;
    if (l->txn != t)
        return;
    l->txn = NULL;
    free(t);
    conn_send_txn_end(l->conn, l->id, TXN_END_TIMEOUT);
}
