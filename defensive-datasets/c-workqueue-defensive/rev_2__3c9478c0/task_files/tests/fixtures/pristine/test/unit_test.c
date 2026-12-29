#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <ackset.h>
#include <arena.h>
#include <dedup.h>
#include <slab.h>
#include <config.h>
#include <credit.h>
#include <dedup.h>
#include <frame.h>
#include <proto.h>
#include <timer.h>
#include <util.h>

static void test_empty(void)
{
    struct ackset *s = calloc(1, ackset_bytes(8));
    assert(s);
    ackset_init(s, 8);
    assert(s->n == 0);
    assert(!ackset_contains(s, 10));
    free(s);
}

static void test_merge_and_wrap(void)
{
    uint32_t cap = 16;
    struct ackset *s = calloc(1, ackset_bytes(cap));
    assert(s);
    ackset_init(s, cap);
    tag_t base = 0xfffffff0u;
    assert(ackset_add(s, base, base + 2) == 0);
    assert(ackset_add(s, base + 4, base + 6) == 0);
    assert(ackset_add(s, base + 3, base + 3) == 0);
    assert(s->n == 1);
    assert(s->r[0].lo == base && s->r[0].hi == base + 6);
    assert(ackset_add(s, base + 8, base + 12) == 0);
    assert(s->n == 2);
    assert(ackset_contains(s, base));
    assert(ackset_contains(s, base + 12));
    assert(!ackset_contains(s, base + 13));
    assert(ackset_add(s, base + 7, base + 7) == 0);
    assert(s->n == 1);
    assert(s->r[0].hi == base + 12);
    ackset_pop_front(s);
    assert(s->n == 0);
    free(s);
}

static void test_capacity(void)
{
    uint32_t cap = 4;
    struct ackset *s = calloc(1, ackset_bytes(cap));
    assert(s);
    ackset_init(s, cap);
    for (uint32_t i = 0; i < cap; i++)
        assert(ackset_add(s, 100 + i * 2, 100 + i * 2) == 0);
    assert(s->n == cap);
    assert(ackset_add(s, 200, 200) == -1);
    assert(s->n == cap);
    free(s);
}

static void test_many_ranges(void)
{
    uint32_t cap = 80;
    struct ackset *s = calloc(1, ackset_bytes(cap));
    assert(s);
    ackset_init(s, cap);
    for (uint32_t i = 0; i < 40; i++)
        assert(ackset_add(s, 1000 + i * 4, 1001 + i * 4) == 0);
    assert(s->n == 40);
    for (uint32_t i = 0; i < 40; i++)
        assert(ackset_contains(s, 1000 + i * 4));
    for (uint32_t i = 0; i < 40; i++)
        assert(!ackset_contains(s, 1002 + i * 4));
    free(s);
}

static void test_dedup_window(void)
{
    struct dedup d;
    dedup_init(&d);
    assert(dedup_check(&d, 100) == DEDUP_NEW);
    dedup_record(&d, 100);
    assert(dedup_check(&d, 100) == DEDUP_DUPLICATE);
    assert(dedup_check(&d, 101) == DEDUP_NEW);
    dedup_record(&d, 101);
    assert(dedup_check(&d, 101) == DEDUP_DUPLICATE);
    assert(dedup_check(&d, 100 + PROTO_DEDUP_WINDOW - 1) == DEDUP_NEW);
    dedup_record(&d, 100 + PROTO_DEDUP_WINDOW - 1);
    assert(dedup_check(&d, 1) == DEDUP_STALE);
    assert(dedup_check(&d, 99) == DEDUP_DUPLICATE || dedup_check(&d, 99) == DEDUP_STALE);
}

static void unit_noop_timer(struct timer *t)
{
    (void)t;
}

static void test_timer_wheel(void)
{
    struct wheel w;
    struct timer t;
    wheel_init(&w, 1000);
    timer_init(&t, unit_noop_timer);
    timer_arm_at(&w, &t, 1030);
    wheel_advance(&w, 1029);
    assert(timer_armed(&t));
    wheel_advance(&w, 1030);
    assert(!timer_armed(&t));
    wheel_init(&w, 5000);
    timer_init(&t, unit_noop_timer);
    timer_arm_at(&w, &t, 5900);
    wheel_advance(&w, 5899);
    assert(timer_armed(&t));
    wheel_advance(&w, 5900);
    assert(!timer_armed(&t));
    assert(timer_cap_delay(0xffffffffu) == PROTO_MAX_TIMER_MS);
}

struct timer_probe {
    struct timer t;
    int id;
    int fired;
    tick_t at;
};

static int g_fired[32];
static int g_nfired;

static void unit_record_timer(struct timer *t)
{
    struct timer_probe *p = (struct timer_probe *)t;
    p->fired++;
    p->at = t->due;
    if (g_nfired < (int)ARRAY_LEN(g_fired))
        g_fired[g_nfired] = p->id;
    g_nfired++;
}

