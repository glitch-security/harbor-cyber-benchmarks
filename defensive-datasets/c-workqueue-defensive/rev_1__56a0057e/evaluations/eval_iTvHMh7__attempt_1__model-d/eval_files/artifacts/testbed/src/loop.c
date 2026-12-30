#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <broker.h>
#include <config.h>
#include <conn.h>
#include <link.h>
#include <log.h>
#include <loop.h>
#include <queue.h>
#include <util.h>

static int listen_fd = -1;
static int epfd = -1;
static int listen_tag;
static int listen_paused;
static tick_t listen_resume;

int loop_init(const char *host, unsigned short port)
{
    epfd = epoll_create1(EPOLL_CLOEXEC);
    if (epfd < 0) {
        log_error("epoll_create1: %s", strerror(errno));
        return -1;
    }
    listen_fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (listen_fd < 0) {
        log_error("socket: %s", strerror(errno));
        return -1;
    }
    int one = 1;
    setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(port);
    if (inet_pton(AF_INET, host, &sa.sin_addr) != 1) {
        log_error("listen address %s is not an IPv4 address", host);
        return -1;
    }
    if (bind(listen_fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        log_error("bind %s:%u: %s", host, port, strerror(errno));
        return -1;
    }
    if (listen(listen_fd, 128) < 0) {
        log_error("listen: %s", strerror(errno));
        return -1;
    }
    struct epoll_event ev;
    memset(&ev, 0, sizeof ev);
    ev.events = EPOLLIN;
    ev.data.ptr = &listen_tag;
    if (epoll_ctl(epfd, EPOLL_CTL_ADD, listen_fd, &ev) < 0) {
        log_error("epoll add listen: %s", strerror(errno));
        return -1;
    }
    g_broker.listen_fd = listen_fd;
    g_broker.epfd = epfd;
    return 0;
}

void loop_stop(void)
{
    g_broker.stopping = 1;
}

int loop_watch(struct conn *c, int read, int write)
{
    if (!c || c->fd < 0 || epfd < 0)
        return -1;
    struct epoll_event ev;
    memset(&ev, 0, sizeof ev);
    ev.events = (read ? EPOLLIN : 0) | (write ? EPOLLOUT : 0);
    ev.data.ptr = c;
    return epoll_ctl(epfd, EPOLL_CTL_MOD, c->fd, &ev);
}

int loop_watch_write(struct conn *c, int on)
{
    return loop_watch(c, 1, on);
}

static void pause_listen(void)
{
    if (listen_paused)
        return;
    struct epoll_event ev;
    memset(&ev, 0, sizeof ev);
    epoll_ctl(epfd, EPOLL_CTL_DEL, listen_fd, &ev);
    listen_paused = 1;
    listen_resume = broker_now() + 100;
}

static void resume_listen(void)
{
    if (!listen_paused)
        return;
    struct epoll_event ev;
    memset(&ev, 0, sizeof ev);
    ev.events = EPOLLIN;
    ev.data.ptr = &listen_tag;
    epoll_ctl(epfd, EPOLL_CTL_ADD, listen_fd, &ev);
    listen_paused = 0;
}

static void accept_ready(void)
{
    for (;;) {
        int fd = accept4(listen_fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR)
                continue;
            if (errno == EMFILE || errno == ENFILE) {
                pause_listen();
                return;
            }
            if (errno != EAGAIN && errno != EWOULDBLOCK)
                log_warn("accept: %s", strerror(errno));
            return;
        }
        if ((unsigned)g_broker.active_connections >= g_broker.cfg->max_connections) {
            g_broker.st.connections_refused++;
            close(fd);
            continue;
        }
        struct conn *c = conn_new(fd);
        struct epoll_event ev;
        memset(&ev, 0, sizeof ev);
        ev.events = EPOLLIN;
        ev.data.ptr = c;
        if (epoll_ctl(epfd, EPOLL_CTL_ADD, fd, &ev) < 0) {
            conn_close(c, "epoll add");
            return;
        }
    }
}

static void pump_queues(void)
{
    tick_t now = broker_now();
    for (struct queue *q = g_broker.queues; q; q = q->next) {
        if (q->depth)
            queue_purge_expired(q, now);
        queue_pump(q);
    }
}

int loop_run(void)
{
    struct epoll_event evs[128];
    while (!g_broker.stopping) {
        int wait_ms = wheel_next_ms(&g_broker.wheel, 1000);
        if (wait_ms < 0)
            wait_ms = 0;
        int n = epoll_wait(epfd, evs, (int)ARRAY_LEN(evs), wait_ms);
        if (n < 0 && errno != EINTR) {
            log_error("epoll_wait: %s", strerror(errno));
            return -1;
        }
        tick_t now = (tick_t)now_ms();
        wheel_clock(&g_broker.wheel, now);
        for (int i = 0; i < n; i++) {
            if (evs[i].data.ptr == &listen_tag) {
                accept_ready();
                continue;
            }
            struct conn *c = evs[i].data.ptr;
            if (!c)
                continue;
            if (evs[i].events & (EPOLLERR | EPOLLHUP)) {
                conn_close(c, "epoll error");
                continue;
            }
            if (evs[i].events & EPOLLIN) {
                if (conn_on_readable(c) < 0)
                    continue;
            }
            if ((evs[i].events & EPOLLOUT) && conn_on_writable(c) < 0)
                continue;
        }
        now = (tick_t)now_ms();
        if (listen_paused && (int32_t)(now - listen_resume) >= 0)
            resume_listen();
        wheel_advance(&g_broker.wheel, now);
        struct conn *scan = g_broker.conns;
        while (scan) {
            struct conn *next = scan->next;
            if ((scan->half_closed || scan->close_after_flush) &&
                (int32_t)(now - scan->close_deadline) >= 0)
                conn_close(scan, "close deadline");
            else if (!scan->authed && g_broker.cfg->auth_timeout_ms &&
                     (uint32_t)(now - scan->accepted) >= g_broker.cfg->auth_timeout_ms)
                conn_close(scan, "auth timeout");
            scan = next;
        }
        if (g_broker.cfg->idle_timeout_ms) {
            struct conn *next = g_broker.conns;
            while (next) {
                struct conn *c = next;
                next = c->next;
                if ((uint32_t)(now - c->last_rx) >= g_broker.cfg->idle_timeout_ms)
                    conn_close(c, "idle timeout");
            }
        }
        pump_queues();
        struct conn *hard = g_broker.conns;
        while (hard) {
            struct conn *next = hard->next;
            if (hard->hard_close)
                conn_close(hard, "hard close");
            hard = next;
        }
    }
    return 0;
}

void loop_shutdown(void)
{
    struct conn *c = g_broker.conns;
    while (c) {
        struct conn *next = c->next;
        conn_close(c, "shutdown");
        c = next;
    }
    if (listen_fd >= 0) {
        close(listen_fd);
        listen_fd = -1;
    }
    if (epfd >= 0) {
        close(epfd);
        epfd = -1;
    }
    g_broker.listen_fd = -1;
    g_broker.epfd = -1;
}
