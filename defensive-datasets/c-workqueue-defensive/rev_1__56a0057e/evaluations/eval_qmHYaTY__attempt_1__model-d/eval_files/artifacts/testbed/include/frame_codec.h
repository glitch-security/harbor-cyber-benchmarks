#ifndef BRIMQ_FRAME_CODEC_H
#define BRIMQ_FRAME_CODEC_H

#include <stddef.h>
#include <stdint.h>

#include "frame.h"
#include "proto.h"

struct fc_hello {
    uint16_t version;
    uint32_t max_frame;
    uint32_t max_window;
};

struct fc_auth {
    const unsigned char *token;
    size_t len;
};

struct fc_put {
    uint32_t seq;
    uint32_t ttl_ms;
    uint32_t body_len;
    const unsigned char *body;
};

struct fc_credit {
    uint32_t amount;
    uint8_t pause;
    uint8_t resume;
};

struct fc_stat {
    const unsigned char *name;
    size_t name_len;
};

struct fc_link_stat {
    uint32_t floor;
    uint32_t next;
    uint32_t window;
    uint32_t outstanding;
    uint32_t runs;
    uint32_t txn_open;
    uint32_t txn_held;
    uint32_t credit;
    uint32_t queue_depth;
    uint64_t delivered;
    uint64_t redelivered;
    uint64_t accepted;
    uint64_t returned;
    uint64_t retired_expired;
    uint64_t retired_dead;
    uint64_t ack_stale;
    uint64_t touched;
    uint64_t published;
    uint64_t duplicates;
};

struct fc_broker_stat {
    uint32_t active_connections;
    uint32_t queues;
    uint32_t protocol_errors;
    uint32_t auth_failures;
    uint64_t frames_in;
    uint64_t frames_out;
    uint64_t messages_in;
    uint64_t messages_dropped;
    uint64_t output_pauses;
    uint64_t hard_closes;
    uint64_t connections_refused;
    uint64_t auth_closes;
    uint64_t pool_bytes;
};

struct fc_queue_stat {
    const char *name;
    size_t name_len;
    uint32_t depth;
    uint32_t max_depth;
    uint32_t high_water;
    uint32_t consumers;
    uint32_t delayed;
    uint64_t enqueued;
    uint64_t delivered;
    uint64_t requeued;
    uint64_t expired;
    uint64_t delayed_total;
    uint64_t dropped;
    uint64_t wait_bytes;
    uint64_t max_bytes;
    uint32_t head_age;
};

int fc_decode_hello(struct reader *r, struct fc_hello *out);
int fc_decode_auth(struct reader *r, struct fc_auth *out);
int fc_decode_put(struct reader *r, struct fc_put *out);
int fc_decode_credit(struct reader *r, uint8_t flags, struct fc_credit *out);
int fc_decode_stat(struct reader *r, struct fc_stat *out);

int fc_encode_welcome(struct writer *w, uint32_t keepalive_ms, uint32_t idle_timeout_ms);
int fc_encode_ok(struct writer *w, uint16_t link, uint8_t flags);
int fc_encode_error(struct writer *w, uint16_t link, int code);
int fc_encode_deliver(struct writer *w, uint16_t link, uint32_t tag,
                      uint16_t redeliveries, const void *body, uint32_t len);
int fc_encode_txn_end(struct writer *w, uint16_t link, int reason);
int fc_encode_pong(struct writer *w, uint16_t link);
int fc_encode_link_stat(struct writer *w, uint16_t link,
                        const struct fc_link_stat *s);
int fc_encode_broker_stat(struct writer *w, const struct fc_broker_stat *s);
int fc_encode_queue_stat(struct writer *w, const struct fc_queue_stat *s);

#endif
