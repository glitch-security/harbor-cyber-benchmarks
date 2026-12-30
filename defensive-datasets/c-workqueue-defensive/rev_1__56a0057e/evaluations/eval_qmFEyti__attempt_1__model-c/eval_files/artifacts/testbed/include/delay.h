#ifndef BRIMQ_DELAY_H
#define BRIMQ_DELAY_H

#include <stdint.h>
#include "timer.h"

struct msg;
struct queue;

struct delayed {
    struct msg *m;
    struct queue *q;
    struct timer t;
    struct delayed *next;
    struct delayed **pprev;
};

void delay_hold(struct queue *q, struct msg *m, uint32_t delay_ms);
void delay_release_all(struct queue *q);

#endif
