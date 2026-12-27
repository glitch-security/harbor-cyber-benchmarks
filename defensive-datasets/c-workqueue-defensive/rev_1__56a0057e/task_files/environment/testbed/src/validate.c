#include <validate.h>

#include <credit.h>
#include <frame.h>
#include <link.h>
#include <proto.h>
#include <txn.h>
#include <util.h>

int validate_timer_ms(uint32_t ms, int allow_zero)
{
    if (ms == 0)
        return allow_zero;
    return ms >= PROTO_MIN_TIMER_MS && ms <= PROTO_MAX_TIMER_MS;
}

int validate_open(struct reader *r, struct link_params *p, const unsigned char **qname, size_t *qlen, uint32_t max_window)
{
    const unsigned char *name = rd_short_string(r, qlen);
    if (r->bad || !name_is_valid((const char *)name, *qlen))
        return E_MALFORMED;
    uint8_t role = rd_u8(r);
    uint32_t window = rd_u32(r);
    uint32_t vis = rd_u32(r);
    uint32_t txn_timeout = rd_u32(r);
    uint32_t credit = rd_u32(r);
    if (!rd_done(r))
        return E_MALFORMED;
    if (role != ROLE_PRODUCER && role != ROLE_CONSUMER)
        return E_ROLE;
    if (window == 0 || window > max_window)
        return E_LIMIT;
    if (!validate_timer_ms(vis, 0) || !validate_timer_ms(txn_timeout, 0))
        return E_LIMIT;
    if (credit > CREDIT_MAX)
        return E_LIMIT;
    p->role = role;
    p->window = window;
    p->visibility_ms = vis;
    p->txn_timeout_ms = txn_timeout;
    p->credit = credit;
    *qname = name;
    return 0;
}

static int validate_range_set(const struct link *l, struct reader *r, uint8_t *count, uint32_t *first, uint32_t *last)
{
    uint8_t n = rd_u8(r);
    if (r->bad || n == 0 || n > PROTO_MAX_RANGES)
        return E_MALFORMED;
    *count = n;
    for (uint8_t i = 0; i < n; i++) {
        first[i] = rd_u32(r);
        last[i] = rd_u32(r);
        if (r->bad)
            return E_MALFORMED;
    }
    for (uint8_t i = 0; i < n; i++) {
        if (tag_gt(first[i], last[i]))
            return E_RANGE_ORDER;
        if (tag_geq(last[i], l->next))
            return E_UNDELIVERED;
        if (tag_lt(first[i], l->floor)) {
            uint32_t dist = l->floor - first[i];
            if (dist > PROTO_LOOKBACK_LIMIT)
                return E_LOOKBACK;
        }
    }
    return 0;
}

int validate_settle(const struct link *l, struct reader *r, uint8_t type, struct settle_frame *f)
{
    uint32_t first[PROTO_MAX_RANGES];
    uint32_t last[PROTO_MAX_RANGES];
    uint8_t n = 0;
    int rc = validate_range_set(l, r, &n, first, last);
    if (rc)
        return rc;
    f->type = type;
    f->nranges = n;
    f->delay_ms = 0;
    if (type == FT_NACK) {
        f->delay_ms = rd_u32(r);
        if (r->bad || !validate_timer_ms(f->delay_ms, 1))
            return E_LIMIT;
    }
    if (!rd_done(r))
        return E_MALFORMED;
    for (uint8_t i = 0; i < n; i++) {
        f->r[i].first = first[i];
        f->r[i].last = last[i];
    }
    return 0;
}

int validate_touch(const struct link *l, struct reader *r, struct settle_frame *f)
{
    uint32_t lo[PROTO_MAX_RANGES];
    uint32_t hi[PROTO_MAX_RANGES];
    uint8_t n = 0;
    int rc = validate_range_set(l, r, &n, lo, hi);
    if (rc)
        return rc;
    uint32_t extend = rd_u32(r);
    if (r->bad || !validate_timer_ms(extend, 0))
        return E_LIMIT;
    if (!rd_done(r))
        return E_MALFORMED;
    f->type = FT_TOUCH;
    f->nranges = n;
    f->delay_ms = extend;
    for (uint8_t i = 0; i < n; i++) {
        f->r[i].first = lo[i];
        f->r[i].last = hi[i];
    }
    return 0;
}
