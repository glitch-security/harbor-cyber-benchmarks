#include <credit.h>

void credit_init(struct credit *c, uint32_t initial)
{
    if (initial == CREDIT_UNLIMITED) {
        c->initial = CREDIT_UNLIMITED;
        c->avail = CREDIT_UNLIMITED;
    } else {
        c->initial = initial > CREDIT_MAX ? CREDIT_MAX : initial;
        c->avail = c->initial;
    }
    c->paused = 0;
    c->granted = 0;
    c->used = 0;
}

int credit_grant(struct credit *c, uint32_t n)
{
    if (n > CREDIT_MAX)
        return -1;
    if (c->initial == CREDIT_UNLIMITED) {
        c->granted += n;
        return 0;
    }
    uint64_t want = (uint64_t)c->avail + n;
    if (want > CREDIT_MAX)
        want = CREDIT_MAX;
    c->avail = (uint32_t)want;
    c->granted += n;
    return 0;
}

int credit_available(const struct credit *c)
{
    if (c->paused)
        return 0;
    return c->initial == CREDIT_UNLIMITED || c->avail > 0;
}

void credit_take(struct credit *c)
{
    if (c->initial == CREDIT_UNLIMITED)
        return;
    if (c->avail > 0)
        c->avail--;
    c->used++;
}

uint32_t credit_report(const struct credit *c)
{
    return c->initial == CREDIT_UNLIMITED ? CREDIT_UNLIMITED : c->avail;
}

void credit_pause(struct credit *c)
{
    c->paused = 1;
}

void credit_resume(struct credit *c)
{
    c->paused = 0;
}
