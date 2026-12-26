/* Only read the ScanSnap sensors. Exit code 10 is a new button press. */
#include <poll.h>
#include <sane/sane.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <unistd.h>

enum { ERROR = 1, PRESSED = 10, PAUSE = 11 };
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

static int watch(SANE_Handle h, int fd, int probe) {
    int button = sensor(h, "scan"), paper = sensor(h, "page-loaded");
    if (button < 0 || paper < 0) {
        fprintf(stderr, "Scan-Taste oder Papiersensor fehlt.\n");
        return ERROR;
    }

    struct pollfd app = { .fd = fd, .events = POLLIN };
    int armed = 0, first = 1;
    while (!stopping) {
        /* Skanpage must get the USB interface before it opens the device. */
        int event = poll(&app, 1, first ? 0 : 150);
        if (stopping || event > 0) return PAUSE;
        if (event < 0) return ERROR;
        SANE_Bool down = 0, loaded = 0;
        SANE_Status status = sane_control_option(h, button, SANE_ACTION_GET_VALUE, &down, NULL);
        if (status == SANE_STATUS_GOOD)
            status = sane_control_option(h, paper, SANE_ACTION_GET_VALUE, &loaded, NULL);
        if (status != SANE_STATUS_GOOD) {
            fprintf(stderr, "Sensorabfrage: %s\n", sane_strstatus(status));
            return ERROR;
        }
        if (first) {
            printf("ScanSnap bereit (Taste=%d, Papier=%d).\n", down, loaded);
            fflush(stdout);
            if (probe) return 0;
            first = 0;
        }
        /* Require a release after opening. A held key must not repeat a job. */
        if (!down) armed = 1;
        if (armed && down && !stopping) return PRESSED;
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