static struct timer far_tm[8];
static int far_order[8];
static int far_fired;

static void far_fire(struct timer *t)
{
    far_order[far_fired++] = (int)(t - far_tm);
}

static int far_failures;

static void far_expect(int ok, const char *what, tick_t start, uint32_t delay)
{
    if (!ok) {
        far_failures++;
        if (far_failures <= 12)
            fprintf(stderr, "FAIL %s: start %u delay %u\n", what, (unsigned)start, (unsigned)delay);
    }
}

static void far_one(tick_t start, uint32_t delay, int follow)
{
    static struct wheel w;
    wheel_init(&w, start);
    far_fired = 0;
    timer_init(&far_tm[0], far_fire);
    timer_arm(&w, &far_tm[0], delay);
    tick_t due = start + delay;
    if (follow) {
        tick_t now = start;
        int steps = 0;
        while (!far_fired && steps < 400000) {
            int ms = wheel_next_ms(&w, 100000);
            far_expect(ms > 0, "wake-up is not positive", start, delay);
            far_expect((uint32_t)(due - now) >= (uint32_t)ms, "wake-up is past the deadline", start, delay);
            if (ms <= 0)
                break;
            now += (tick_t)ms;
            wheel_advance(&w, now);
            steps++;
        }
        far_expect(far_fired == 1 && now == due, "following the wake-up did not fire at the deadline", start, delay);
    } else {
        wheel_advance(&w, due - 1);
        far_expect(far_fired == 0, "fired a tick early", start, delay);
        wheel_advance(&w, due);
        far_expect(far_fired == 1, "did not fire at its tick", start, delay);
    }
    far_expect(w.armed == 0, "armed count", start, delay);
}

static void far_same_tick(tick_t start)
{
    static struct wheel w;
    wheel_init(&w, start);
    far_fired = 0;
    for (int i = 0; i < 4; i++)
        timer_init(&far_tm[i], far_fire);
    tick_t due = start + 300000u;
    timer_arm(&w, &far_tm[0], 300000u);
    wheel_advance(&w, due - 5000u);
    timer_arm(&w, &far_tm[1], 5000u);
    wheel_advance(&w, due - 100u);
    timer_arm(&w, &far_tm[2], 100u);
    timer_arm(&w, &far_tm[3], 100u);
    timer_arm(&w, &far_tm[1], 100u);
    wheel_advance(&w, due - 1);
    far_expect(far_fired == 0, "same tick: fired early", start, 300000u);
    wheel_advance(&w, due);
    far_expect(far_fired == 4 && far_order[0] == 1 && far_order[1] == 3 &&
               far_order[2] == 2 && far_order[3] == 0,
               "same tick: order is not most recently armed first", start, 300000u);
}

static void far_same_tick_levels(tick_t start)
{
    static struct wheel w;
    wheel_init(&w, start);
    far_fired = 0;
    for (int i = 0; i < 3; i++)
        timer_init(&far_tm[i], far_fire);
    tick_t due = start + 300000u;
    timer_arm(&w, &far_tm[0], 300000u);
    wheel_advance(&w, due - 5000u);
    timer_arm(&w, &far_tm[1], 5000u);
    wheel_advance(&w, due - 100u);
    timer_arm(&w, &far_tm[2], 100u);
    wheel_advance(&w, due);
    far_expect(far_fired == 3 && far_order[0] == 2 && far_order[1] == 1 && far_order[2] == 0,
               "three levels: order is not most recently armed first", start, 300000u);
}

static void test_timer_far(void)
{
    static const tick_t starts[] = { 0u, 63u, 64u, 1000u, 4095u, 4159u,
                                     0xffffec7fu, 0xffffffc0u, 0xffffffffu };
    static const uint32_t delays[] = { 1u, 63u, 64u, 65u, 4031u, 4032u, 4033u,
                                       4095u, 4096u, 4097u, 4159u, 4160u,
                                       262079u, 262080u, 262081u, 262143u,
                                       262144u, 262145u, 524288u, 1u << 30 };
    far_failures = 0;
    for (size_t s = 0; s < ARRAY_LEN(starts); s++) {
        for (size_t d = 0; d < ARRAY_LEN(delays); d++) {
            far_one(starts[s], delays[d], 0);
            if (delays[d] <= 524288u)
                far_one(starts[s], delays[d], 1);
        }
        far_same_tick(starts[s]);
        far_same_tick_levels(starts[s]);
    }
    far_one(63u, 1u << 30, 1);
    assert(far_failures == 0);
}

