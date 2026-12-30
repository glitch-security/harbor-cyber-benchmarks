#ifndef BRIMQ_CONN_H
#define BRIMQ_CONN_H

#include <stdint.h>
#include "proto.h"
#include "util.h"

struct writer;

struct tenant;
struct link;

enum conn_state {
    CONN_NEW = 0,
    CONN_GREETED = 1,
    CONN_READY = 2,
    CONN_CLOSING = 3,
};

struct conn {
    int fd;
    uint32_t id;
    int state;
    int want_write;
    struct buf in;
    struct buf out;
    struct tenant *tenant;
    struct link *links[PROTO_MAX_LINKS];
    uint32_t nlinks;
    uint64_t frames_in;
    uint64_t frames_out;
    uint64_t bytes_in;
    uint64_t bytes_out;
    uint64_t pings_in;
    uint64_t pings_out;
    int authed;
    unsigned auth_refused;
    int paused;
    int hard_close;
    int half_closed;
    int close_after_flush;
    tick_t accepted;
    tick_t close_deadline;
    tick_t last_rx;
    tick_t last_tx;
    struct conn *next;
    struct conn **pprev;
};

#define CONN_OUT_SOFT_LIMIT (4u << 20)
#define CONN_OUT_HARD_LIMIT (64u << 20)

struct conn *conn_new(int fd);
void conn_free(struct conn *c);
int conn_on_readable(struct conn *c);
int conn_on_writable(struct conn *c);
void conn_close(struct conn *c, const char *why);
int conn_congested(const struct conn *c);
size_t conn_soft_limit(void);
size_t conn_hard_limit(void);
void conn_flush_soon(struct conn *c);
void conn_send_writer(struct conn *c, struct writer *w);
void conn_send_ok(struct conn *c, uint16_t link, uint8_t flags);
void conn_send_error(struct conn *c, uint16_t link, int code);
void conn_send_txn_end(struct conn *c, uint16_t link, int reason);
void conn_send_deliver(struct conn *c, uint16_t link, uint32_t tag, uint16_t redeliveries, const void *body, uint32_t len);

#endif
