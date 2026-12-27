#include <stdlib.h>
#include <string.h>

#include <auth.h>
#include <util.h>

static struct tenant *tenants;

struct tenant *tenant_add(const char *name, const char *token, unsigned max_connections, unsigned max_links)
{
    if (!name_is_valid(name, strlen(name)))
        return NULL;
    size_t tlen = strlen(token);
    if (tlen == 0 || tlen > PROTO_MAX_TOKEN)
        return NULL;
    for (struct tenant *t = tenants; t; t = t->next)
        if (strcmp(t->name, name) == 0)
            return NULL;
    struct tenant *t = xcalloc(1, sizeof *t);
    copy_name(t->name, sizeof t->name, name, strlen(name));
    memcpy(t->token, token, tlen);
    t->token_len = tlen;
    t->max_connections = max_connections ? max_connections : 64;
    t->max_links = max_links;
    t->next = tenants;
    tenants = t;
    return t;
}

struct tenant *tenant_find(const char *name)
{
    for (struct tenant *t = tenants; t; t = t->next)
        if (strcmp(t->name, name) == 0)
            return t;
    return NULL;
}

struct tenant *auth_check(const unsigned char *token, size_t len)
{
    struct tenant *found = NULL;
    for (struct tenant *t = tenants; t; t = t->next) {
        if (tokens_equal(token, len, t->token, t->token_len))
            found = t;
    }
    return found;
}

void tenant_note_auth(struct tenant *t, int ok)
{
    if (!t)
        return;
    if (ok)
        t->accepted++;
    else
        t->rejected++;
}

void tenant_destroy_all(void)
{
    while (tenants) {
        struct tenant *next = tenants->next;
        free(tenants);
        tenants = next;
    }
}

unsigned tenant_count(void)
{
    unsigned n = 0;
    for (struct tenant *t = tenants; t; t = t->next)
        n++;
    return n;
}