static void test_timer_next(void)
{
    struct wheel w;
    struct timer_probe p[4];
    tick_t now = 5000;
    wheel_init(&w, now);
    assert(wheel_next_ms(&w, 1000) == 1000);
    for (int i = 0; i < 4; i++) {
        memset(&p[i], 0, sizeof p[i]);
        p[i].id = i;
        timer_init(&p[i].t, unit_record_timer);
    }
    timer_arm_at(&w, &p[0].t, now + 30);
    assert(wheel_next_ms(&w, 1000) == 30);
    timer_arm_at(&w, &p[1].t, now + WHEEL_SPAN);
    assert(wheel_next_ms(&w, 1000) == 30);
    timer_cancel(&w, &p[0].t);
    assert(wheel_next_ms(&w, WHEEL_SLOTS) == (int)WHEEL_SPAN);
    assert(wheel_next_ms(&w, 100) == 100);
    timer_cancel(&w, &p[1].t);
    assert(wheel_next_ms(&w, WHEEL_SLOTS) == (int)WHEEL_SLOTS);
    tick_t far_due[3] = { now + WHEEL_SPAN + 1u, now + WHEEL_FAR_SPAN + 1u,
                          now + (1u << 30) };
    for (int i = 0; i < 3; i++) {
        struct timer_probe *q = &p[i + 1];
        timer_arm_at(&w, &q->t, far_due[i]);
        uint32_t turns = 0;
        while (!q->fired) {
            int n = wheel_next_ms(&w, WHEEL_SLOTS);
            assert(n > 0);
            assert((uint32_t)n <= (uint32_t)(far_due[i] - now));
            now += (uint32_t)n;
            wheel_advance(&w, now);
            turns++;
        }
        assert(now == far_due[i]);
        assert(turns < 300000u);
    }
    wheel_init(&w, 5000u);
    memset(&p[0], 0, sizeof p[0]);
    memset(&p[1], 0, sizeof p[1]);
    p[0].id = 0;
    p[1].id = 1;
    timer_init(&p[0].t, unit_record_timer);
    timer_init(&p[1].t, unit_record_timer);
    timer_arm_at(&w, &p[0].t, 5000u);
    timer_arm_at(&w, &p[1].t, 4990u);
    assert(wheel_next_ms(&w, 1000) == 1);
    g_nfired = 0;
    wheel_advance(&w, 5001u);
    assert(g_nfired == 2);
    wheel_init(&w, 5000u);
    timer_init(&p[0].t, unit_record_timer);
    timer_init(&p[1].t, unit_record_timer);
    timer_arm_at(&w, &p[0].t, 5000u + WHEEL_SPAN + 65u);
    timer_arm_at(&w, &p[1].t, 5000u + 200000u);
    timer_cancel(&w, &p[0].t);
    assert(wheel_next_ms(&w, (int)WHEEL_SLOTS) == (int)WHEEL_SLOTS);
    timer_cancel(&w, &p[1].t);
    wheel_init(&w, 5000u);
    timer_init(&p[0].t, unit_record_timer);
    timer_arm_at(&w, &p[0].t, 5000u + WHEEL_FAR_SPAN + 65u);
    timer_cancel(&w, &p[0].t);
    assert(wheel_next_ms(&w, (int)WHEEL_SLOTS) == (int)WHEEL_SLOTS);
}

static void test_timer_stall(void)
{
    struct wheel w;
    struct timer_probe p[5];
    tick_t now = 1000;
    wheel_init(&w, now);
    g_nfired = 0;
    for (int i = 0; i < 5; i++) {
        memset(&p[i], 0, sizeof p[i]);
        p[i].id = i;
        timer_init(&p[i].t, unit_record_timer);
    }
    timer_arm_at(&w, &p[0].t, now + 100);
    timer_arm_at(&w, &p[1].t, now + 50);
    timer_arm_at(&w, &p[2].t, now + 100);
    timer_arm_at(&w, &p[3].t, now + WHEEL_FAR_SPAN + 10u);
    timer_arm_at(&w, &p[4].t, now + 120);
    wheel_advance(&w, now + 200);
    assert(g_nfired == 4);
    assert(g_fired[0] == 1 && g_fired[1] == 2 && g_fired[2] == 0 && g_fired[3] == 4);
    assert(timer_armed(&p[3].t));
    wheel_advance(&w, now + WHEEL_FAR_SPAN + 10u);
    assert(p[3].fired == 1);
    wheel_init(&w, 0);
    g_nfired = 0;
    for (int i = 0; i < 3; i++) {
        memset(&p[i], 0, sizeof p[i]);
        p[i].id = i;
        timer_init(&p[i].t, unit_record_timer);
    }
    timer_arm_at(&w, &p[0].t, 6000);
    timer_arm_at(&w, &p[1].t, 4000);
    timer_arm_at(&w, &p[2].t, 5000);
    wheel_advance(&w, 7000);
    assert(g_nfired == 3);
    assert(g_fired[0] == 1 && g_fired[1] == 2 && g_fired[2] == 0);
}

struct timer_model_probe {
    struct timer t;
    int id;
};

struct timer_model_entry {
    int armed;
    tick_t due;
    unsigned long long order;
    uint32_t chain;
};

#define TIMER_MODEL_N 12

