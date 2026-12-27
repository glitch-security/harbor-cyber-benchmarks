#include <stdlib.h>
#include <string.h>

#include <broker.h>
#include <msg.h>
#include <slab.h>
#include <util.h>

#define BODY_POOLS 3

static struct slab msg_slab;
static struct slab body_slab[BODY_POOLS];
static const uint32_t body_size[BODY_POOLS] = { 64u, 128u, 256u };
static int msg_slab_ready;

static unsigned char *body_new(uint32_t len)
{
    for (int i = 0; i < BODY_POOLS; i++)
        if (len <= body_size[i])
            return slab_alloc(&body_slab[i], len);
    return xmalloc(len ? len : 1);
}

static void body_release(unsigned char *body, uint32_t len)
{
    for (int i = 0; i < BODY_POOLS; i++)
        if (len <= body_size[i]) {
            slab_free(&body_slab[i], body);
            return;
        }
    free(body);
}

void msg_system_init(void)
{
    if (!msg_slab_ready) {
        slab_init(&msg_slab, sizeof(struct msg));
        for (int i = 0; i < BODY_POOLS; i++)
            slab_init(&body_slab[i], body_size[i]);
        msg_slab_ready = 1;
    }
}

void msg_system_shutdown(void)
{
    if (msg_slab_ready) {
        slab_destroy(&msg_slab);
        for (int i = 0; i < BODY_POOLS; i++)
            slab_destroy(&body_slab[i]);
        msg_slab_ready = 0;
    }
}

struct msg *msg_new(struct queue *home, const void *body, uint32_t len, uint32_t ttl_ms, tick_t now)
{
    msg_system_init();
    struct msg *m = slab_alloc(&msg_slab, sizeof *m);
    m->refs = 1;
    m->id = g_broker.next_msg_id++;
    m->len = len;
    m->created = now;
    m->home = home;
    m->body = body_new(len);
    if (len)
        memcpy(m->body, body, len);
    if (ttl_ms) {
        m->has_ttl = 1;
        m->ttl_due = now + timer_cap_delay(ttl_ms);
    }
    return m;
}


void msg_unref(struct msg *m)
{
    if (!m)
        return;
    if (--m->refs)
        return;
    body_release(m->body, m->len);
    slab_free(&msg_slab, m);
}

int msg_expired(const struct msg *m, tick_t now)
{
    return m->has_ttl && tick_leq(m->ttl_due, now);
}

size_t msg_live_count(void)
{
    return msg_slab.live;
}

size_t msg_pool_bytes(void)
{
    size_t n = slab_held_bytes(&msg_slab);
    for (int i = 0; i < BODY_POOLS; i++)
        n += slab_held_bytes(&body_slab[i]);
    return n;
}
