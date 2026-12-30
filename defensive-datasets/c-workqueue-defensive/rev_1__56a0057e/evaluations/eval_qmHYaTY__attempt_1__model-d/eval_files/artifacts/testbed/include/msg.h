#ifndef BRIMQ_MSG_H
#define BRIMQ_MSG_H

#include <stddef.h>
#include <stdint.h>
#include "timer.h"

struct queue;

struct msg {
    uint32_t refs;
    uint32_t id;
    uint32_t len;
    uint16_t redeliveries;
    uint8_t has_ttl;
    tick_t ttl_due;
    tick_t created;
    struct msg *qnext;
    struct queue *home;
    unsigned char *body;
};

void msg_system_init(void);
void msg_system_shutdown(void);
struct msg *msg_new(struct queue *home, const void *body, uint32_t len, uint32_t ttl_ms, tick_t now);
void msg_unref(struct msg *m);
int msg_expired(const struct msg *m, tick_t now);
size_t msg_live_count(void);
size_t msg_pool_bytes(void);

#endif