static struct wheel tmw;
static struct timer_model_probe tmp[TIMER_MODEL_N];
static struct timer_model_entry tmm[TIMER_MODEL_N];
static unsigned long long tmo_seq;
static int tmn_fired;
static unsigned long long tm_stat_fire, tm_stat_same, tm_stat_cancel, tm_stat_far,
    tm_stat_rest, tm_stat_chain;
static tick_t tm_target;
static tick_t tm_last_at;
static int tm_have_last;

static int model_pop(tick_t target)
{
    int best = -1;
    for (int i = 0; i < TIMER_MODEL_N; i++) {
        if (!tmm[i].armed || !tick_leq(tmm[i].due, target))
            continue;
        if (best < 0 || tick_lt(tmm[i].due, tmm[best].due) ||
            (tmm[i].due == tmm[best].due && tmm[i].order > tmm[best].order))
            best = i;
    }
    return best;
}

static void timer_model_fire(struct timer *t)
{
    struct timer_model_probe *q = (struct timer_model_probe *)t;
    int b = model_pop(tm_target);
    assert(b == q->id);
    assert(tmw.now == tmm[b].due);
    if (tm_have_last && tm_last_at == tmw.now)
        tm_stat_same++;
    tm_last_at = tmw.now;
    tm_have_last = 1;
    if (tmm[b].armed == 2)
        tm_stat_chain++;
    tmm[b].armed = 0;
    tm_stat_fire++;
    tmn_fired++;
    if (tmm[b].chain) {
        uint32_t d = tmm[b].chain;
        tmm[b].chain = 0;
        timer_arm(&tmw, &q->t, d);
        tmm[b].armed = 2;
        tmm[b].due = tm_target + d;
        tmm[b].order = ++tmo_seq;
    }
}

static uint32_t tm_rng = 2463534242u;

static uint32_t tm_rnd(void)
{
    tm_rng ^= tm_rng << 13;
    tm_rng ^= tm_rng >> 17;
    tm_rng ^= tm_rng << 5;
    return tm_rng;
}

static uint32_t tm_pick_delay(void)
{
    uint32_t k = tm_rnd() % 100u;
    if (k < 40)
        return 1u + tm_rnd() % 200u;
    if (k < 60)
        return 1u + (tm_rnd() % 40u) * 64u;
    if (k < 80)
        return 3900u + tm_rnd() % 400u;
    if (k < 92)
        return 4000u + tm_rnd() % 300000u;
    if (k < 97)
        return 261000u + tm_rnd() % 2500u;
    return 1u + tm_rnd() % (1u << 30);
}

#define SLOTS 6000

static uint32_t slab_rng = 2463534242u;
static uint32_t rnd(void)
{
    slab_rng ^= slab_rng << 13;
    slab_rng ^= slab_rng >> 17;
    slab_rng ^= slab_rng << 5;
    return slab_rng;
}

static void slab_run(size_t objsize, unsigned long steps)
{
    struct slab s;
    static unsigned char *held[SLOTS];
    static unsigned char mark[SLOTS];
    memset(held, 0, sizeof held);
    slab_init(&s, objsize);
    size_t live = 0, peak_live = 0, peak_bytes = 0;
    unsigned long frees = 0, allocs = 0, shrinks = 0;
    size_t last = 0;
    for (unsigned long step = 0; step < steps; step++) {
        unsigned phase = (unsigned)((step * 8u) / steps);
        unsigned bias = (phase % 2u == 0) ? 70u : 30u;
        size_t i = rnd() % SLOTS;
        if (rnd() % 100u < bias) {
            if (!held[i]) {
                held[i] = slab_alloc(&s, s.objsize);
                for (size_t k = 0; k < s.objsize; k++)
                    assert(held[i][k] == 0);
                mark[i] = (unsigned char)(1u + rnd() % 255u);
                memset(held[i], mark[i], s.objsize);
                live++;
                allocs++;
            }
        } else if (held[i]) {
            for (size_t k = 0; k < s.objsize; k++)
                assert(held[i][k] == mark[i]);
            slab_free(&s, held[i]);
            held[i] = NULL;
            live--;
            frees++;
        }
        assert(s.live == live);
        size_t bytes = slab_held_bytes(&s);
        if (!arena_passthrough()) {
            size_t need = (live + s.per_chunk - 1) / s.per_chunk;
            assert(bytes >= need * SLAB_CHUNK_BYTES);
            assert(bytes % SLAB_CHUNK_BYTES == 0);
        } else {
            assert(bytes == live * s.objsize);
        }
        if (bytes < last)
            shrinks++;
        last = bytes;
        if (live > peak_live)
            peak_live = live;
        if (bytes > peak_bytes)
            peak_bytes = bytes;
    }
    for (size_t i = 0; i < SLOTS; i++)
        if (held[i]) {
            for (size_t k = 0; k < s.objsize; k++)
                assert(held[i][k] == mark[i]);
            slab_free(&s, held[i]);
        }
    size_t end = slab_held_bytes(&s);
    if (!arena_passthrough())
        assert(end == SLAB_CHUNK_BYTES);
    else
        assert(end == 0);
    slab_destroy(&s);
}

