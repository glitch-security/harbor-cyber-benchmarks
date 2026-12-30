#ifndef BRIMQ_TXN_H
#define BRIMQ_TXN_H

#include <stdint.h>
#include "proto.h"
#include "tag.h"
#include "timer.h"

struct link;

struct settle_range {
    tag_t first;
    tag_t last;
};

struct settle_frame {
    uint8_t type;
    uint8_t nranges;
    uint32_t delay_ms;
    struct settle_range r[PROTO_MAX_RANGES];
};

struct txn {
    struct link *link;
    uint32_t nframes;
    tag_t start_next;
    struct timer t;
    struct settle_frame frames[PROTO_TXN_MAX_FRAMES];
};

int txn_begin(struct link *l);
int txn_hold(struct link *l, const struct settle_frame *f);
int txn_commit(struct link *l);
void txn_abort(struct link *l);
void txn_note_delivery(struct link *l);
int txn_open(const struct link *l);
uint32_t txn_held(const struct link *l);
int settle_frame_apply(struct link *l, const struct settle_frame *f);
void txn_timeout_fire(struct timer *t);

#endif
