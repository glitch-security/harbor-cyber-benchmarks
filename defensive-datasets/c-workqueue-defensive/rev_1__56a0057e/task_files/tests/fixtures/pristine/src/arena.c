#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <arena.h>
#include <log.h>
#include <util.h>

#define ARENA_ALIGN 16u

struct arena_piece {
    struct arena_piece *next;
    unsigned char data[];
};

struct arena {
    unsigned char *base;
    size_t size;
    size_t used;
    struct arena_piece *pieces;
};

static size_t align_up(size_t n)
{
    return (n + (ARENA_ALIGN - 1)) & ~(size_t)(ARENA_ALIGN - 1);
}

int arena_passthrough(void)
{
#ifdef ARENA_PASSTHROUGH
    return ARENA_PASSTHROUGH != 0;
#else
    return 0;
#endif
}

struct arena *arena_new(size_t size)
{
    struct arena *a = xcalloc(1, sizeof *a);
    a->size = align_up(size);
    if (!arena_passthrough())
        a->base = xcalloc(1, a->size);
    return a;
}

void *arena_alloc(struct arena *a, size_t n)
{
    if (arena_passthrough()) {
        struct arena_piece *p = malloc(sizeof *p + n);
        if (!p)
            return NULL;
        memset(p->data, 0, n);
        p->next = a->pieces;
        a->pieces = p;
        a->used += n;
        return p->data;
    }
    size_t need = align_up(n);
    if (need > a->size - a->used) {
        log_error("arena exhausted: %zu of %zu used, %zu requested", a->used, a->size, n);
        return NULL;
    }
    void *p = a->base + a->used;
    a->used += need;
    return p;
}



void arena_free(struct arena *a)
{
    if (!a)
        return;
    struct arena_piece *p = a->pieces;
    while (p) {
        struct arena_piece *next = p->next;
        free(p);
        p = next;
    }
    free(a->base);
    free(a);
}


