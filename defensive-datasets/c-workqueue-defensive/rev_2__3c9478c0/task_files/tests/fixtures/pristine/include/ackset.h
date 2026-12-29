#ifndef BRIMQ_ACKSET_H
#define BRIMQ_ACKSET_H

#include <stddef.h>
#include <stdint.h>
#include "tag.h"

struct tagrange { tag_t lo, hi; };
struct ackset   { uint32_t n, cap; struct tagrange r[]; };

size_t ackset_bytes(uint32_t cap);
void ackset_init(struct ackset *s, uint32_t cap);
int ackset_add(struct ackset *s, tag_t lo, tag_t hi);
int ackset_contains(const struct ackset *s, tag_t t);
void ackset_pop_front(struct ackset *s);

#endif
