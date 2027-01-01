// Starts the library as an iPhone app does, asks it one thing, and lets it end. See make-library.sh.
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "FromCamera.h"

static int in[2], out[2], over = -1;

static void *run(void *_) {
    over = FromCameraHelper(in[0], out[1]);
    return NULL;
}

int main(void) {
    char dir[] = "/tmp/from-camera.XXXXXX", ask[400], said[8192];
    pthread_t t;
    size_t have = 0;
    ssize_t n;
    if (!mkdtemp(dir) || pipe(in) || pipe(out) || pthread_create(&t, NULL, run, NULL)) return 2;
    snprintf(ask, sizeof ask, "{\"dir\":\"%s/d\",\"photos\":\"%s/p\",\"collect\":true}\n{\"do\":\"waiting\",\"n\":7}\n", dir, dir);
    write(in[1], ask, strlen(ask));
    while (have < sizeof said - 1 && (n = read(out[0], said + have, sizeof said - 1 - have)) > 0) {
        have += n;
        said[have] = 0;
        if (strstr(said, "\"n\":7") && strstr(said, "\"doing\":\"setup\"")) {
            close(in[1]);
            pthread_join(t, NULL);
            puts(said);
            return over;
        }
    }
    return 3;
}
