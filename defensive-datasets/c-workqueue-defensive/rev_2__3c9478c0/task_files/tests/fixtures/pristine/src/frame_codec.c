#include <frame_codec.h>

#include <string.h>

#include <credit.h>
#include <frame.h>
#include <proto.h>
#include <util.h>

int fc_decode_hello(struct reader *r, struct fc_hello *out)
{
    out->version = rd_u16(r);
    out->max_frame = rd_u32(r);
    out->max_window = rd_u32(r);
    if (r->bad || !rd_done(r))
        return E_MALFORMED;
    if (out->version != PROTO_VERSION)
        return E_UNSUPPORTED;
    if (out->max_frame == 0 || out->max_frame > PROTO_MAX_FRAME ||
        out->max_window == 0 || out->max_window > PROTO_MAX_WINDOW)
        return E_LIMIT;
    return 0;
}

int fc_decode_auth(struct reader *r, struct fc_auth *out)
{
    out->len = rd_u16(r);
    if (r->bad || out->len > PROTO_MAX_TOKEN)
        return E_MALFORMED;
    out->token = rd_bytes(r, out->len);
    if (r->bad || !rd_done(r))
        return E_MALFORMED;
    if (out->len == 0 || out->len > PROTO_MAX_TOKEN)
        return E_MALFORMED;
    return 0;
}


int fc_decode_put(struct reader *r, struct fc_put *out)
{
    out->seq = rd_u32(r);
    out->ttl_ms = rd_u32(r);
    out->body_len = rd_u32(r);
    if (r->bad)
        return E_MALFORMED;
    if (out->body_len > PROTO_MAX_BODY)
        return E_TOO_LARGE;
    out->body = rd_bytes(r, out->body_len);
    if (r->bad || !rd_done(r))
        return E_MALFORMED;
    return 0;
}




int fc_decode_credit(struct reader *r, uint8_t flags, struct fc_credit *out)
{
    out->amount = rd_u32(r);
    if (r->bad || !rd_done(r))
        return E_MALFORMED;
    if (out->amount > CREDIT_MAX)
        return E_LIMIT;
    out->pause = (flags & 0x01) ? 1 : 0;
    out->resume = (flags & 0x02) ? 1 : 0;
    return 0;
}

int fc_decode_stat(struct reader *r, struct fc_stat *out)
{
    out->name = rd_short_string(r, &out->name_len);
    if (r->bad || !rd_done(r))
        return E_MALFORMED;
    return 0;
}


int fc_encode_welcome(struct writer *w, uint32_t keepalive_ms, uint32_t idle_timeout_ms)
{
    if (wr_begin(w, w->out, FT_WELCOME, 0, 0) < 0)
        return -1;
    wr_u16(w, PROTO_VERSION);
    wr_u32(w, PROTO_MAX_FRAME);
    wr_u32(w, PROTO_MAX_WINDOW);
    wr_u16(w, PROTO_MAX_RANGES);
    wr_u32(w, PROTO_LOOKBACK_LIMIT);
    wr_u16(w, PROTO_MAX_LINKS);
    wr_u32(w, keepalive_ms);
    wr_u32(w, idle_timeout_ms);
    return wr_end(w);
}

int fc_encode_ok(struct writer *w, uint16_t link, uint8_t flags)
{
    if (wr_begin(w, w->out, FT_OK, flags, link) < 0)
        return -1;
    return wr_end(w);
}

int fc_encode_error(struct writer *w, uint16_t link, int code)
{
    if (wr_begin(w, w->out, FT_ERROR, 0, link) < 0)
        return -1;
    wr_u16(w, (uint16_t)code);
    return wr_end(w);
}

int fc_encode_deliver(struct writer *w, uint16_t link, uint32_t tag,
                      uint16_t redeliveries, const void *body, uint32_t len)
{
    if (wr_begin(w, w->out, FT_DELIVER, 0, link) < 0)
        return -1;
    wr_u32(w, tag);
    wr_u16(w, redeliveries);
    wr_u32(w, len);
    wr_bytes(w, body, len);
    return wr_end(w);
}

int fc_encode_txn_end(struct writer *w, uint16_t link, int reason)
{
    if (wr_begin(w, w->out, FT_TXN_END, 0, link) < 0)
        return -1;
    wr_u8(w, (uint8_t)reason);
    return wr_end(w);
}

int fc_encode_pong(struct writer *w, uint16_t link)
{
    if (wr_begin(w, w->out, FT_PONG, 0, link) < 0)
        return -1;
    return wr_end(w);
}

int fc_encode_link_stat(struct writer *w, uint16_t link, const struct fc_link_stat *s)
{
    if (wr_begin(w, w->out, FT_STATR, 0, link) < 0)
        return -1;
    wr_u32(w, s->floor);
    wr_u32(w, s->next);
    wr_u32(w, s->window);
    wr_u32(w, s->outstanding);
    wr_u32(w, s->runs);
    wr_u32(w, s->txn_open);
    wr_u32(w, s->txn_held);
    wr_u32(w, s->credit);
    wr_u32(w, s->queue_depth);
    wr_u64(w, s->delivered);
    wr_u64(w, s->redelivered);
    wr_u64(w, s->accepted);
    wr_u64(w, s->returned);
    wr_u64(w, s->retired_expired);
    wr_u64(w, s->retired_dead);
    wr_u64(w, s->ack_stale);
    wr_u64(w, s->touched);
    wr_u64(w, s->published);
    wr_u64(w, s->duplicates);
    return wr_end(w);
}

int fc_encode_broker_stat(struct writer *w, const struct fc_broker_stat *s)
{
    if (wr_begin(w, w->out, FT_STATBR, 0, 0) < 0)
        return -1;
    wr_u32(w, s->active_connections);
    wr_u32(w, s->queues);
    wr_u32(w, s->protocol_errors);
    wr_u32(w, s->auth_failures);
    wr_u64(w, s->frames_in);
    wr_u64(w, s->frames_out);
    wr_u64(w, s->messages_in);
    wr_u64(w, s->messages_dropped);
    wr_u64(w, s->output_pauses);
    wr_u64(w, s->hard_closes);
    wr_u64(w, s->connections_refused);
    wr_u64(w, s->auth_closes);
    wr_u64(w, s->pool_bytes);
    return wr_end(w);
}

int fc_encode_queue_stat(struct writer *w, const struct fc_queue_stat *s)
{
    if (wr_begin(w, w->out, FT_STATQR, 0, 0) < 0)
        return -1;
    wr_short_string(w, s->name);
    wr_u32(w, s->depth);
    wr_u32(w, s->max_depth);
    wr_u32(w, s->high_water);
    wr_u32(w, s->consumers);
    wr_u32(w, s->delayed);
    wr_u64(w, s->enqueued);
    wr_u64(w, s->delivered);
    wr_u64(w, s->requeued);
    wr_u64(w, s->expired);
    wr_u64(w, s->delayed_total);
    wr_u64(w, s->dropped);
    wr_u64(w, s->wait_bytes);
    wr_u64(w, s->max_bytes);
    wr_u32(w, s->head_age);
    return wr_end(w);
}