static uint32_t buf_rng = 88172645u;
static uint32_t buf_rnd(void)
{
    buf_rng ^= buf_rng << 13;
    buf_rng ^= buf_rng >> 17;
    buf_rng ^= buf_rng << 5;
    return buf_rng;
}

#define BUF_MODEL_MAX (1u << 20)

static void buf_run(unsigned long steps, size_t most, size_t piece, unsigned long *grown, unsigned long *moved,
                    unsigned long *emptied)
{
    struct buf b;
    static unsigned char model[BUF_MODEL_MAX];
    static unsigned char chunk[70000];
    size_t have = 0;
    unsigned char next = 1;
    buf_init(&b);
    assert(buf_avail(&b) == 0);
    assert(buf_head(&b) == NULL);
    for (unsigned long step = 0; step < steps; step++) {
        unsigned kind = buf_rnd() % 100u;
        if (kind < 50u) {
            size_t n = buf_rnd() % piece;
            if (have + n > most)
                n = most - have;
            for (size_t i = 0; i < n; i++)
                chunk[i] = next++;
            size_t cap = b.cap;
            size_t off = b.off;
            assert(buf_append(&b, chunk, n) == 0);
            memcpy(model + have, chunk, n);
            have += n;
            if (b.cap != cap)
                (*grown)++;
            else if (off && b.off == 0 && have > n)
                (*moved)++;
        } else if (kind < 96u) {
            size_t n = buf_rnd() % 16u == 0 ? have + buf_rnd() % 3u : buf_rnd() % piece;
            size_t take = n > have ? have : n;
            buf_consume(&b, n);
            memmove(model, model + take, have - take);
            have -= take;
            if (have == 0) {
                assert(b.off == 0 && b.len == 0);
                (*emptied)++;
            }
        } else if (kind < 98u) {
            buf_compact(&b);
            assert(b.off == 0);
        } else {
            size_t extra = buf_rnd() % piece;
            assert(buf_reserve(&b, extra) == 0);
            assert(b.cap - b.len >= extra);
        }
        assert(buf_avail(&b) == have);
        assert(b.off <= b.len && b.len <= b.cap);
        if (have)
            assert(memcmp(buf_head(&b), model, have) == 0);
    }
    buf_free(&b);
    assert(b.data == NULL && b.cap == 0);
}

static void test_buf_model(unsigned long steps)
{
    unsigned long grown = 0, moved = 0, emptied = 0;
    buf_run(steps, 3000, 300, &grown, &moved, &emptied);
    assert(moved >= 200 && emptied >= 1000);
    grown = moved = emptied = 0;
    buf_run(steps / 4, BUF_MODEL_MAX, 70000, &grown, &moved, &emptied);
    assert(grown >= 4 && emptied >= 100);
}

static void test_slab_spare(void)
{
    struct slab s;
    slab_init(&s, 64);
    if (!arena_passthrough()) {
        size_t n = s.per_chunk;
        void **held = calloc(n + 1, sizeof *held);
        for (size_t i = 0; i < n; i++)
            held[i] = slab_alloc(&s, 64);
        assert(slab_held_bytes(&s) == SLAB_CHUNK_BYTES);
        held[n] = slab_alloc(&s, 64);
        assert(slab_held_bytes(&s) == 2 * SLAB_CHUNK_BYTES);
        slab_free(&s, held[n]);
        assert(slab_held_bytes(&s) == 2 * SLAB_CHUNK_BYTES);
        for (size_t i = 0; i < n; i++)
            slab_free(&s, held[i]);
        assert(slab_held_bytes(&s) == SLAB_CHUNK_BYTES);
        void *p = slab_alloc(&s, 64);
        assert(slab_held_bytes(&s) == SLAB_CHUNK_BYTES);
        slab_free(&s, p);
        assert(slab_held_bytes(&s) == SLAB_CHUNK_BYTES);
        free(held);
    }
    slab_destroy(&s);
}

static void test_credit_pause(void)
{
    struct credit c;
    credit_init(&c, CREDIT_UNLIMITED);
    assert(credit_available(&c));
    credit_pause(&c);
    assert(!credit_available(&c));
    assert(credit_report(&c) == CREDIT_UNLIMITED);
    credit_resume(&c);
    assert(credit_available(&c));
    credit_init(&c, 3);
    credit_pause(&c);
    assert(!credit_available(&c));
    assert(credit_report(&c) == 3);
    credit_resume(&c);
    assert(credit_available(&c));
    credit_init(&c, CREDIT_UNLIMITED);
    assert(credit_grant(&c, 7) == 0);
    assert(credit_report(&c) == CREDIT_UNLIMITED);
    credit_init(&c, 3);
    assert(credit_grant(&c, CREDIT_MAX) == 0);
    assert(credit_report(&c) == CREDIT_MAX);
    assert(credit_grant(&c, CREDIT_MAX + 1u) == -1);
    assert(credit_report(&c) == CREDIT_MAX);
}

