#include <stat.h>

#include <string.h>

#include <auth.h>

#include <broker.h>
#include <conn.h>
#include <credit.h>
#include <frame.h>
#include <frame_codec.h>
#include <link.h>
#include <log.h>
#include <msg.h>
#include <queue.h>
#include <txn.h>
#include <util.h>

void stat_reply(struct conn *c, struct link *l)
{
    struct fc_link_stat s;
    s.floor = l->floor;
    s.next = l->next;
    s.window = l->window;
    s.outstanding = link_outstanding(l);
    s.runs = link_runs(l);
    s.txn_open = (uint32_t)txn_open(l);
    s.txn_held = txn_held(l);
    s.credit = credit_report(&l->credit);
    s.queue_depth = queue_depth(l->queue);
    s.delivered = l->st.delivered;
    s.redelivered = l->st.redelivered;
    s.accepted = l->st.accepted;
    s.returned = l->st.returned;
    s.retired_expired = l->st.retired_expired;
    s.retired_dead = l->st.retired_dead;
    s.ack_stale = l->st.ack_stale;
    s.touched = l->st.touched;
    s.published = l->st.published;
    s.duplicates = l->st.duplicates;
    struct writer w;
    w.out = &c->out;
    if (fc_encode_link_stat(&w, l->id, &s) == 0)
        conn_send_writer(c, &w);
    else
        c->out.len = w.start;
}

void stat_log_summary(void)
{
    log_info("connections=%llu closed=%llu tenants=%u messages_live=%zu frames_in=%llu frames_out=%llu protocol_errors=%llu messages_in=%llu messages_dropped=%llu",
             (unsigned long long)g_broker.st.connections,
             (unsigned long long)g_broker.st.connections_closed,
             tenant_count(),
             msg_live_count(),
             (unsigned long long)g_broker.st.frames_in,
             (unsigned long long)g_broker.st.frames_out,
             (unsigned long long)g_broker.st.protocol_errors,
             (unsigned long long)g_broker.st.messages_in,
             (unsigned long long)g_broker.st.messages_dropped);
}

void stat_broker_reply(struct conn *c)
{
    struct fc_broker_stat s;
    uint32_t queues = 0;
    for (struct queue *q = g_broker.queues; q; q = q->next)
        queues++;
    s.active_connections = g_broker.active_connections;
    s.queues = queues;
    s.protocol_errors = (uint32_t)g_broker.st.protocol_errors;
    s.auth_failures = (uint32_t)g_broker.st.auth_failures;
    s.frames_in = g_broker.st.frames_in;
    s.frames_out = g_broker.st.frames_out;
    s.messages_in = g_broker.st.messages_in;
    s.messages_dropped = g_broker.st.messages_dropped;
    s.output_pauses = g_broker.st.output_pauses;
    s.hard_closes = g_broker.st.hard_closes;
    s.connections_refused = g_broker.st.connections_refused;
    s.auth_closes = g_broker.st.auth_closes;
    s.pool_bytes = msg_pool_bytes();
    struct writer w;
    w.out = &c->out;
    if (fc_encode_broker_stat(&w, &s) == 0)
        conn_send_writer(c, &w);
    else
        c->out.len = w.start;
}

void stat_queue_reply(struct conn *c, struct queue *q)
{
    struct fc_queue_stat s;
    s.name = q->name;
    s.name_len = strlen(q->name);
    s.depth = queue_depth(q);
    s.max_depth = q->max_depth;
    s.high_water = queue_high_water(q);
    s.consumers = queue_consumers(q);
    s.delayed = q->delayed_count;
    s.enqueued = q->st.enqueued;
    s.delivered = q->st.delivered;
    s.requeued = q->st.requeued;
    s.expired = q->st.expired;
    s.delayed_total = q->st.delayed;
    s.dropped = q->st.dropped;
    s.wait_bytes = queue_wait_bytes(q);
    s.max_bytes = queue_max_bytes(q);
    s.head_age = queue_head_age(q, broker_now());
    struct writer w;
    w.out = &c->out;
    if (fc_encode_queue_stat(&w, &s) == 0)
        conn_send_writer(c, &w);
    else
        c->out.len = w.start;
}
