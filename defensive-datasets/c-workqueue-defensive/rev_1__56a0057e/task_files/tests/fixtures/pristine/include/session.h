#ifndef BRIMQ_SESSION_H
#define BRIMQ_SESSION_H

struct conn;
struct frame;

int session_dispatch(struct conn *c, const struct frame *f);
void session_detach_all(struct conn *c);

#endif
