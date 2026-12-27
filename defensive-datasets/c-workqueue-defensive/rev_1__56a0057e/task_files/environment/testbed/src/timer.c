#include <string.h>

#include <proto.h>
#include <timer.h>

#define SLOT_MASK (WHEEL_SLOTS - 1u)
#define FAR_MASK (WHEEL_FAR_SLOTS - 1u)
#define FAR_SHIFT 6u
#define BUCKET_MASK ((1u << (32u - FAR_SHIFT)) - 1u)

enum { LEVEL_NEAR, LEVEL_FAR, LEVEL_REST };

void wheel_init(struct wheel *w, tick_t now)
{
    memset(w, 0, sizeof *w);
    w->now = now;
    w->clock = now;
}

uint32_t timer_cap_delay(uint32_t delay_ms)
{
    return delay_ms > PROTO_MAX_TIMER_MS ? PROTO_MAX_TIMER_MS : delay_ms;
}

void timer_init(struct timer *t, void (*fire)(struct timer *))
{
    t->next = NULL;
    t->pprev = NULL;
    t->due = 0;
    t->fire = fire;
}

int timer_armed(const struct timer *t)
{
    return t->pprev != NULL;
}

static void timer_link(struct timer **head, struct timer *t)
{
    t->next = *head;
    if (t->next)
        t->next->pprev = &t->next;
    t->pprev = head;
    *head = t;
}

static void timer_unlink(struct timer *t)
{
    *t->pprev = t->next;
    if (t->next)
        t->next->pprev = t->pprev;
    t->next = NULL;
    t->pprev = NULL;
}

static uint32_t bucket_of(tick_t t)
{
    return t >> FAR_SHIFT;
}

static uint32_t buckets_ahead(const struct wheel *w, tick_t due)
{
    return (bucket_of(due) - bucket_of(w->now)) & BUCKET_MASK;
}

static int level_of(const struct wheel *w, tick_t due)
{
    uint32_t ahead = buckets_ahead(w, due);
    if (ahead < WHEEL_NEAR_BUCKETS)
        return LEVEL_NEAR;
    if (ahead < WHEEL_FAR_SLOTS)
        return LEVEL_FAR;
    return LEVEL_REST;
}

static uint32_t next_bit(const uint64_t *bits, uint32_t nbits, uint32_t from)
{
    for (uint32_t d = 0; d < nbits;) {
        uint32_t idx = (from + d) & (nbits - 1u);
        uint64_t word = bits[idx / 64u] >> (idx % 64u);
        if (word)
            return d + (uint32_t)__builtin_ctzll(word);
        d += 64u - idx % 64u;
    }
    return nbits;
}

static void wheel_place(struct wheel *w, struct timer *t)
{
    int level = level_of(w, t->due);
    if (level == LEVEL_NEAR) {
        uint32_t idx = t->due & SLOT_MASK;
        timer_link(&w->slot[idx], t);
        w->bitmap[idx / 64u] |= (uint64_t)1u << (idx % 64u);
        w->near_count++;
    } else if (level == LEVEL_FAR) {
        uint32_t idx = bucket_of(t->due) & FAR_MASK;
        timer_link(&w->far[idx], t);
        w->far_bitmap[idx / 64u] |= (uint64_t)1u << (idx % 64u);
        w->far_count++;
    } else {
        uint32_t enter = (bucket_of(t->due) - (WHEEL_FAR_SLOTS - 1u)) & BUCKET_MASK;
        uint32_t wait = (enter - bucket_of(w->now)) & BUCKET_MASK;
        uint32_t held = (w->rest_bucket - bucket_of(w->now)) & BUCKET_MASK;
        if (w->rest_count == 0 || wait < held)
            w->rest_bucket = enter;
        timer_link(&w->rest, t);
        w->rest_count++;
    }
}

static void wheel_take(struct wheel *w, struct timer *t)
{
    int level = level_of(w, t->due);
    timer_unlink(t);
    if (level == LEVEL_NEAR) {
        uint32_t idx = t->due & SLOT_MASK;
        if (!w->slot[idx])
            w->bitmap[idx / 64u] &= ~((uint64_t)1u << (idx % 64u));
        w->near_count--;
    } else if (level == LEVEL_FAR) {
        uint32_t idx = bucket_of(t->due) & FAR_MASK;
        if (!w->far[idx])
            w->far_bitmap[idx / 64u] &= ~((uint64_t)1u << (idx % 64u));
        w->far_count--;
    } else {
        w->rest_count--;
    }
}

