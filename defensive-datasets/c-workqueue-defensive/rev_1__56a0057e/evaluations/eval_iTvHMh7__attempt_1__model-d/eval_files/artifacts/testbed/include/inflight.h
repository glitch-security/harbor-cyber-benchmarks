#ifndef BRIMQ_INFLIGHT_H
#define BRIMQ_INFLIGHT_H

#include <stdint.h>
#include "tag.h"
#include "timer.h"

struct msg;
struct link;

enum disposition_kind {
    DISP_ACCEPT  = 1,
    DISP_RETURN  = 2,
    DISP_EXPIRED = 3,
    DISP_DEAD    = 4,
    DISP_DETACH  = 5,
};

struct disposition {
    int kind;
    uint32_t delay_ms;
};

struct inflight {
    struct msg *m;
    struct link *link;
    tag_t tag;
    tick_t vis_due;
    uint8_t live;
    int disp_kind;
    uint32_t disp_delay;
    struct timer t;
};

size_t inflight_ring_bytes(uint32_t window);
void inflight_put(struct link *l, tag_t t, struct msg *m);
void inflight_release(struct link *l, unsigned a, unsigned b, const struct disposition *d);
unsigned inflight_touch(struct link *l, unsigned a, unsigned b, uint32_t extend_ms);
uint32_t inflight_count(struct link *l);
void inflight_drain(struct link *l);
void inflight_timer_fire(struct timer *t);

#endif
