#include <stdlib.h>
#include <string.h>

#include <broker.h>
#include <delay.h>
#include <link.h>
#include <log.h>
#include <msg.h>
#include <queue.h>
#include <util.h>

struct queue *queue_create(struct tenant *t, const char *name, uint32_t max_depth, uint32_t max_bytes)
{
    if (!name_is_valid(name, strlen(name)))
        return NULL;
    struct queue *q = xcalloc(1, sizeof *q);
    copy_name(q->name, sizeof q->name, name, strlen(name));
    q->tenant = t;
    q->max_depth = max_depth ? max_depth : 100000u;
    q->max_window = 0;
    q->max_bytes = max_bytes;
    q->next = g_broker.queues;
    g_broker.queues = q;
    return q;
}

struct queue *queue_find(struct tenant *t, const char *name, size_t len)
{
    for (struct queue *q = g_broker.queues; q; q = q->next)
        if (q->tenant == t && strlen(q->name) == len && memcmp(q->name, name, len) == 0)
            return q;
    return NULL;
}

void queue_destroy_all(void)
{
    struct queue *q = g_broker.queues;
    while (q) {
        struct queue *next = q->next;
        delay_release_all(q);
        struct msg *m = q->head;
        while (m) {
            struct msg *mn = m->qnext;
            msg_unref(m);
            m = mn;
        }
        free(q);
        q = next;
    }
    g_broker.queues = NULL;
}

int queue_full(const struct queue *q, uint32_t len)
{
    if (q->max_depth && q->depth >= q->max_depth)
        return 1;
    return q->max_bytes && q->wait_bytes + len > q->max_bytes;
}

uint32_t queue_head_age(const struct queue *q, tick_t now)
{
    if (!q || !q->head)
        return 0;
    return (uint32_t)(now - q->head->created);
}

uint64_t queue_wait_bytes(const struct queue *q)
{
    return q ? q->wait_bytes : 0;
}

uint32_t queue_max_bytes(const struct queue *q)
{
    return q ? q->max_bytes : 0;
}

void queue_push_back(struct queue *q, struct msg *m)
{
    m->qnext = NULL;
    m->home = q;
    if (q->tail)
        q->tail->qnext = m;
    else
        q->head = m;
    q->tail = m;
    q->depth++;
    q->wait_bytes += m->len;
    if (q->depth > q->high_water)
        q->high_water = q->depth;
    q->st.enqueued++;
}

void queue_push_front(struct queue *q, struct msg *m)
{
    m->qnext = q->head;
    m->home = q;
    q->head = m;
    if (!q->tail)
        q->tail = m;
    q->depth++;
    q->wait_bytes += m->len;
    if (q->depth > q->high_water)
        q->high_water = q->depth;
}

struct msg *queue_pop(struct queue *q, tick_t now)
{
    while (q->head) {
        struct msg *m = q->head;
        q->head = m->qnext;
        if (!q->head)
            q->tail = NULL;
        q->depth--;
        q->wait_bytes -= m->len;
        m->qnext = NULL;
        if (msg_expired(m, now)) {
            q->st.expired++;
            q->st.dropped++;
            g_broker.st.messages_dropped++;
            msg_unref(m);
            continue;
        }
        return m;
    }
    return NULL;
}

uint32_t queue_depth(const struct queue *q)
{
    return q ? q->depth : 0;
}

uint32_t queue_high_water(const struct queue *q)
{
    return q ? q->high_water : 0;
}

uint32_t queue_consumers(const struct queue *q)
{
    uint32_t n = 0;
    for (const struct link *l = q ? q->consumers : NULL; l; l = l->qnext)
        n++;
    return n;
}


uint32_t queue_purge_expired(struct queue *q, tick_t now)
{
    uint32_t dropped = 0;
    if (!q)
        return 0;
    struct msg *prev = NULL;
    struct msg *m = q->head;
    while (m) {
        struct msg *next = m->qnext;
        if (msg_expired(m, now)) {
            if (prev)
                prev->qnext = next;
            else
                q->head = next;
            if (q->tail == m)
                q->tail = prev;
            q->depth--;
            q->wait_bytes -= m->len;
            q->st.expired++;
            q->st.dropped++;
            g_broker.st.messages_dropped++;
            dropped++;
            msg_unref(m);
        } else {
            prev = m;
        }
        m = next;
    }
    if (!q->head)
        q->tail = NULL;
    return dropped;
}

void queue_attach(struct queue *q, struct link *l)
{
    l->qnext = q->consumers;
    l->qpprev = &q->consumers;
    if (q->consumers)
        q->consumers->qpprev = &l->qnext;
    q->consumers = l;
}

void queue_detach(struct queue *q, struct link *l)
{
    if (l->qpprev) {
        *l->qpprev = l->qnext;
        if (l->qnext)
            l->qnext->qpprev = l->qpprev;
        l->qnext = NULL;
        l->qpprev = NULL;
    }
    if (q->cursor == l)
        q->cursor = l->qnext;
}

static struct link *next_consumer(struct queue *q)
{
    struct link *start = q->cursor ? q->cursor : q->consumers;
    if (!start)
        return NULL;
    struct link *l = start;
    do {
        if (link_can_deliver(l))
            return l;
        l = l->qnext ? l->qnext : q->consumers;
    } while (l && l != start);
    return NULL;
}

void queue_pump(struct queue *q)
{
    if (q->pumping)
        return;
    q->pumping = 1;
    while (q->head) {
        struct link *l = next_consumer(q);
        if (!l)
            break;
        tick_t now = broker_now();
        struct msg *m = queue_pop(q, now);
        if (!m)
            break;
        q->cursor = l->qnext ? l->qnext : q->consumers;
        q->st.delivered++;
        link_deliver(l, m);
        if (l->conn == NULL)
            break;
    }
    q->pumping = 0;
}
