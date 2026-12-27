#ifndef BRIMQ_STAT_H
#define BRIMQ_STAT_H

#include <stdint.h>

struct link;
struct queue;
struct conn;

void stat_reply(struct conn *c, struct link *l);
void stat_broker_reply(struct conn *c);
void stat_queue_reply(struct conn *c, struct queue *q);
void stat_log_summary(void);

#endif
