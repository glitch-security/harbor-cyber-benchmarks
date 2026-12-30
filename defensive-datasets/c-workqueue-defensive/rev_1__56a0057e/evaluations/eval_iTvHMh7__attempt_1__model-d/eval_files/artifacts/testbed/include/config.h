#ifndef BRIMQ_CONFIG_H
#define BRIMQ_CONFIG_H

#include <stdint.h>

struct config_queue {
    char tenant[65];
    char name[65];
    uint32_t max_depth;
    uint32_t max_window;
    uint32_t max_bytes;
    unsigned line;
};

struct config_tenant {
    char name[65];
    char token[129];
    unsigned max_connections;
    unsigned max_links;
    unsigned line;
};

struct config {
    char listen_host[64];
    uint16_t listen_port;
    uint32_t max_connections;
    uint32_t max_window;
    uint32_t idle_timeout_ms;
    uint32_t auth_timeout_ms;
    uint32_t keepalive_ms;
    uint32_t soft_output_bytes;
    uint32_t hard_output_bytes;
    uint32_t max_queues;
    int log_level;
    int tag_seed_set;
    uint32_t tag_seed;
    struct config_tenant *tenants;
    unsigned ntenants;
    struct config_queue *queues;
    unsigned nqueues;
};

void config_defaults(struct config *c);
int config_load(struct config *c, const char *path, char *err, unsigned errlen);
void config_free(struct config *c);
const struct config_tenant *config_tenant(const struct config *c, const char *name);
const struct config_queue *config_queue(const struct config *c, const char *tenant, const char *name);

#endif