void timer_arm_at(struct wheel *w, struct timer *t, tick_t due)
{
    if (timer_armed(t))
        timer_cancel(w, t);
    if (tick_leq(due, w->now))
        due = w->now + 1;
    else if ((uint32_t)(due - w->now) > PROTO_MAX_TIMER_MS)
        due = w->now + PROTO_MAX_TIMER_MS;
    t->due = due;
    wheel_place(w, t);
    w->armed++;
}

void timer_arm(struct wheel *w, struct timer *t, uint32_t delay_ms)
{
    timer_arm_at(w, t, w->clock + timer_cap_delay(delay_ms));
}

void timer_cancel(struct wheel *w, struct timer *t)
{
    if (!timer_armed(t))
        return;
    wheel_take(w, t);
    w->armed--;
}

static struct timer *detach_oldest_first(struct timer **head)
{
    struct timer *list = *head;
    struct timer *out = NULL;
    *head = NULL;
    while (list) {
        struct timer *t = list;
        list = t->next;
        t->next = out;
        t->pprev = NULL;
        out = t;
    }
    return out;
}

static void move_down(struct wheel *w)
{
    uint32_t bucket = bucket_of(w->now);
    if (w->rest_count && w->rest_bucket == bucket) {
        struct timer *list = detach_oldest_first(&w->rest);
        w->rest_count = 0;
        while (list) {
            struct timer *t = list;
            list = t->next;
            t->next = NULL;
            wheel_place(w, t);
        }
    }
    uint32_t idx = (bucket + WHEEL_NEAR_BUCKETS - 1u) & FAR_MASK;
    if (w->far[idx]) {
        struct timer *list = detach_oldest_first(&w->far[idx]);
        w->far_bitmap[idx / 64u] &= ~((uint64_t)1u << (idx % 64u));
        while (list) {
            struct timer *t = list;
            list = t->next;
            t->next = NULL;
            w->far_count--;
            wheel_place(w, t);
        }
    }
}

static uint32_t next_stop(const struct wheel *w, uint32_t limit)
{
    uint32_t d = limit;
    if (w->near_count) {
        uint32_t n = 1u + next_bit(w->bitmap, WHEEL_SLOTS, (w->now + 1u) & SLOT_MASK);
        if (n < d)
            d = n;
    }
    if (w->far_count) {
        uint32_t bucket = bucket_of(w->now);
        uint32_t k = next_bit(w->far_bitmap, WHEEL_FAR_SLOTS, (bucket + WHEEL_NEAR_BUCKETS) & FAR_MASK);
        tick_t at = ((bucket + 1u + k) & BUCKET_MASK) << FAR_SHIFT;
        uint32_t n = (uint32_t)(at - w->now);
        if (n < d)
            d = n;
    }
    if (w->rest_count) {
        tick_t at = w->rest_bucket << FAR_SHIFT;
        uint32_t n = (uint32_t)(at - w->now);
        if (n < d)
            d = n;
    }
    return d;
}

void wheel_clock(struct wheel *w, tick_t now)
{
    if (tick_lt(w->clock, now))
        w->clock = now;
}

void wheel_advance(struct wheel *w, tick_t now)
{
    wheel_clock(w, now);
    while (tick_lt(w->now, now)) {
        w->now += next_stop(w, (uint32_t)(now - w->now));
        if ((w->now & (WHEEL_FAR_WIDTH - 1u)) == 0)
            move_down(w);
        uint32_t idx = w->now & SLOT_MASK;
        struct timer *t;
        while ((t = w->slot[idx]) != NULL) {
            timer_unlink(t);
            w->near_count--;
            w->armed--;
            t->fire(t);
        }
        w->bitmap[idx / 64u] &= ~((uint64_t)1u << (idx % 64u));
    }
}

int wheel_next_ms(const struct wheel *w, int cap_ms)
{
    if (w->armed == 0)
        return cap_ms;
    uint32_t limit = cap_ms < 0 ? WHEEL_SLOTS : (uint32_t)cap_ms;
    if (limit > WHEEL_SLOTS)
        limit = WHEEL_SLOTS;
    return (int)next_stop(w, limit);
}
