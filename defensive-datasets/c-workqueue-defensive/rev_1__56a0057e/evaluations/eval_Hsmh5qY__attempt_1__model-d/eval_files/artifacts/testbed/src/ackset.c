#include <string.h>

#include <ackset.h>

size_t ackset_bytes(uint32_t cap)
{
    return sizeof(struct ackset) + (size_t)cap * sizeof(struct tagrange);
}

void ackset_init(struct ackset *s, uint32_t cap)
{
    s->n = 0;
    s->cap = cap;
}

static size_t ackset_lower(const struct ackset *s, tag_t lo)
{
    size_t a = 0, b = s->n;
    while (a < b) {
        size_t m = a + (b - a) / 2;
        if (tag_lt(s->r[m].hi + 1, lo)) a = m + 1; else b = m;
    }
    return a;
}

static size_t ackset_upper(const struct ackset *s, tag_t hi)
{
    size_t a = 0, b = s->n;
    while (a < b) {
        size_t m = a + (b - a) / 2;
        if (tag_gt(s->r[m].lo, hi + 1)) b = m; else a = m + 1;
    }
    return a;
}

int ackset_add(struct ackset *s, tag_t lo, tag_t hi)
{
    size_t i = ackset_lower(s, lo);
    size_t j = ackset_upper(s, hi);
    size_t absorbed = j - i;

    if (absorbed == 0) {
        if (s->n == s->cap) return -1;
        memmove(&s->r[i + 1], &s->r[i], (s->n - i) * sizeof s->r[0]);
        s->n++;
    } else {
        if (tag_lt(s->r[i].lo, lo))     lo = s->r[i].lo;
        if (tag_gt(s->r[j - 1].hi, hi)) hi = s->r[j - 1].hi;
        memmove(&s->r[i + 1], &s->r[j], (s->n - j) * sizeof s->r[0]);
        s->n -= (uint32_t)(absorbed - 1);
    }
    s->r[i].lo = lo;
    s->r[i].hi = hi;
    return 0;
}

int ackset_contains(const struct ackset *s, tag_t t)
{
    size_t a = 0, b = s->n;
    while (a < b) {
        size_t m = a + (b - a) / 2;
        if (tag_lt(s->r[m].hi, t))
            a = m + 1;
        else if (tag_gt(s->r[m].lo, t))
            b = m;
        else
            return 1;
    }
    return 0;
}

void ackset_pop_front(struct ackset *s)
{
    if (s->n == 0)
        return;
    memmove(&s->r[0], &s->r[1], (s->n - 1) * sizeof s->r[0]);
    s->n--;
}
