#include <string.h>

#include <frame.h>
#include <proto.h>
#include <util.h>

static uint16_t be16(const unsigned char *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static uint32_t be32(const unsigned char *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static void put16(unsigned char *p, uint16_t v)
{
    p[0] = (unsigned char)(v >> 8);
    p[1] = (unsigned char)v;
}

static void put32(unsigned char *p, uint32_t v)
{
    p[0] = (unsigned char)(v >> 24);
    p[1] = (unsigned char)(v >> 16);
    p[2] = (unsigned char)(v >> 8);
    p[3] = (unsigned char)v;
}

int frame_parse(const unsigned char *p, size_t n, struct frame *f, size_t *consumed)
{
    if (n < PROTO_HEADER_LEN)
        return FRAME_INCOMPLETE;
    uint32_t len = be32(p);
    if (len > PROTO_MAX_FRAME)
        return FRAME_BAD;
    if (n < (size_t)PROTO_HEADER_LEN + len)
        return FRAME_INCOMPLETE;
    f->len = len;
    f->type = p[4];
    f->flags = p[5];
    f->link = be16(p + 6);
    f->payload = p + PROTO_HEADER_LEN;
    f->plen = len;
    *consumed = (size_t)PROTO_HEADER_LEN + len;
    return FRAME_READY;
}

void reader_init(struct reader *r, const unsigned char *p, size_t n)
{
    r->p = p;
    r->n = n;
    r->off = 0;
    r->bad = 0;
}

uint8_t rd_u8(struct reader *r)
{
    if (r->bad || r->off + 1 > r->n) {
        r->bad = 1;
        return 0;
    }
    return r->p[r->off++];
}

uint16_t rd_u16(struct reader *r)
{
    if (r->bad || r->off + 2 > r->n) {
        r->bad = 1;
        return 0;
    }
    uint16_t v = be16(r->p + r->off);
    r->off += 2;
    return v;
}

uint32_t rd_u32(struct reader *r)
{
    if (r->bad || r->off + 4 > r->n) {
        r->bad = 1;
        return 0;
    }
    uint32_t v = be32(r->p + r->off);
    r->off += 4;
    return v;
}


const unsigned char *rd_bytes(struct reader *r, size_t n)
{
    if (r->bad || r->off + n > r->n) {
        r->bad = 1;
        return NULL;
    }
    const unsigned char *p = r->p + r->off;
    r->off += n;
    return p;
}

const unsigned char *rd_short_string(struct reader *r, size_t *len)
{
    uint16_t n = rd_u16(r);
    if (r->bad || n > PROTO_MAX_NAME) {
        r->bad = 1;
        return NULL;
    }
    *len = n;
    return rd_bytes(r, n);
}

int rd_done(const struct reader *r)
{
    return !r->bad && r->off == r->n;
}

int wr_begin(struct writer *w, struct buf *out, uint8_t type, uint8_t flags, uint16_t link)
{
    buf_compact(out);
    w->out = out;
    w->start = out->len;
    w->bad = 0;
    unsigned char hdr[PROTO_HEADER_LEN] = { 0 };
    hdr[4] = type;
    hdr[5] = flags;
    put16(hdr + 6, link);
    if (buf_append(out, hdr, sizeof hdr) < 0) {
        w->bad = 1;
        return -1;
    }
    return 0;
}

void wr_u8(struct writer *w, uint8_t v)
{
    if (w->bad)
        return;
    if (buf_append(w->out, &v, 1) < 0)
        w->bad = 1;
}

void wr_u16(struct writer *w, uint16_t v)
{
    if (w->bad)
        return;
    unsigned char p[2];
    put16(p, v);
    if (buf_append(w->out, p, 2) < 0)
        w->bad = 1;
}

void wr_u32(struct writer *w, uint32_t v)
{
    if (w->bad)
        return;
    unsigned char p[4];
    put32(p, v);
    if (buf_append(w->out, p, 4) < 0)
        w->bad = 1;
}

void wr_u64(struct writer *w, uint64_t v)
{
    wr_u32(w, (uint32_t)(v >> 32));
    wr_u32(w, (uint32_t)v);
}

void wr_bytes(struct writer *w, const void *p, size_t n)
{
    if (w->bad)
        return;
    if (buf_append(w->out, p, n) < 0)
        w->bad = 1;
}

void wr_short_string(struct writer *w, const char *s)
{
    size_t n = strlen(s);
    if (n > PROTO_MAX_NAME)
        n = PROTO_MAX_NAME;
    wr_u16(w, (uint16_t)n);
    wr_bytes(w, s, n);
}

int wr_end(struct writer *w)
{
    if (w->bad)
        return -1;
    size_t len = w->out->len - w->start - PROTO_HEADER_LEN;
    if (len > PROTO_MAX_FRAME)
        return -1;
    put32(w->out->data + w->start, (uint32_t)len);
    return 0;
}
