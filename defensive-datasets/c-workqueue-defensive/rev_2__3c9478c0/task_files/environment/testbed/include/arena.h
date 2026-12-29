#ifndef BRIMQ_ARENA_H
#define BRIMQ_ARENA_H

#include <stddef.h>

struct arena;

struct arena *arena_new(size_t size);
void *arena_alloc(struct arena *a, size_t n);
void arena_free(struct arena *a);
int arena_passthrough(void);

#endif
