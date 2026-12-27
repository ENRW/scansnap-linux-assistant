/* Only read the ScanSnap sensors. See scansnap.py for the exit codes. */
#define _POSIX_C_SOURCE 200809L
#include <poll.h>
#include <sane/sane.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <time.h>
#include <unistd.h>

enum { ERROR = 1, SINGLE_PRESS = 10, PAUSE = 11, DOUBLE_PRESS = 12, TRIPLE_PRESS = 13 };
enum { DEBOUNCE_MS = 60, PRESS_GAP_MS = 1300 };
static volatile sig_atomic_t stopping;

static void stop(int signal_number) {
    (void)signal_number;
    stopping = 1;
}

static int sensor(SANE_Handle h, const char *name) {
    for (int i = 1; ; i++) {
        const SANE_Option_Descriptor *o = sane_get_option_descriptor(h, i);
        if (!o) return -1;
        if (o->type == SANE_TYPE_BOOL && SANE_OPTION_IS_ACTIVE(o->cap) &&
            (o->cap & SANE_CAP_SOFT_DETECT) && o->name && !strcmp(o->name, name))
            return i;
    }
}

struct press {
    int armed;
    int count;
    int64_t since;
};

static int sample_interval(const struct press *key, int loaded) {
    /* A button pulse is consumed by a single SANE read. Poll rapidly
       before the first press too, as soon as the feeder has paper. */
    return loaded || key->count ? 10 : 80;
}

static int button_event(struct press *key, int down, int64_t now) {
    /* The iX1400 reports one pulse even if the physical key is held down.
       Count rising edges only, and require a release after opening the device. */
    if (key->count && now - key->since >= PRESS_GAP_MS)
        return key->count == 2 ? DOUBLE_PRESS : SINGLE_PRESS;
    if (!down) {
        key->armed = 1;
        return 0;
    }
    if (!key->armed) return 0;
    key->armed = 0;
    if (key->count && now - key->since < DEBOUNCE_MS) return 0;
    /* Allow the full interval after the second press for a third pulse. */
    key->since = now;
    key->count++;
    return key->count == 3 ? TRIPLE_PRESS : 0;
}

static int watch(SANE_Handle h, int fd, int probe) {
    int button = sensor(h, "scan"), paper = sensor(h, "page-loaded");
    if (button < 0 || paper < 0) {
        fprintf(stderr, "Scan-Taste oder Papiersensor fehlt.\n");
        return ERROR;
    }

    struct pollfd app = { .fd = fd, .events = POLLIN };
    struct press key = {0};
    SANE_Bool loaded = 0;
    int64_t next_paper = 0;
    int first = 1;
    while (!stopping) {
        /* Skanpage must get the USB interface before it opens the device. */
        int interval = sample_interval(&key, loaded);
        int event = poll(&app, 1, first ? 0 : interval);
        if (stopping || event > 0) return PAUSE;
        if (event < 0) return ERROR;
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return ERROR;
        int64_t ms = (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
        SANE_Bool down = 0;
        SANE_Status status = sane_control_option(h, button, SANE_ACTION_GET_VALUE, &down, NULL);
        if (status == SANE_STATUS_GOOD && (first || (!down && !key.count && ms >= next_paper))) {
            status = sane_control_option(h, paper, SANE_ACTION_GET_VALUE, &loaded, NULL);
            next_paper = ms + 120;
        }
        if (status != SANE_STATUS_GOOD) {
            fprintf(stderr, "Sensorabfrage: %s\n", sane_strstatus(status));
            return ERROR;
        }
        if (first) {
            fprintf(probe ? stdout : stderr, "ScanSnap bereit (Taste=%d, Papier=%d).\n", down, loaded);
            if (probe) return 0;
            first = 0;
        }
        int previous = key.count;
        int64_t last = key.since;
        int rising = key.armed && down;
        int action = button_event(&key, down, ms);
        if (key.count != previous) {
            /* stdout carries just the pulse number for the desktop preview.
               The return code still selects the mode after the last press. */
            fprintf(stderr, "Scan-Taste: Impuls %d", key.count);
            if (previous) fprintf(stderr, " (+%lld ms)", (long long)(key.since - last));
            fputs(".\n", stderr);
            printf("%d\n", key.count);
            fflush(stdout);
        } else if (rising && !action) {
            fprintf(stderr, "Scan-Taste: Prellen nach %lld ms ignoriert.\n", (long long)(ms - last));
        }
        if (!stopping && action) return action;
    }
    return PAUSE;
}

int main(int argc, char **argv) {
    if (argc != 2 && !(argc == 3 && !strcmp(argv[2], "--probe"))) return ERROR;
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    int fd = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
    if (fd < 0 || inotify_add_watch(fd, "/usr/bin/skanpage",
                                    IN_OPEN | IN_MOVE_SELF | IN_DELETE_SELF) < 0) {
        perror("Skanpage");
        return ERROR;
    }
    SANE_Status status = sane_init(NULL, NULL);
    if (status != SANE_STATUS_GOOD) return ERROR;
    SANE_Handle h;
    status = sane_open(argv[1], &h);
    int result = ERROR;
    if (status == SANE_STATUS_GOOD) {
        result = watch(h, fd, argc == 3);
        sane_close(h);
    } else {
        fprintf(stderr, "ScanSnap: %s\n", sane_strstatus(status));
    }
    sane_exit();
    close(fd);
    return result;
}
