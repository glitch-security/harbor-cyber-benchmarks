#ifndef BRIMQ_TIMER_H
#define BRIMQ_TIMER_H

#include <stddef.h>
#include <stdint.h>

typedef uint32_t tick_t;
#define tick_lt(a, b)   ((int32_t)((a) - (b)) <  0)
#define tick_leq(a, b)  ((int32_t)((a) - (b)) <= 0)

#define WHEEL_SLOTS 4096u
#define WHEEL_FAR_WIDTH 64u
#define WHEEL_FAR_SLOTS 4096u
#define WHEEL_NEAR_BUCKETS (WHEEL_SLOTS / WHEEL_FAR_WIDTH)
#define WHEEL_SPAN (WHEEL_SLOTS - WHEEL_FAR_WIDTH)
#define WHEEL_FAR_SPAN ((WHEEL_FAR_SLOTS - 1u) * WHEEL_FAR_WIDTH)
#define WHEEL_BITMAP_WORDS (WHEEL_SLOTS / 64u)
#define WHEEL_FAR_BITMAP_WORDS (WHEEL_FAR_SLOTS / 64u)

struct timer {
    struct timer *next;
    struct timer **pprev;
    tick_t due;
    void (*fire)(struct timer *t);
};

struct wheel {
    tick_t now;
    tick_t clock;
    size_t armed;
    uint32_t near_count;
    uint32_t far_count;
    uint32_t rest_count;
    uint32_t rest_bucket;
    uint64_t bitmap[WHEEL_BITMAP_WORDS];
    uint64_t far_bitmap[WHEEL_FAR_BITMAP_WORDS];
    struct timer *slot[WHEEL_SLOTS];
    struct timer *far[WHEEL_FAR_SLOTS];
    struct timer *rest;
};

void wheel_init(struct wheel *w, tick_t now);
uint32_t timer_cap_delay(uint32_t delay_ms);
void timer_init(struct timer *t, void (*fire)(struct timer *));
void timer_arm(struct wheel *w, struct timer *t, uint32_t delay_ms);
void timer_arm_at(struct wheel *w, struct timer *t, tick_t due);
void timer_cancel(struct wheel *w, struct timer *t);
int timer_armed(const struct timer *t);
void wheel_clock(struct wheel *w, tick_t now);
void wheel_advance(struct wheel *w, tick_t now);
int wheel_next_ms(const struct wheel *w, int cap_ms);

#endif
