#ifndef BRIMQ_FRAME_H
#define BRIMQ_FRAME_H

#include <stddef.h>
#include <stdint.h>

struct buf;

struct frame {
    uint32_t len;
    uint8_t type;
    uint8_t flags;
    uint16_t link;
    const unsigned char *payload;
    size_t plen;
};

enum frame_status {
    FRAME_INCOMPLETE = 0,
    FRAME_READY = 1,
    FRAME_BAD = -1,
};

int frame_parse(const unsigned char *p, size_t n, struct frame *f, size_t *consumed);

struct reader {
    const unsigned char *p;
    size_t n;
    size_t off;
    int bad;
};

void reader_init(struct reader *r, const unsigned char *p, size_t n);
uint8_t rd_u8(struct reader *r);
uint16_t rd_u16(struct reader *r);
uint32_t rd_u32(struct reader *r);
const unsigned char *rd_bytes(struct reader *r, size_t n);
const unsigned char *rd_short_string(struct reader *r, size_t *len);
int rd_done(const struct reader *r);

struct writer {
    struct buf *out;
    size_t start;
    int bad;
};

int wr_begin(struct writer *w, struct buf *out, uint8_t type, uint8_t flags, uint16_t link);
void wr_u8(struct writer *w, uint8_t v);
void wr_u16(struct writer *w, uint16_t v);
void wr_u32(struct writer *w, uint32_t v);
void wr_u64(struct writer *w, uint64_t v);
void wr_bytes(struct writer *w, const void *p, size_t n);
void wr_short_string(struct writer *w, const char *s);
int wr_end(struct writer *w);

#endif
