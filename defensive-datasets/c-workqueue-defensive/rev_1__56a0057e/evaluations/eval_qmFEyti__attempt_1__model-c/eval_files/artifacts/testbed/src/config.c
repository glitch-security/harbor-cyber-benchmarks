#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <config.h>
#include <log.h>
#include <proto.h>
#include <util.h>

#define CONFIG_LINE_MAX 512
#define CONFIG_FIELDS 6

struct number_key {
    const char *name;
    size_t offset;
    uint32_t min;
    uint32_t max;
    int zero_ok;
};

static const struct number_key number_keys[] = {
    { "max_connections", offsetof(struct config, max_connections), 1, 65535, 0 },
    { "max_window", offsetof(struct config, max_window), 1, PROTO_MAX_WINDOW, 0 },
    { "idle_timeout_ms", offsetof(struct config, idle_timeout_ms), PROTO_MIN_TIMER_MS, PROTO_MAX_TIMER_MS, 1 },
    { "auth_timeout_ms", offsetof(struct config, auth_timeout_ms), 100, 600000, 0 },
    { "keepalive_ms", offsetof(struct config, keepalive_ms), PROTO_MIN_TIMER_MS, PROTO_MAX_TIMER_MS, 1 },
    { "soft_output_bytes", offsetof(struct config, soft_output_bytes), 4096, 64u << 20, 0 },
    { "hard_output_bytes", offsetof(struct config, hard_output_bytes), 4096, 256u << 20, 0 },
    { "max_queues", offsetof(struct config, max_queues), 1, 65535, 0 },
};

#define NUMBER_KEYS (sizeof number_keys / sizeof number_keys[0])
#define KEY_LISTEN NUMBER_KEYS
#define KEY_LOG_LEVEL (NUMBER_KEYS + 1)
#define SINGLE_KEYS (NUMBER_KEYS + 2)

enum { K_SOFT = 5, K_HARD = 6 };

void config_defaults(struct config *c)
{
    memset(c, 0, sizeof *c);
    copy_name(c->listen_host, sizeof c->listen_host, "127.0.0.1", 9);
    c->listen_port = 7676;
    c->max_connections = 128;
    c->max_window = PROTO_MAX_WINDOW;
    c->idle_timeout_ms = 0;
    c->auth_timeout_ms = 10000;
    c->keepalive_ms = 30000;
    c->soft_output_bytes = 4u << 20;
    c->hard_output_bytes = 64u << 20;
    c->max_queues = 64;
    c->log_level = LOG_INFO;
}

const struct config_tenant *config_tenant(const struct config *c, const char *name)
{
    for (unsigned i = 0; i < c->ntenants; i++)
        if (strcmp(c->tenants[i].name, name) == 0)
            return &c->tenants[i];
    return NULL;
}

const struct config_queue *config_queue(const struct config *c, const char *tenant, const char *name)
{
    for (unsigned i = 0; i < c->nqueues; i++)
        if (strcmp(c->queues[i].tenant, tenant) == 0 && strcmp(c->queues[i].name, name) == 0)
            return &c->queues[i];
    return NULL;
}

static int split_fields(char *line, char *fields[CONFIG_FIELDS + 1])
{
    int n = 0;
    char *save = NULL;
    char *token = strtok_r(line, " \t", &save);
    while (token && n < CONFIG_FIELDS + 1) {
        fields[n++] = token;
        token = strtok_r(NULL, " \t", &save);
    }
    return n;
}

static int number_in(const char *s, uint32_t min, uint32_t max, int zero_ok, uint32_t *out)
{
    uint32_t v;
    if (parse_u32(s, &v) < 0)
        return -1;
    if (!(v == 0 && zero_ok) && (v < min || v > max))
        return -1;
    *out = v;
    return 0;
}

static int bad_number(char *err, unsigned errlen, unsigned line, const char *key, const char *what,
                      const char *value, uint32_t min, uint32_t max, int zero_ok)
{
    snprintf(err, errlen, "line %u: %s: %s\"%s\" is not a number from %u to %u%s", line, key, what, value,
             (unsigned)min, (unsigned)max, zero_ok ? ", or 0" : "");
    return -1;
}

