#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <auth.h>
#include <broker.h>
#include <config.h>
#include <link.h>
#include <log.h>
#include <loop.h>
#include <msg.h>
#include <proto.h>
#include <queue.h>
#include <stat.h>
#include <util.h>

struct broker g_broker;

tick_t broker_now(void)
{
    return (tick_t)now_ms();
}

tag_t broker_first_tag(void)
{
    if (g_broker.tag_seed_set)
        return g_broker.tag_seed;
    return random_u32();
}

static volatile sig_atomic_t stop_requested;

static void on_signal(int sig)
{
    (void)sig;
    stop_requested = 1;
    loop_stop();
}

static void usage(FILE *out)
{
    fprintf(out, "usage: brimqd [--config PATH] [--check-config PATH] [--debug-tag-seed N]\n");
}

int main(int argc, char **argv)
{
    struct config cfg;
    config_defaults(&cfg);
    const char *cfg_path = NULL;
    int tag_seed_set = 0;
    int check_only = 0;
    uint32_t tag_seed = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            usage(stdout);
            return 0;
        } else if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
            cfg_path = argv[++i];
        } else if (strcmp(argv[i], "--check-config") == 0 && i + 1 < argc) {
            cfg_path = argv[++i];
            check_only = 1;
        } else if (strcmp(argv[i], "--debug-tag-seed") == 0 && i + 1 < argc) {
            if (parse_u32(argv[++i], &tag_seed) < 0) {
                fprintf(stderr, "brimqd: invalid tag seed\n");
                return 2;
            }
            tag_seed_set = 1;
        } else {
            fprintf(stderr, "brimqd: unknown argument %s\n", argv[i]);
            usage(stderr);
            return 2;
        }
    }
    char err[256];
    if (cfg_path && config_load(&cfg, cfg_path, err, sizeof err) < 0) {
        fprintf(stderr, "brimqd: %s\n", err);
        config_free(&cfg);
        return 2;
    }
    if (check_only) {
        puts("ok");
        config_free(&cfg);
        return 0;
    }
    log_set_level(cfg.log_level);
    memset(&g_broker, 0, sizeof g_broker);
    g_broker.cfg = &cfg;
    g_broker.listen_fd = -1;
    g_broker.epfd = -1;
    g_broker.tag_seed_set = tag_seed_set;
    g_broker.tag_seed = tag_seed;
    msg_system_init();
    wheel_init(&g_broker.wheel, broker_now());
    for (unsigned i = 0; i < cfg.ntenants; i++) {
        if (!tenant_add(cfg.tenants[i].name, cfg.tenants[i].token, cfg.tenants[i].max_connections, cfg.tenants[i].max_links)) {
            fprintf(stderr, "brimqd: cannot create tenant %s\n", cfg.tenants[i].name);
            return 2;
        }
    }
    for (unsigned i = 0; i < cfg.nqueues; i++) {
        struct tenant *t = tenant_find(cfg.queues[i].tenant);
        struct queue *q = t ? queue_create(t, cfg.queues[i].name, cfg.queues[i].max_depth, cfg.queues[i].max_bytes) : NULL;
        if (q)
            q->max_window = cfg.queues[i].max_window;
        if (!t || !q) {
            fprintf(stderr, "brimqd: cannot create queue %s\n", cfg.queues[i].name);
            return 2;
        }
    }
    if (cfg.ntenants == 0) {
        struct tenant *t = tenant_add("demo", "demo-token", 32, 0);
        if (!t || !queue_create(t, "work", 100000, 0)) {
            fprintf(stderr, "brimqd: cannot create default tenant\n");
            return 2;
        }
    }
    if (loop_init(cfg.listen_host, cfg.listen_port) < 0)
        return 1;
    signal(SIGPIPE, SIG_IGN);
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    log_msg(LOG_INFO, "brimqd %d listening on %s:%u", PROTO_VERSION, cfg.listen_host, cfg.listen_port);
    while (!stop_requested && !g_broker.stopping)
        if (loop_run() < 0)
            break;
    stat_log_summary();
    loop_shutdown();
    queue_destroy_all();
    tenant_destroy_all();
    msg_system_shutdown();
    config_free(&cfg);
    return 0;
}
