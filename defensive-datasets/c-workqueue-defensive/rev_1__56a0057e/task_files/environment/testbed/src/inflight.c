#include <stddef.h>
#include <string.h>

#include <arena.h>
#include <broker.h>
#include <delay.h>
#include <inflight.h>
#include <link.h>
#include <msg.h>
#include <queue.h>
#include <util.h>

static uint32_t ring_size(const struct link *l)
{
    uint32_t n = l->window + 1u;
    uint32_t p = 1u;
    while (p < n)
        p <<= 1u;
    return p;
}

size_t inflight_ring_bytes(uint32_t window)
{
    uint32_t n = window + 1u;
    uint32_t p = 1u;
    while (p < n)
        p <<= 1u;
    return (size_t)p * sizeof(struct inflight);
}

static void arm_slot(struct inflight *s, tick_t now)
{
    tick_t due = s->vis_due;
    if (s->m->has_ttl && tick_lt(s->m->ttl_due, due))
        due = s->m->ttl_due;
    if (tick_leq(due, now))
        due = now + 1;
    timer_arm_at(&g_broker.wheel, &s->t, due);
}



static void retire_slot(struct inflight *s)
{
    if (!s->live)
        return;
    timer_cancel(&g_broker.wheel, &s->t);
    s->live = 0;
    struct msg *m = s->m;
    s->m = NULL;
    if (!m)
        return;
    switch (s->disp_kind) {
    case DISP_ACCEPT:
        msg_unref(m);
        break;
    case DISP_RETURN:
        if (s->disp_delay)
            delay_hold(s->link->queue, m, s->disp_delay);
        else {
            s->link->queue->st.requeued++;
            queue_push_front(s->link->queue, m);
        }
        break;
    case DISP_EXPIRED:
    case DISP_DETACH:
        s->link->queue->st.requeued++;
        queue_push_back(s->link->queue, m);
        break;
    case DISP_DEAD:
    default:
        g_broker.st.messages_dropped++;
        msg_unref(m);
        break;
    }
}

void inflight_put(struct link *l, tag_t t, struct msg *m)
{
    struct inflight *s = &l->ring[t % ring_size(l)];
    if (s->live)
        retire_slot(s);
    s->m = m;
    s->link = l;
    s->tag = t;
    s->disp_kind = 0;
    s->disp_delay = 0;
    s->vis_due = broker_now() + timer_cap_delay(l->visibility_ms);
    s->live = 1;
    timer_init(&s->t, inflight_timer_fire);
    arm_slot(s, broker_now());
}

void inflight_release(struct link *l, unsigned a, unsigned b, const struct disposition *d)
{
    uint32_t n = ring_size(l);
    if (a > l->window)
        a = l->window;
    if (b > l->window)
        b = l->window;
    for (unsigned off = a; off <= b && off < n; off++) {
        tag_t t = l->floor + off;
        struct inflight *s = &l->ring[t % n];
        if (!s->live || s->tag != t)
            continue;
        s->disp_kind = d ? d->kind : DISP_ACCEPT;
        s->disp_delay = d ? d->delay_ms : 0;
        retire_slot(s);
    }
}

unsigned inflight_touch(struct link *l, unsigned a, unsigned b, uint32_t extend_ms)
{
    unsigned n = ring_size(l), count = 0;
    tick_t now = broker_now();
    for (unsigned off = a; off <= b && off < n; off++) {
        tag_t t = l->floor + off;
        struct inflight *s = &l->ring[t % n];
        if (!s->live || s->tag != t)
            continue;
        s->vis_due = now + timer_cap_delay(extend_ms);
        arm_slot(s, now);
        count++;
    }
    return count;
}

uint32_t inflight_count(struct link *l)
{
    uint32_t count = 0;
    for (uint32_t i = 0; i < ring_size(l); i++)
        if (l->ring[i].live)
            count++;
    return count;
}

void inflight_drain(struct link *l)
{
    for (uint32_t i = 0; i < ring_size(l); i++) {
        struct inflight *s = &l->ring[i];
        if (!s->live)
            continue;
        timer_cancel(&g_broker.wheel, &s->t);
        s->live = 0;
        struct msg *m = s->m;
        s->m = NULL;
        if (m) {
            l->queue->st.requeued++;
            queue_push_back(l->queue, m);
        }
    }
}

void inflight_timer_fire(struct timer *t)
{
    struct inflight *s = (struct inflight *)((char *)t - offsetof(struct inflight, t));
    if (!s->live)
        return;
    tick_t now = broker_now();
    if (s->m && msg_expired(s->m, now)) {
        s->link->st.retired_dead++;
        link_retire(s->link, s->tag, DISP_DEAD);
        return;
    }
    if (tick_leq(s->vis_due, now)) {
        s->link->st.retired_expired++;
        link_retire(s->link, s->tag, DISP_EXPIRED);
        return;
    }
    arm_slot(s, now);
}
