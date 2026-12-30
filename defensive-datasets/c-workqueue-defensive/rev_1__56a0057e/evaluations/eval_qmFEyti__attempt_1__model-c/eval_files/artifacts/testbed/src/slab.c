#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <arena.h>
#include <slab.h>
#include <util.h>

struct slab_free {
    struct slab_free *next;
};

struct slab_chunk {
    struct slab_chunk *next;
    struct slab_chunk **pprev;
    struct slab_chunk *all_next;
    struct slab_chunk **all_pprev;
    struct slab_free *free;
    size_t live;
};

#define SLAB_HEADER ((sizeof(struct slab_chunk) + 15u) & ~(size_t)15u)

void slab_init(struct slab *s, size_t objsize)
{
    memset(s, 0, sizeof *s);
    if (objsize < sizeof(struct slab_free))
        objsize = sizeof(struct slab_free);
    s->objsize = (objsize + 15u) & ~(size_t)15u;
    s->per_chunk = (SLAB_CHUNK_BYTES - SLAB_HEADER) / s->objsize;
}

static void avail_link(struct slab *s, struct slab_chunk *c)
{
    c->next = s->avail;
    if (c->next)
        c->next->pprev = &c->next;
    c->pprev = &s->avail;
    s->avail = c;
}

static void avail_unlink(struct slab_chunk *c)
{
    *c->pprev = c->next;
    if (c->next)
        c->next->pprev = c->pprev;
    c->next = NULL;
    c->pprev = NULL;
}

static struct slab_chunk *slab_grow(struct slab *s)
{
    struct slab_chunk *c = aligned_alloc(SLAB_CHUNK_BYTES, SLAB_CHUNK_BYTES);
    if (!c)
        c = xmalloc((size_t)-1);
    memset(c, 0, sizeof *c);
    unsigned char *data = (unsigned char *)c + SLAB_HEADER;
    for (size_t i = s->per_chunk; i-- > 0;) {
        struct slab_free *f = (struct slab_free *)(data + i * s->objsize);
        f->next = c->free;
        c->free = f;
    }
    c->all_next = s->all;
    if (c->all_next)
        c->all_next->all_pprev = &c->all_next;
    c->all_pprev = &s->all;
    s->all = c;
    s->chunks++;
    return c;
}

static void slab_release(struct slab *s, struct slab_chunk *c)
{
    *c->all_pprev = c->all_next;
    if (c->all_next)
        c->all_next->all_pprev = c->all_pprev;
    s->chunks--;
    free(c);
}

void *slab_alloc(struct slab *s, size_t used)
{
    if (arena_passthrough()) {
        s->live++;
        return xcalloc(1, used ? used : 1);
    }
    struct slab_chunk *c = s->avail;
    if (!c) {
        c = s->spare;
        s->spare = NULL;
        if (!c)
            c = slab_grow(s);
        avail_link(s, c);
    }
    struct slab_free *f = c->free;
    c->free = f->next;
    c->live++;
    if (!c->free)
        avail_unlink(c);
    s->live++;
    memset(f, 0, s->objsize);
    return f;
}

void slab_free(struct slab *s, void *p)
{
    if (!p)
        return;
    s->live--;
    if (arena_passthrough()) {
        free(p);
        return;
    }
    struct slab_chunk *c = (struct slab_chunk *)((uintptr_t)p & ~(uintptr_t)(SLAB_CHUNK_BYTES - 1u));
    struct slab_free *f = p;
    if (!c->free)
        avail_link(s, c);
    f->next = c->free;
    c->free = f;
    c->live--;
    if (c->live)
        return;
    avail_unlink(c);
    if (s->spare)
        slab_release(s, c);
    else
        s->spare = c;
}

size_t slab_held_bytes(const struct slab *s)
{
    if (arena_passthrough())
        return s->live * s->objsize;
    return s->chunks * SLAB_CHUNK_BYTES;
}

void slab_destroy(struct slab *s)
{
    while (s->all)
        slab_release(s, s->all);
    memset(s, 0, sizeof *s);
}
