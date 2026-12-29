#ifndef BRIMQ_CREDIT_H
#define BRIMQ_CREDIT_H

#include <stdint.h>

#define CREDIT_UNLIMITED 0xffffffffu
#define CREDIT_MAX       0x7fffffffu

struct credit {
    uint32_t avail;
    uint32_t initial;
    int paused;
    uint64_t granted;
    uint64_t used;
};

void credit_init(struct credit *c, uint32_t initial);
int credit_grant(struct credit *c, uint32_t n);
int credit_available(const struct credit *c);
void credit_take(struct credit *c);
uint32_t credit_report(const struct credit *c);
void credit_pause(struct credit *c);
void credit_resume(struct credit *c);

#endif
