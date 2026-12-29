#ifndef BRIMQ_LOOP_H
#define BRIMQ_LOOP_H

struct conn;

int loop_init(const char *host, unsigned short port);
int loop_run(void);
void loop_stop(void);
int loop_watch_write(struct conn *c, int on);
int loop_watch(struct conn *c, int read, int write);
void loop_shutdown(void);

#endif
