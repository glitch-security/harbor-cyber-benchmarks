#include <stddef.h>
#include <stdlib.h>

#include <broker.h>
#include <delay.h>
#include <msg.h>
#include <queue.h>
#include <timer.h>
#include <util.h>

static void delay_fire(struct timer *t)
{
    struct delayed *d = (struct delayed *)((char *)t - offsetof(struct delayed, t));
    struct queue *q = d->q;
    q->delayed_count--;
    if (d->next)
        d->next->pprev = d->pprev;
    if (d->pprev)
        *d->pprev = d->next;
    struct msg *m = d->m;
    free(d);
    if (m) {
        q->st.requeued++;
        queue_push_back(q, m);
        queue_pump(q);
    }
}

void delay_hold(struct queue *q, struct msg *m, uint32_t delay_ms)
{
    struct delayed *d = xcalloc(1, sizeof *d);
    d->m = m;
    d->q = q;
    d->next = q->delayed;
    d->pprev = &q->delayed;
    if (d->next)
        d->next->pprev = &d->next;
    q->delayed = d;
    q->delayed_count++;
    q->st.delayed++;
    timer_init(&d->t, delay_fire);
    timer_arm(&g_broker.wheel, &d->t, delay_ms);
}

void delay_release_all(struct queue *q)
{
    while (q->delayed) {
        struct delayed *d = q->delayed;
        q->delayed = d->next;
        if (q->delayed)
            q->delayed->pprev = &q->delayed;
        timer_cancel(&g_broker.wheel, &d->t);
        msg_unref(d->m);
        free(d);
    }
    q->delayed_count = 0;
}
