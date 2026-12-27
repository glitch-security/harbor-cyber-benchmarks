#ifndef BRIMQ_VALIDATE_H
#define BRIMQ_VALIDATE_H

#include <stddef.h>
#include <stdint.h>

struct link;
struct link_params;
struct settle_frame;
struct reader;

int validate_open(struct reader *r, struct link_params *p, const unsigned char **qname, size_t *qlen, uint32_t max_window);
int validate_settle(const struct link *l, struct reader *r, uint8_t type, struct settle_frame *f);
int validate_touch(const struct link *l, struct reader *r, struct settle_frame *f);
int validate_timer_ms(uint32_t ms, int allow_zero);

#endif