static void test_slab_model(void)
{
    unsigned long steps = 200000ul;
    slab_run(48, steps);
    slab_run(64, steps);
    slab_run(128, steps);
    slab_run(256, steps);
    slab_run(1, steps);
}

static void test_timer_model(void)
{
    tick_t now = (tick_t)(0u - 5000u);
    wheel_init(&tmw, now);
    memset(tmm, 0, sizeof tmm);
    tmo_seq = 0;
    tm_stat_fire = tm_stat_same = tm_stat_cancel = 0;
    tm_stat_far = tm_stat_rest = tm_stat_chain = 0;
    for (int i = 0; i < TIMER_MODEL_N; i++) {
        tmp[i].id = i;
        timer_init(&tmp[i].t, timer_model_fire);
    }
    for (int step = 0; step < 200000; step++) {
        uint32_t c = tm_rnd() % 100u;
        int i = (int)(tm_rnd() % TIMER_MODEL_N);
        if (c < 45) {
            uint32_t d = tm_pick_delay();
            if (tm_rnd() % 4u == 0) {
                int j = (int)(tm_rnd() % TIMER_MODEL_N);
                if (tmm[j].armed)
                    d = (uint32_t)(tmm[j].due - now);
                if (d == 0 || d > (1u << 30))
                    d = 1;
            }
            timer_arm_at(&tmw, &tmp[i].t, now + d);
            tmm[i].armed = 1;
            tmm[i].due = now + d;
            tmm[i].order = ++tmo_seq;
            tmm[i].chain = (tm_rnd() % 8u == 0) ? 1u + tm_rnd() % 300u : 0;
            if (d > WHEEL_SPAN)
                tm_stat_far++;
            if (d > WHEEL_FAR_SPAN)
                tm_stat_rest++;
        } else if (c < 60) {
            if (tmm[i].armed)
                tm_stat_cancel++;
            timer_cancel(&tmw, &tmp[i].t);
            tmm[i].armed = 0;
            tmm[i].chain = 0;
        } else {
            uint32_t k = tm_rnd() % 100u;
            uint32_t delta = k < 60 ? 1u + tm_rnd() % 300u :
                             k < 85 ? 1u + tm_rnd() % 9000u :
                             k < 97 ? 1u + tm_rnd() % 600000u :
                             1u + tm_rnd() % (1u << 29);
            int have = 0;
            tick_t first = 0;
            for (int j = 0; j < TIMER_MODEL_N; j++)
                if (tmm[j].armed && (!have || tick_lt(tmm[j].due, first))) {
                    first = tmm[j].due;
                    have = 1;
                }
            int nx = wheel_next_ms(&tmw, 1000);
            if (!have) {
                assert(nx == 1000);
            } else {
                uint32_t gap = (uint32_t)(first - now);
                assert(nx > 0 || gap == 0);
                assert((uint32_t)nx <= gap);
                int all_near = 1;
                for (int j = 0; j < TIMER_MODEL_N; j++)
                    if (tmm[j].armed && (uint32_t)(tmm[j].due - now) > WHEEL_SPAN)
                        all_near = 0;
                if (gap <= 1000u && all_near)
                    assert((uint32_t)nx == gap);
            }
            tick_t target = now + delta;
            tmn_fired = 0;
            tm_target = target;
            tm_have_last = 0;
            wheel_advance(&tmw, target);
            assert(model_pop(target) < 0);
            for (int j = 0; j < TIMER_MODEL_N; j++)
                assert((timer_armed(&tmp[j].t) ? 1 : 0) == (tmm[j].armed ? 1 : 0));
            now = target;
            assert(tmw.now == now);
        }
    }
    assert(tm_stat_fire >= 50000);
    assert(tm_stat_same >= 1500);
    assert(tm_stat_cancel >= 5000);
    assert(tm_stat_far >= 20000);
    assert(tm_stat_rest >= 5000);
    assert(tm_stat_chain >= 5000);
}

static void test_credit(void)
{
    struct credit c;
    credit_init(&c, 2);
    assert(credit_available(&c));
    credit_take(&c);
    credit_take(&c);
    assert(!credit_available(&c));
    assert(credit_grant(&c, 3) == 0);
    assert(credit_report(&c) == 3);
    credit_pause(&c);
    assert(!credit_available(&c));
    credit_resume(&c);
    assert(credit_available(&c));
    credit_init(&c, CREDIT_UNLIMITED);
    credit_take(&c);
    assert(credit_available(&c));
}

static void test_frame_codec(void)
{
    unsigned char buf[16] = { 0 };
    struct frame f;
    size_t used = 0;
    buf[3] = 0;
    buf[4] = FT_PING;
    buf[5] = 0;
    buf[6] = 0;
    buf[7] = 7;
    assert(frame_parse(buf, 8, &f, &used) == FRAME_READY);
    assert(f.type == FT_PING && f.link == 7 && used == 8);
    buf[3] = 4;
    assert(frame_parse(buf, 8, &f, &used) == FRAME_INCOMPLETE);
    buf[0] = 0xff;
    buf[1] = 0xff;
    buf[2] = 0xff;
    buf[3] = 0xff;
    assert(frame_parse(buf, 8, &f, &used) == FRAME_BAD);
}