static int load_tenant(struct config *c, char **f, int got, unsigned line, char *err, unsigned errlen)
{
    uint32_t maxconn = 64, maxlinks = 0;
    if (got < 3 || got > 5) {
        snprintf(err, errlen, "line %u: tenant: takes a name, a token and up to two limits", line);
        return -1;
    }
    if (!name_is_valid(f[1], strlen(f[1]))) {
        snprintf(err, errlen, "line %u: tenant: name is not 1 to 64 letters, digits, '-', '_' or '.'", line);
        return -1;
    }
    if (strlen(f[2]) > PROTO_MAX_TOKEN) {
        snprintf(err, errlen, "line %u: tenant: token is longer than %u bytes", line, (unsigned)PROTO_MAX_TOKEN);
        return -1;
    }
    if (got >= 4 && number_in(f[3], 1, 65535, 0, &maxconn) < 0)
        return bad_number(err, errlen, line, "tenant", "connection limit ", f[3], 1, 65535, 0);
    if (got >= 5 && number_in(f[4], 1, 65535, 0, &maxlinks) < 0)
        return bad_number(err, errlen, line, "tenant", "link limit ", f[4], 1, 65535, 0);
    for (unsigned i = 0; i < c->ntenants; i++) {
        if (strcmp(c->tenants[i].name, f[1]) == 0) {
            snprintf(err, errlen, "line %u: tenant: %s is already defined on line %u", line, f[1], c->tenants[i].line);
            return -1;
        }
        if (strcmp(c->tenants[i].token, f[2]) == 0) {
            snprintf(err, errlen, "line %u: tenant: the token is already used on line %u", line, c->tenants[i].line);
            return -1;
        }
    }
    struct config_tenant *n = xrealloc(c->tenants, (c->ntenants + 1) * sizeof *n);
    c->tenants = n;
    n += c->ntenants++;
    memset(n, 0, sizeof *n);
    copy_name(n->name, sizeof n->name, f[1], strlen(f[1]));
    copy_name(n->token, sizeof n->token, f[2], strlen(f[2]));
    n->max_connections = maxconn;
    n->max_links = maxlinks;
    n->line = line;
    return 0;
}

static int load_queue(struct config *c, char **f, int got, unsigned line, char *err, unsigned errlen)
{
    uint32_t depth = 100000u, window = 0, max_bytes = 0;
    if (got < 3 || got > 6) {
        snprintf(err, errlen, "line %u: queue: takes a tenant, a name and up to three limits", line);
        return -1;
    }
    if (!name_is_valid(f[1], strlen(f[1])) || !name_is_valid(f[2], strlen(f[2]))) {
        snprintf(err, errlen, "line %u: queue: a name is not 1 to 64 letters, digits, '-', '_' or '.'", line);
        return -1;
    }
    if (got >= 4 && number_in(f[3], 1, 0xffffffffu, 0, &depth) < 0)
        return bad_number(err, errlen, line, "queue", "depth ", f[3], 1, 0xffffffffu, 0);
    if (got >= 5 && number_in(f[4], 1, PROTO_MAX_WINDOW, 1, &window) < 0)
        return bad_number(err, errlen, line, "queue", "window ", f[4], 1, PROTO_MAX_WINDOW, 1);
    if (got >= 6 && number_in(f[5], 1024, 1u << 30, 1, &max_bytes) < 0)
        return bad_number(err, errlen, line, "queue", "byte limit ", f[5], 1024, 1u << 30, 1);
    const struct config_queue *old = config_queue(c, f[1], f[2]);
    if (old) {
        snprintf(err, errlen, "line %u: queue: %s %s is already defined on line %u", line, f[1], f[2], old->line);
        return -1;
    }
    struct config_queue *q = xrealloc(c->queues, (c->nqueues + 1) * sizeof *q);
    c->queues = q;
    q += c->nqueues++;
    memset(q, 0, sizeof *q);
    copy_name(q->tenant, sizeof q->tenant, f[1], strlen(f[1]));
    copy_name(q->name, sizeof q->name, f[2], strlen(f[2]));
    q->max_depth = depth;
    q->max_window = window;
    q->max_bytes = max_bytes;
    q->line = line;
    return 0;
}

