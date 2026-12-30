#ifndef BRIMQ_TAG_H
#define BRIMQ_TAG_H

#include <stdint.h>

typedef uint32_t tag_t;
#define tag_lt(a, b)   ((int32_t)((a) - (b)) <  0)
#define tag_leq(a, b)  ((int32_t)((a) - (b)) <= 0)
#define tag_gt(a, b)   ((int32_t)((a) - (b)) >  0)
#define tag_geq(a, b)  ((int32_t)((a) - (b)) >= 0)

#endif
