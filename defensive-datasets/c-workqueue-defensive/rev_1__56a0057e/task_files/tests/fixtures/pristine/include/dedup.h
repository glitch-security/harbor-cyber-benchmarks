#ifndef BRIMQ_DEDUP_H
#define BRIMQ_DEDUP_H

#include <stdint.h>
#include "proto.h"

enum dedup_verdict {
    DEDUP_NEW = 0,
    DEDUP_DUPLICATE = 1,
    DEDUP_STALE = 2,
};

struct dedup {
    uint32_t base;
    uint32_t top;
    int started;
    uint64_t bits[PROTO_DEDUP_WINDOW / 64];
};

void dedup_init(struct dedup *d);
int dedup_check(const struct dedup *d, uint32_t seq);
void dedup_record(struct dedup *d, uint32_t seq);

#endif
