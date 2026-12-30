#ifndef BRIMQ_UTIL_H
#define BRIMQ_UTIL_H

#include <stddef.h>
#include <stdint.h>

#define ARRAY_LEN(a) (sizeof(a) / sizeof((a)[0]))

uint64_t now_ms(void);
uint32_t random_u32(void);
void *xcalloc(size_t n, size_t size);
void *xmalloc(size_t size);
void *xrealloc(void *p, size_t size);
size_t copy_name(char *dst, size_t cap, const void *src, size_t len);
int name_is_valid(const char *s, size_t len);
int tokens_equal(const void *a, size_t alen, const void *b, size_t blen);
int parse_u32(const char *s, uint32_t *out);
int parse_host_port(const char *s, char *host, size_t hostcap, uint16_t *port);

struct buf {
    unsigned char *data;
    size_t len, cap, off;
};

void buf_init(struct buf *b);
void buf_free(struct buf *b);
int buf_reserve(struct buf *b, size_t extra);
int buf_append(struct buf *b, const void *p, size_t n);
void buf_consume(struct buf *b, size_t n);
void buf_compact(struct buf *b);
size_t buf_avail(const struct buf *b);
const unsigned char *buf_head(const struct buf *b);

#endif