static int load_single(struct config *c, char **f, int got, unsigned line, unsigned *seen,
                       char *err, unsigned errlen)
{
    size_t k = 0;
    while (k < NUMBER_KEYS && strcmp(f[0], number_keys[k].name) != 0)
        k++;
    if (k == NUMBER_KEYS && strcmp(f[0], "log_level") == 0)
        k = KEY_LOG_LEVEL;
    else if (k == NUMBER_KEYS && strcmp(f[0], "listen") != 0) {
        snprintf(err, errlen, "line %u: %s: unknown key", line, f[0]);
        return -1;
    }
    if (got != 2) {
        snprintf(err, errlen, "line %u: %s: takes one value", line, f[0]);
        return -1;
    }
    if (seen[k]) {
        snprintf(err, errlen, "line %u: %s: already set on line %u", line, f[0], seen[k]);
        return -1;
    }
    seen[k] = line;
    if (k == KEY_LISTEN) {
        if (parse_host_port(f[1], c->listen_host, sizeof c->listen_host, &c->listen_port) < 0) {
            snprintf(err, errlen, "line %u: listen: \"%s\" is not HOST:PORT with a port from 1 to 65535", line, f[1]);
            return -1;
        }
        return 0;
    }
    if (k == KEY_LOG_LEVEL) {
        int level = log_parse_level(f[1]);
        if (level < 0) {
            snprintf(err, errlen, "line %u: log_level: \"%s\" is not error, warn, info or debug", line, f[1]);
            return -1;
        }
        c->log_level = level;
        return 0;
    }
    const struct number_key *nk = &number_keys[k];
    uint32_t v;
    if (number_in(f[1], nk->min, nk->max, nk->zero_ok, &v) < 0)
        return bad_number(err, errlen, line, nk->name, "", f[1], nk->min, nk->max, nk->zero_ok);
    memcpy((char *)c + nk->offset, &v, sizeof v);
    return 0;
}

static unsigned line_of(const unsigned *seen, size_t a, size_t b)
{
    return seen[a] > seen[b] ? seen[a] : seen[b];
}

int config_load(struct config *c, const char *path, char *err, unsigned errlen)
{
    FILE *f = fopen(path, "r");
    if (!f) {
        snprintf(err, errlen, "cannot open config %s", path);
        return -1;
    }
    char line[CONFIG_LINE_MAX];
    unsigned seen[SINGLE_KEYS];
    unsigned lineno = 0;
    int rc = 0;
    memset(seen, 0, sizeof seen);
    while (rc == 0 && fgets(line, sizeof line, f)) {
        lineno++;
        size_t n = strlen(line);
        if (n == sizeof line - 1 && line[n - 1] != '\n') {
            snprintf(err, errlen, "line %u: longer than %u bytes", lineno, (unsigned)(sizeof line - 2));
            rc = -1;
            break;
        }
        while (n && (line[n - 1] == '\n' || line[n - 1] == '\r' ||
                     line[n - 1] == ' ' || line[n - 1] == '\t'))
            line[--n] = '\0';
        char *p = line;
        while (*p == ' ' || *p == '\t')
            p++;
        if (*p == '\0' || *p == '#')
            continue;
        char *fields[CONFIG_FIELDS + 1];
        int got = split_fields(p, fields);
        if (got == 0)
            continue;
        if (strcmp(fields[0], "tenant") == 0)
            rc = load_tenant(c, fields, got, lineno, err, errlen);
        else if (strcmp(fields[0], "queue") == 0)
            rc = load_queue(c, fields, got, lineno, err, errlen);
        else
            rc = load_single(c, fields, got, lineno, seen, err, errlen);
    }
    fclose(f);
    if (rc != 0)
        return rc;
    if (c->soft_output_bytes > c->hard_output_bytes) {
        snprintf(err, errlen, "line %u: soft_output_bytes: %u is above hard_output_bytes %u",
                 line_of(seen, K_SOFT, K_HARD), (unsigned)c->soft_output_bytes, (unsigned)c->hard_output_bytes);
        return -1;
    }
    for (unsigned i = 0; i < c->nqueues; i++) {
        const struct config_queue *q = &c->queues[i];
        if (i >= c->max_queues) {
            snprintf(err, errlen, "line %u: queue: more than max_queues %u", q->line, (unsigned)c->max_queues);
            return -1;
        }
        if (!config_tenant(c, q->tenant)) {
            snprintf(err, errlen, "line %u: queue: unknown tenant %s", q->line, q->tenant);
            return -1;
        }
        if (q->max_window > c->max_window) {
            snprintf(err, errlen, "line %u: queue: window %u is above max_window %u", q->line,
                     (unsigned)q->max_window, (unsigned)c->max_window);
            return -1;
        }
    }
    return 0;
}

void config_free(struct config *c)
{
    free(c->tenants);
    free(c->queues);
    memset(c, 0, sizeof *c);
}
