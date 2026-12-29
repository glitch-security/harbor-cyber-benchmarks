#include <string.h>

#include <dedup.h>

#define DEDUP_BITS (PROTO_DEDUP_WINDOW)

static uint32_t dedup_slot(uint32_t seq)
{
    return seq % DEDUP_BITS;
}

static int dedup_bit(const struct dedup *d, uint32_t seq)
{
    uint32_t bit = dedup_slot(seq);
    return (int)((d->bits[bit / 64u] >> (bit % 64u)) & 1u);
}

static void dedup_set(struct dedup *d, uint32_t seq)
{
    uint32_t bit = dedup_slot(seq);
    d->bits[bit / 64u] |= (uint64_t)1u << (bit % 64u);
}

static void dedup_forget(struct dedup *d, uint32_t first, uint32_t last)
{
    if ((uint32_t)(last - first) >= DEDUP_BITS) {
        memset(d->bits, 0, sizeof d->bits);
        return;
    }
    for (uint32_t seq = first;; seq++) {
        uint32_t bit = dedup_slot(seq);
        d->bits[bit / 64u] &= ~((uint64_t)1u << (bit % 64u));
        if (seq == last)
            break;
    }
}

void dedup_init(struct dedup *d)
{
    memset(d, 0, sizeof *d);
}

int dedup_check(const struct dedup *d, uint32_t seq)
{
    if (!d->started)
        return DEDUP_NEW;
    uint32_t forward = seq - d->top;
    if (forward == 0)
        return DEDUP_DUPLICATE;
    if (forward >= 0x80000000u) {
        int32_t behind = (int32_t)(seq - d->base);
        if (behind < 0)
            return DEDUP_STALE;
        return dedup_bit(d, seq) ? DEDUP_DUPLICATE : DEDUP_NEW;
    }
    return DEDUP_NEW;
}

void dedup_record(struct dedup *d, uint32_t seq)
{
    if (!d->started) {
        d->started = 1;
        d->base = seq;
        d->top = seq;
        dedup_set(d, seq);
        return;
    }
    uint32_t forward = seq - d->top;
    if (forward == 0)
        return;
    if (forward >= 0x80000000u) {
        if ((int32_t)(seq - d->base) < 0)
            return;
        dedup_set(d, seq);
        return;
    }
    if ((uint32_t)(seq - d->base) >= DEDUP_BITS) {
        uint32_t next_base = seq - (DEDUP_BITS - 1u);
        dedup_forget(d, d->base, next_base - 1u);
        d->base = next_base;
    }
    d->top = seq;
    dedup_set(d, seq);
}
