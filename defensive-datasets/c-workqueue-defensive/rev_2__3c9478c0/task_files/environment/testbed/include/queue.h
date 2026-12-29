#ifndef BRIMQ_QUEUE_H
#define BRIMQ_QUEUE_H

#include <stdint.h>
#include "proto.h"
#include "timer.h"

struct msg;
struct link;
struct tenant;
struct delayed;

struct queue_stats {
    uint64_t enqueued;
    uint64_t delivered;
    uint64_t requeued;
    uint64_t expired;
    uint64_t delayed;
    uint64_t dropped;
};

struct queue {
    char name[PROTO_MAX_NAME + 1];
    struct tenant *tenant;
    struct msg *head, *tail;
    uint32_t depth;
    uint32_t max_depth;
    uint32_t max_window;
    uint32_t max_bytes;
    uint32_t high_water;
    uint64_t wait_bytes;
    struct link *consumers;
    struct link *cursor;
    struct delayed *delayed;
    uint32_t delayed_count;
    int pumping;
    struct queue_stats st;
    struct queue *next;
};

struct queue *queue_create(struct tenant *t, const char *name, uint32_t max_depth, uint32_t max_bytes);
struct queue *queue_find(struct tenant *t, const char *name, size_t len);
void queue_destroy_all(void);
int queue_full(const struct queue *q, uint32_t len);
uint32_t queue_head_age(const struct queue *q, tick_t now);
uint64_t queue_wait_bytes(const struct queue *q);
uint32_t queue_max_bytes(const struct queue *q);
void queue_push_back(struct queue *q, struct msg *m);
void queue_push_front(struct queue *q, struct msg *m);
struct msg *queue_pop(struct queue *q, tick_t now);
void queue_attach(struct queue *q, struct link *l);
void queue_detach(struct queue *q, struct link *l);
void queue_pump(struct queue *q);
uint32_t queue_depth(const struct queue *q);
uint32_t queue_high_water(const struct queue *q);
uint32_t queue_consumers(const struct queue *q);
uint32_t queue_purge_expired(struct queue *q, tick_t now);

#endif
