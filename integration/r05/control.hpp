#pragma once
#include "r05_control.h"

namespace r05 {
struct Stopped {};
constexpr uint64_t poll_interval = 1024;
struct Context {
    phydb_r05_cancel cb;
    void *arg;
    uint64_t limit;
    phydb_r05_stats st{};
    uint64_t event;

    Context(phydb_r05_cancel cb, void *arg, uint64_t limit)
        : cb(cb), arg(arg), limit(limit), event(limit && limit < poll_interval ? limit + 1 : poll_interval) {}
};
extern __attribute__((visibility("hidden"))) thread_local Context *current;

inline void sample(Context &c) {
    if (c.st.reason)
        throw Stopped{};
    if (c.cb) {
        ++c.st.polls;
        if (c.cb(c.arg)) {
            c.st.reason = 1;
            c.event = c.st.ticks + 1;
            throw Stopped{};
        }
    }
}

// A tick reaches the slow path at a poll or at the first disallowed work unit.
inline void on_event(Context &c) {
    if (c.st.reason || (c.limit && c.st.ticks > c.limit)) {
        --c.st.ticks;
        if (!c.st.reason)
            c.st.reason = 2;
        c.event = c.st.ticks + 1;
        throw Stopped{};
    }
    sample(c);
    c.event = c.limit && c.limit - c.st.ticks < poll_interval ? c.limit + 1 : c.st.ticks + poll_interval;
}

inline void tick() {
    Context *c = current;
    if (c && ++c->st.ticks == c->event)
        on_event(*c);
}
}
