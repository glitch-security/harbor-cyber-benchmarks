#include <proto.h>

const char *proto_error_text(int code)
{
    switch (code) {
    case 0: return "ok";
    case E_MALFORMED: return "malformed frame";
    case E_UNSUPPORTED: return "unsupported frame";
    case E_AUTH: return "authentication failed";
    case E_NO_QUEUE: return "unknown queue";
    case E_LINK_STATE: return "link state";
    case E_ROLE: return "wrong link role";
    case E_RANGE_ORDER: return "range order";
    case E_UNDELIVERED: return "tag not delivered";
    case E_LOOKBACK: return "look-back limit";
    case E_TXN_STATE: return "transaction state";
    case E_TXN_FULL: return "transaction full";
    case E_TOO_LARGE: return "frame too large";
    case E_LIMIT: return "limit";
    case E_STALE_SEQ: return "stale publish sequence";
    case E_NOT_IN_FLIGHT: return "tag not in flight";
    case E_QUEUE_FULL: return "queue full";
    case E_INTERNAL: return "internal error";
    default: return "error";
    }
}
