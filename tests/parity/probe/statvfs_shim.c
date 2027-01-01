/*
 * LD_PRELOAD shim for the opt-in parity probe only (tests/parity).
 *
 * capacity() in src/metrics_linux.blood calls statvfs(3) through an extern
 * service, which cannot be replaced from Blood. This shim answers statvfs()
 * from the fixture table named by BLOODTOP_PARITY_STATVFS so the real
 * capacity()/metric_lines() code runs without real mounts. Every path that is
 * not in the table fails with ENOENT: the host's filesystems are never read.
 *
 * Table format, one mount per line: blocks<TAB>free_blocks<TAB>fragment_size<TAB>path
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statvfs.h>

#define SENTINEL "/__bloodtop_parity_statvfs_shim__"

int statvfs(const char *path, struct statvfs *out) {
    memset(out, 0, sizeof *out);
    if (strcmp(path, SENTINEL) == 0) {
        out->f_bsize = out->f_frsize = 4096;
        out->f_blocks = 1;
        return 0;
    }
    const char *table = getenv("BLOODTOP_PARITY_STATVFS");
    FILE *file = table ? fopen(table, "r") : NULL;
    if (!file) {
        errno = ENOENT;
        return -1;
    }
    char line[8192];
    while (fgets(line, sizeof line, file)) {
        unsigned long long blocks, bfree, fragment;
        int used = 0;
        if (sscanf(line, "%llu\t%llu\t%llu\t%n", &blocks, &bfree, &fragment, &used) != 3 || used == 0) continue;
        char *mount = line + used;
        mount[strcspn(mount, "\n")] = 0;
        if (strcmp(mount, path) != 0) continue;
        out->f_bsize = out->f_frsize = fragment;
        out->f_blocks = blocks;
        out->f_bfree = out->f_bavail = bfree;
        fclose(file);
        return 0;
    }
    fclose(file);
    errno = ENOENT;
    return -1;
}