static void test_config_parser(void)
{
    struct config c;
    char err[128];
    const char *path = "brimq-unit.conf";
    FILE *f = fopen(path, "w");
    assert(f);
    fputs("listen 127.0.0.1:9999\n", f);
    fputs("max_window 512\n", f);
    fputs("idle_timeout_ms 0\n", f);
    fputs("keepalive_ms 500\n", f);
    fputs("soft_output_bytes 8192\n", f);
    fputs("hard_output_bytes 65536\n", f);
    fputs("tenant alpha tok 4 8\n", f);
    fputs("queue alpha work 16 0 1024\n", f);
    fclose(f);
    config_defaults(&c);
    assert(config_load(&c, path, err, sizeof err) == 0);
    assert(c.listen_port == 9999);
    assert(c.max_window == 512);
    assert(c.keepalive_ms == 500);
    assert(c.soft_output_bytes == 8192);
    assert(c.hard_output_bytes == 65536);
    assert(c.ntenants == 1 && c.nqueues == 1);
    const struct config_tenant *t = config_tenant(&c, "alpha");
    assert(t && t->max_connections == 4 && t->max_links == 8);
    const struct config_queue *q = config_queue(&c, "alpha", "work");
    assert(q && q->max_depth == 16 && q->max_bytes == 1024);
    config_free(&c);
    uint32_t good[] = { 0u, 1024u, 1u << 30 };
    for (size_t i = 0; i < ARRAY_LEN(good); i++) {
        f = fopen(path, "w");
        assert(f);
        fputs("tenant alpha tok 4 8\n", f);
        fprintf(f, "queue alpha work 16 0 %u\n", good[i]);
        fclose(f);
        config_defaults(&c);
        assert(config_load(&c, path, err, sizeof err) == 0);
        config_free(&c);
    }
    uint32_t bad[] = { 1023u, (1u << 30) + 1u };
    for (size_t i = 0; i < ARRAY_LEN(bad); i++) {
        f = fopen(path, "w");
        assert(f);
        fputs("tenant alpha tok 4 8\n", f);
        fprintf(f, "queue alpha work 16 0 %u\n", bad[i]);
        fclose(f);
        config_defaults(&c);
        assert(config_load(&c, path, err, sizeof err) < 0);
        config_free(&c);
    }
    f = fopen(path, "w");
    assert(f);
    fputs("max_window 0\n", f);
    fclose(f);
    config_defaults(&c);
    assert(config_load(&c, path, err, sizeof err) < 0);
    config_free(&c);
    f = fopen(path, "w");
    assert(f);
    fputs("soft_output_bytes 65536\n", f);
    fputs("hard_output_bytes 8192\n", f);
    fclose(f);
    config_defaults(&c);
    assert(config_load(&c, path, err, sizeof err) < 0);
    config_free(&c);
    remove(path);
}

struct dedup_model {
    uint32_t base;
    uint32_t top;
    int started;
    unsigned char published[4096];
};

static void model_reset(struct dedup_model *m)
{
    memset(m, 0, sizeof *m);
}

static int model_assert(const struct dedup_model *m, uint32_t seq)
{
    if (!m->started)
        return DEDUP_NEW;
    if (seq == m->top)
        return DEDUP_DUPLICATE;
    if ((int32_t)(seq - m->top) < 0) {
        int32_t off = (int32_t)(seq - m->base);
        if (off < 0)
            return DEDUP_STALE;
        return m->published[off] ? DEDUP_DUPLICATE : DEDUP_NEW;
    }
    return DEDUP_NEW;
}

static void model_record(struct dedup_model *m, uint32_t seq)
{
    if (!m->started) {
        m->started = 1;
        m->base = m->top = seq;
        m->published[0] = 1;
        return;
    }
    if ((int32_t)(seq - m->top) < 0) {
        int32_t off = (int32_t)(seq - m->base);
        if (off >= 0)
            m->published[off] = 1;
        return;
    }
    if (seq == m->top)
        return;
    if ((uint32_t)(seq - m->base) >= 4096u) {
        uint32_t next_base = seq - 4095u;
        unsigned char shifted[4096];
        memset(shifted, 0, sizeof shifted);
        for (uint32_t i = 0; i < 4096u; i++) {
            uint32_t value = next_base + i;
            if (value <= m->top) {
                int32_t off = (int32_t)(value - m->base);
                if (off >= 0 && off < 4096)
                    shifted[i] = m->published[off];
            }
        }
        memcpy(m->published, shifted, sizeof shifted);
        m->base = next_base;
    }
    m->top = seq;
    m->published[seq - m->base] = 1;
}

