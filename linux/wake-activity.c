/* Wait for an anonymous activity edge on the currently active local Wayland seat. */
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <systemd/sd-login.h>
#include "idle-client.h"

struct monitor {
    struct ext_idle_notifier_v1 *notifier;
    struct wl_seat *seat;
    int resumed;
    int armed;
};

static void advertised(void *data, struct wl_registry *registry, uint32_t name,
                       const char *interface, uint32_t version) {
    struct monitor *m = data;
    if (!m->seat && !strcmp(interface, wl_seat_interface.name))
        m->seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
    if (!m->notifier && !strcmp(interface, ext_idle_notifier_v1_interface.name) && version >= 2)
        m->notifier = wl_registry_bind(registry, name, &ext_idle_notifier_v1_interface, 2);
}
static void removed(void *data, struct wl_registry *r, uint32_t name) {
    (void)data; (void)r; (void)name;
}
static const struct wl_registry_listener registry_listener = {advertised, removed};

static void idled(void *data, struct ext_idle_notification_v1 *obj) {
    (void)obj;
    struct monitor *m = data;
    if (!m->armed) {
        m->armed = 1;
        puts("armed");
        fflush(stdout);
    }
}
static void resumed(void *data, struct ext_idle_notification_v1 *obj) {
    (void)obj;
    ((struct monitor *)data)->resumed = 1;
}
static const struct ext_idle_notification_v1_listener activity_listener = {idled, resumed};

static int64_t clock_us(clockid_t c) {
    struct timespec ts;
    clock_gettime(c, &ts);
    return (int64_t)ts.tv_sec * 1000000 + ts.tv_nsec / 1000;
}
static int eligible(struct wl_display *d, uint64_t off_us) {
    struct ucred peer;
    socklen_t len = sizeof(peer);
    char *session = NULL, *seat = NULL;
    uint64_t started = 0;
    if (getsockopt(wl_display_get_fd(d), SOL_SOCKET, SO_PEERCRED, &peer, &len) < 0 ||
        peer.uid != getuid() || sd_pid_get_session(peer.pid, &session) < 0)
        return 0;
    int ok = sd_session_is_active(session) > 0 &&
        sd_session_get_seat(session, &seat) >= 0 && strcmp(seat, "seat0") == 0 &&
        sd_session_get_start_time(session, &started) >= 0 && started <= off_us;
    free(session); free(seat);
    return ok;
}
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    uint64_t off_us = strtoull(argv[2], NULL, 10);
    struct wl_display *display = wl_display_connect(argv[1]);
    if (!display || !eligible(display, off_us)) return 3;
    struct monitor m = {0};
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &registry_listener, &m);
    if (wl_display_roundtrip(display) < 0 || !m.seat || !m.notifier) return 3;
    struct ext_idle_notification_v1 *activity =
        ext_idle_notifier_v1_get_input_idle_notification(m.notifier, 0, m.seat);
    ext_idle_notification_v1_add_listener(activity, &activity_listener, &m);
    int64_t suspended = clock_us(CLOCK_BOOTTIME) - clock_us(CLOCK_MONOTONIC);
    do {
        if (wl_display_dispatch(display) < 0) return 3;
        if (m.resumed) {
            /* Some compositors generate a synthetic resume edge after system sleep. */
            int64_t now = clock_us(CLOCK_BOOTTIME) - clock_us(CLOCK_MONOTONIC);
            if (eligible(display, off_us) && now - suspended < 200000) return 0;
            suspended = now;
            m.resumed = 0;
        }
    } while (1);
}
