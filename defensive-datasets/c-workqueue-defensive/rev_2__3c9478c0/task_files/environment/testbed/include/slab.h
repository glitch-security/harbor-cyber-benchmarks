#ifndef BRIMQ_SLAB_H
#define BRIMQ_SLAB_H

#include <stddef.h>

#define SLAB_CHUNK_BYTES 16384u

struct slab_chunk;

struct slab {
    size_t objsize;
    size_t per_chunk;
    struct slab_chunk *avail;
    struct slab_chunk *all;
    struct slab_chunk *spare;
    size_t live;
    size_t chunks;
};

void slab_init(struct slab *s, size_t objsize);
void *slab_alloc(struct slab *s, size_t used);
void slab_free(struct slab *s, void *p);
size_t slab_held_bytes(const struct slab *s);
void slab_destroy(struct slab *s);

#endif
