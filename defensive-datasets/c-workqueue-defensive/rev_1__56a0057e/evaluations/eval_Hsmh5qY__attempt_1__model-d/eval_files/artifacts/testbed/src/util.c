#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <log.h>
#include <util.h>

uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

static int urandom_fd = -1;

uint32_t random_u32(void)
{
    uint32_t v = 0;
    if (urandom_fd < 0)
        urandom_fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (urandom_fd >= 0) {
        size_t got = 0;
        while (got < sizeof v) {
            ssize_t r = read(urandom_fd, (unsigned char *)&v + got, sizeof v - got);
            if (r < 0 && errno == EINTR)
                continue;
            if (r <= 0)
                break;
            got += (size_t)r;
        }
        if (got == sizeof v)
            return v;
    }
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    v = (uint32_t)ts.tv_nsec ^ (uint32_t)ts.tv_sec ^ ((uint32_t)getpid() << 16);
    v ^= v << 13;
    v ^= v >> 17;
    v ^= v << 5;
    return v;
}

static void out_of_memory(size_t n)
{
    log_error("out of memory allocating %zu bytes", n);
    abort();
}

void *xcalloc(size_t n, size_t size)
{
    void *p = calloc(n ? n : 1, size ? size : 1);
    if (!p)
        out_of_memory(n * size);
    return p;
}

void *xmalloc(size_t size)
{
    void *p = malloc(size ? size : 1);
    if (!p)
        out_of_memory(size);
    return p;
}

void *xrealloc(void *p, size_t size)
{
    void *q = realloc(p, size ? size : 1);
    if (!q)
        out_of_memory(size);
    return q;
}


size_t copy_name(char *dst, size_t cap, const void *src, size_t len)
{
    if (cap == 0)
        return 0;
    if (len >= cap)
        len = cap - 1;
    memcpy(dst, src, len);
    dst[len] = '\0';
    return len;
}

int name_is_valid(const char *s, size_t len)
{
    if (len == 0 || len > 64)
        return 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)s[i];
        int ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                 (ch >= '0' && ch <= '9') || ch == '-' || ch == '_' || ch == '.';
        if (!ok)
            return 0;
    }
    return 1;
}

int tokens_equal(const void *a, size_t alen, const void *b, size_t blen)
{
    const unsigned char *x = a, *y = b;
    size_t n = alen > blen ? alen : blen;
    unsigned diff = (unsigned)(alen ^ blen);
    for (size_t i = 0; i < n; i++) {
        unsigned char cx = i < alen ? x[i] : 0;
        unsigned char cy = i < blen ? y[i] : 0;
        diff |= (unsigned)(cx ^ cy);
    }
    return diff == 0;
}

int parse_u32(const char *s, uint32_t *out)
{
    if (!s || !*s || strlen(s) > 10 || strspn(s, "0123456789") != strlen(s))
        return -1;
    if (s[0] == '0' && s[1])
        return -1;
    unsigned long long v = strtoull(s, NULL, 10);
    if (v > 0xffffffffull)
        return -1;
    *out = (uint32_t)v;
    return 0;
}

int parse_host_port(const char *s, char *host, size_t hostcap, uint16_t *port)
{
    const char *colon = strrchr(s, ':');
    if (!colon || colon == s)
        return -1;
    size_t hl = (size_t)(colon - s);
    if (hl >= hostcap)
        return -1;
    uint32_t p;
    if (parse_u32(colon + 1, &p) < 0 || p == 0 || p > 65535)
        return -1;
    memcpy(host, s, hl);
    host[hl] = '\0';
    *port = (uint16_t)p;
    return 0;
}

void buf_init(struct buf *b)
{
    b->data = NULL;
    b->len = b->cap = b->off = 0;
}

void buf_free(struct buf *b)
{
    free(b->data);
    buf_init(b);
}

int buf_reserve(struct buf *b, size_t extra)
{
    if (b->off && b->off == b->len) {
        b->off = b->len = 0;
    }
    if (b->len + extra <= b->cap)
        return 0;
    if (b->off) {
        memmove(b->data, b->data + b->off, b->len - b->off);
        b->len -= b->off;
        b->off = 0;
        if (b->len + extra <= b->cap)
            return 0;
    }
    size_t want = b->cap ? b->cap : 4096;
    while (want < b->len + extra) {
        if (want > ((size_t)1 << 30))
            return -1;
        want *= 2;
    }
    b->data = xrealloc(b->data, want);
    b->cap = want;
    return 0;
}

int buf_append(struct buf *b, const void *p, size_t n)
{
    if (buf_reserve(b, n) < 0)
        return -1;
    memcpy(b->data + b->len, p, n);
    b->len += n;
    return 0;
}

void buf_compact(struct buf *b)
{
    if (b->off == 0)
        return;
    memmove(b->data, b->data + b->off, b->len - b->off);
    b->len -= b->off;
    b->off = 0;
}

void buf_consume(struct buf *b, size_t n)
{
    size_t avail = b->len - b->off;
    if (n > avail)
        n = avail;
    b->off += n;
    if (b->off == b->len)
        b->off = b->len = 0;
}

size_t buf_avail(const struct buf *b)
{
    return b->len - b->off;
}

const unsigned char *buf_head(const struct buf *b)
{
    return b->data ? b->data + b->off : NULL;
}
