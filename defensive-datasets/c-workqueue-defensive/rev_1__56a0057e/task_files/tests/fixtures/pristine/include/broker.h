#ifndef BRIMQ_BROKER_H
#define BRIMQ_BROKER_H

#include <stdint.h>
#include "tag.h"
#include "timer.h"

struct config;
struct tenant;
struct queue;
struct conn;

struct broker_stats {
    uint64_t connections;
    uint64_t frames_in;
    uint64_t frames_out;
    uint64_t protocol_errors;
    uint64_t auth_failures;
    uint64_t auth_closes;
    uint64_t connections_closed;
    uint64_t connections_refused;
    uint64_t output_pauses;
    uint64_t hard_closes;
    uint64_t messages_in;
    uint64_t messages_dropped;
};

struct broker {
    struct wheel wheel;
    const struct config *cfg;
    struct tenant *tenants;
    struct queue *queues;
    struct conn *conns;
    int epfd;
    int listen_fd;
    int stopping;
    uint32_t next_conn_id;
    uint32_t next_msg_id;
    uint32_t active_connections;
    int tag_seed_set;
    tag_t tag_seed;
    struct broker_stats st;
};

extern struct broker g_broker;

tick_t broker_now(void);
tag_t broker_first_tag(void);

#endif