static uint32_t model_next(struct dedup_model *m, uint32_t rng)
{
    uint32_t choice = rng % 10u;
    if (choice < 7u || !m->started)
        return m->top + 1u;
    if (choice == 7u)
        return m->top - (rng >> 8) % 200u;
    if (choice == 8u)
        return m->base - (rng >> 8) % 50u;
    uint32_t move = (rng >> 8) % 3u;
    if (move == 0)
        return m->top + 4088u + (rng >> 16) % 16u;
    if (move == 1)
        return m->top + 5000u + (rng >> 16) % 10000u;
    return m->base + (rng >> 16) % 60u;
}

static void test_dedup_run(uint32_t initial, int steps)
{
    struct dedup d;
    struct dedup_model m;
    dedup_init(&d);
    model_reset(&m);
    m.top = initial - 1u;
    uint32_t rng = initial ^ 0x9e3779b9u;
    for (int i = 0; i < steps; i++) {
        rng = rng * 1664525u + 1013904223u;
        uint32_t seq = model_next(&m, rng);
        int want = model_assert(&m, seq);
        assert(dedup_check(&d, seq) == want);
        if (want == DEDUP_NEW) {
            model_record(&m, seq);
            dedup_record(&d, seq);
        }
    }
}

static void test_dedup_model(void)
{
    test_dedup_run(0, 100000);
    test_dedup_run(0xFFFFF000u, 100000);
}

static void buf_seed(struct buf *b, size_t cap, size_t off, size_t len)
{
    buf_init(b);
    b->data = xmalloc(cap);
    b->cap = cap;
    b->off = off;
    b->len = len;
    for (size_t i = 0; i < len; i++)
        b->data[i] = (unsigned char)(0xa0u + (unsigned)i);
}

static void test_writer_compaction(void)
{
    struct writer w;
    struct buf b;
    unsigned char expect[64];
    unsigned char head[8] = { 0, 0, 0, 4, FT_OK, 0, 0, 7 };

    buf_seed(&b, 24, 16, 20);
    memcpy(expect, b.data + 16, 4);
    memcpy(expect + 4, head, 8);
    expect[12] = 0x11;
    expect[13] = 0x22;
    expect[14] = 0x33;
    expect[15] = 0x44;
    assert(wr_begin(&w, &b, FT_OK, 0, 7) == 0);
    wr_u32(&w, 0x11223344u);
    assert(wr_end(&w) == 0);
    assert(buf_avail(&b) == 16);
    assert(memcmp(buf_head(&b), expect, 16) == 0);
    buf_free(&b);

    unsigned char payload[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };
    buf_seed(&b, 32, 8, 20);
    memcpy(expect, b.data + 8, 12);
    memcpy(expect + 12, head, 8);
    expect[12] = 0;
    expect[13] = 0;
    expect[14] = 0;
    expect[15] = 8;
    memcpy(expect + 20, payload, 8);
    assert(wr_begin(&w, &b, FT_OK, 0, 7) == 0);
    wr_bytes(&w, payload, sizeof payload);
    assert(wr_end(&w) == 0);
    assert(buf_avail(&b) == 28);
    assert(memcmp(buf_head(&b), expect, 28) == 0);
    buf_free(&b);

    buf_seed(&b, 16, 4, 15);
    memcpy(expect, b.data + 4, 11);
    memcpy(expect + 11, head, 8);
    expect[19] = 0xaa;
    expect[20] = 0xbb;
    expect[21] = 0xcc;
    expect[22] = 0xdd;
    assert(wr_begin(&w, &b, FT_OK, 0, 7) == 0);
    wr_u32(&w, 0xaabbccddu);
    assert(wr_end(&w) == 0);
    assert(b.cap >= 32);
    assert(buf_avail(&b) == 23);
    assert(memcmp(buf_head(&b), expect, 23) == 0);
    buf_free(&b);

    unsigned char *big = xmalloc(PROTO_MAX_FRAME + 1);
    memset(big, 0x5a, PROTO_MAX_FRAME + 1);
    buf_seed(&b, 64, 16, 40);
    memcpy(expect, b.data + 16, 24);
    assert(wr_begin(&w, &b, FT_OK, 0, 7) == 0);
    wr_bytes(&w, big, PROTO_MAX_FRAME + 1);
    assert(wr_end(&w) < 0);
    b.len = w.start;
    assert(buf_avail(&b) == 24);
    assert(memcmp(buf_head(&b), expect, 24) == 0);
    buf_free(&b);
    free(big);
}

int main(void)
{
    test_empty();
    test_merge_and_wrap();
    test_capacity();
    test_many_ranges();
    test_dedup_window();
    test_dedup_model();
    test_timer_wheel();
    test_timer_far();
    test_timer_next();
    test_timer_stall();
    test_timer_model();
    test_slab_model();
    test_buf_model(100000);
    test_slab_spare();
    test_credit_pause();
    test_credit();
    test_frame_codec();
    test_writer_compaction();
    test_config_parser();
    puts("unit tests passed");
    return 0;
}
