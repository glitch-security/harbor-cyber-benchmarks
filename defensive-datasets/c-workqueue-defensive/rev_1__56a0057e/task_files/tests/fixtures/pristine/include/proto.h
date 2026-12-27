#ifndef BRIMQ_PROTO_H
#define BRIMQ_PROTO_H

#include <stdint.h>

#define PROTO_VERSION        3
#define PROTO_HEADER_LEN     8
#define PROTO_MAX_FRAME      (1u << 20)
#define PROTO_MAX_BODY       (PROTO_MAX_FRAME - 64)
#define PROTO_MAX_WINDOW     1024u
#define PROTO_MAX_RANGES     16u
#define PROTO_MAX_LINKS      64u
#define PROTO_MAX_NAME       64u
#define PROTO_MAX_TOKEN      128u

#define PROTO_LOOKBACK_LIMIT (0x80000000u - PROTO_MAX_WINDOW - 1u)

#define PROTO_MIN_TIMER_MS   20u
#define PROTO_MAX_TIMER_MS   (1u << 30)
#define PROTO_TXN_MAX_FRAMES 64u
#define PROTO_TXN_SPAN       (1u << 30)
#define PROTO_DEDUP_WINDOW   4096u

enum frame_type {
    FT_HELLO      = 0x01,
    FT_AUTH       = 0x02,
    FT_OPEN       = 0x03,
    FT_PUT        = 0x04,
    FT_DELIVER    = 0x05,
    FT_ACK        = 0x06,
    FT_NACK       = 0x07,
    FT_TOUCH      = 0x08,
    FT_CREDIT     = 0x09,
    FT_STAT       = 0x0a,
    FT_PING       = 0x0b,
    FT_DETACH     = 0x0c,
    FT_TXN_BEGIN  = 0x0d,
    FT_TXN_COMMIT = 0x0e,
    FT_TXN_ABORT  = 0x0f,
    FT_TXN_END    = 0x10,
    FT_STATB      = 0x11,
    FT_STATQ      = 0x12,
    FT_OK         = 0x40,
    FT_ERROR      = 0x41,
    FT_STATR      = 0x42,
    FT_PONG       = 0x43,
    FT_WELCOME    = 0x44,
    FT_STATBR     = 0x45,
    FT_STATQR     = 0x46,
};

enum link_role {
    ROLE_PRODUCER = 1,
    ROLE_CONSUMER = 2,
};

#define FLAG_DETACH_COMMIT 0x01
#define FLAG_OK_DUPLICATE  0x01

enum txn_end_reason {
    TXN_END_TIMEOUT = 1,
    TXN_END_SPAN    = 2,
};

enum proto_error {
    E_MALFORMED     = 1,
    E_UNSUPPORTED   = 2,
    E_AUTH          = 3,
    E_NO_QUEUE      = 4,
    E_LINK_STATE    = 5,
    E_ROLE          = 6,
    E_RANGE_ORDER   = 7,
    E_UNDELIVERED   = 8,
    E_LOOKBACK      = 9,
    E_TXN_STATE     = 10,
    E_TXN_FULL      = 11,
    E_TOO_LARGE     = 12,
    E_LIMIT         = 13,
    E_STALE_SEQ     = 14,
    E_NOT_IN_FLIGHT = 15,
    E_QUEUE_FULL    = 16,
    E_INTERNAL      = 17,
};

const char *proto_error_text(int code);

#endif
