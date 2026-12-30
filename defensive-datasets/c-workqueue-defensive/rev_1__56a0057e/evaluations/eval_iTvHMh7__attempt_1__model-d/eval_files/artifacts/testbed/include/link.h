#ifndef BRIMQ_LINK_H
#define BRIMQ_LINK_H

#include <stdint.h>
#include "tag.h"
#include "credit.h"
#include "dedup.h"
#include "inflight.h"

struct conn;
struct queue;
struct arena;
struct ackset;
struct txn;

enum {
    ERR_PROTO    = -1,
    ERR_INTERNAL = -2,
};

struct link_stats {
    uint64_t delivered;
    uint64_t redelivered;
    uint64_t accepted;
    uint64_t returned;
    uint64_t retired_expired;
    uint64_t retired_dead;
    uint64_t ack_stale;
    uint64_t touched;
    uint64_t published;
    uint64_t duplicates;
};

struct link_params {
    uint8_t role;
    uint32_t window;
    uint32_t visibility_ms;
    uint32_t txn_timeout_ms;
    uint32_t credit;
};

struct link {
    struct conn *conn;
    uint16_t id;
    uint8_t role;
    struct queue *queue;
    struct arena *arena;
    tag_t floor;
    tag_t next;
    uint32_t window;
    uint32_t visibility_ms;
    uint32_t txn_timeout_ms;
    struct ackset *acked;
    struct inflight *ring;
    uint32_t ring_head;
    tag_t ring_floor;
    struct credit credit;
    struct dedup *dedup;
    struct txn *txn;
    struct link_stats st;
    struct link *qnext;
    struct link **qpprev;
};

struct link *link_open(struct conn *c, uint16_t id, struct queue *q, const struct link_params *p);
void link_close(struct link *l);
unsigned link_off(const struct link *l, tag_t t);
int link_settle(struct link *l, tag_t first, tag_t last, const struct disposition *d);
void link_advance_floor(struct link *l);
int link_can_deliver(const struct link *l);
void link_deliver(struct link *l, struct msg *m);
void link_retire(struct link *l, tag_t t, int kind);
uint32_t link_runs(const struct link *l);
uint32_t link_outstanding(const struct link *l);

#endif
