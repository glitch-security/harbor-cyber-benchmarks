#ifndef BRIMQ_AUTH_H
#define BRIMQ_AUTH_H

#include <stddef.h>
#include <stdint.h>
#include "proto.h"

struct tenant {
    char name[PROTO_MAX_NAME + 1];
    unsigned char token[PROTO_MAX_TOKEN];
    size_t token_len;
    unsigned connections;
    unsigned max_connections;
    unsigned max_links;
    unsigned links;
    uint64_t accepted;
    uint64_t rejected;
    struct tenant *next;
};

struct tenant *tenant_add(const char *name, const char *token, unsigned max_connections, unsigned max_links);
struct tenant *tenant_find(const char *name);
struct tenant *auth_check(const unsigned char *token, size_t len);
void tenant_note_auth(struct tenant *t, int ok);
void tenant_destroy_all(void);
unsigned tenant_count(void);

#endif
