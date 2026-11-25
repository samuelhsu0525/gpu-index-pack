// bfind: parallel speculative object-boundary discovery for git packfiles (prototype of the
// index-pack "pass 1" replacement). Each thread syncs to a plausible object start inside its own
// chunk, walks (inflate + SHA-1 of base objects, same work as pass 1) past its chunk end, and the
// per-chunk walks are stitched: thread k's walk must contain thread k-1's exit offset.
// Verified against the object table written by packscan.
//
// build: gcc -O2 -fopenmp -o bfind bfind.c -lz -lcrypto
// usage: ./bfind file.pack table.bin
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <fcntl.h>
#include <omp.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <zlib.h>
#include <openssl/sha.h>

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static const unsigned char *pk, *pend;

static int parse_hdr(const unsigned char *p, int *type, uint64_t *size, uint64_t *ofs) {
    const unsigned char *q = p;
    if (q >= pend) return 0;
    unsigned c = *q++; *type = (c >> 4) & 7;
    uint64_t sz = c & 15; int sh = 4;
    while (c & 0x80) { if (q >= pend || sh > 60) return 0; c = *q++; sz |= (uint64_t)(c & 0x7f) << sh; sh += 7; }
    *size = sz;
    if (*type == 0 || *type == 5) return 0;
    if (*type == 6) {
        if (q >= pend) return 0;
        c = *q++; uint64_t o = c & 0x7f; int n = 0;
        while (c & 0x80) { if (q >= pend || ++n > 9) return 0; c = *q++; o = ((o + 1) << 7) | (c & 0x7f); }
        *ofs = o;
        if (o > (uint64_t)(p - pk) - 12) return 0;   // base must lie inside the pack, before us
    } else if (*type == 7) { if (q + 20 > pend) return 0; q += 20; }
    const unsigned char *z = q;                        // zlib header check
    if (z + 2 > pend || (z[0] & 0x0f) != 8 || (z[0] >> 4) > 7 || ((z[0] << 8) | z[1]) % 31 || (z[1] & 0x20)) return 0;
    return (int)(q - p);
}

typedef struct { z_stream zs; unsigned char *out; size_t cap; } ws_t;

// try to consume one object at p; returns next offset or 0 on failure. hash=1 -> SHA-1 base objects.
static uint64_t step(ws_t *w, uint64_t p, int hash) {
    int type; uint64_t size, ofs = 0;
    int h = parse_hdr(pk + p, &type, &size, &ofs);
    if (!h) return 0;
    if (size > (1ull << 31)) return 0;
    if (size + 1 > w->cap) { while (size + 1 > w->cap) w->cap *= 2; w->out = realloc(w->out, w->cap); }
    inflateReset(&w->zs);
    uint64_t avail = (uint64_t)(pend - (pk + p + h));
    w->zs.next_in = (Bytef *)pk + p + h; w->zs.avail_in = avail > 0x7fffffff ? 0x7fffffff : (uInt)avail;
    w->zs.next_out = w->out; w->zs.avail_out = (uInt)(size + 1);
    int r = inflate(&w->zs, Z_FINISH);
    if (r != Z_STREAM_END || w->zs.total_out != size) return 0;
    if (hash && type <= 4) {
        static const char *tn[] = {"", "commit", "tree", "blob", "tag"};
        char hdr[64]; int hl = sprintf(hdr, "%s %lu", tn[type], size) + 1;
        unsigned char md[20]; SHA_CTX c; SHA1_Init(&c); SHA1_Update(&c, hdr, hl); SHA1_Update(&c, w->out, size); SHA1_Final(md, &c);
    }
    return p + h + w->zs.total_in;
}

typedef struct { uint64_t *v; size_t n, cap; uint64_t exit; long tried, fp; } walk_t;
static void push(walk_t *w, uint64_t x) { if (w->n == w->cap) { w->cap = w->cap ? w->cap * 2 : 1024; w->v = realloc(w->v, w->cap * 8); } w->v[w->n++] = x; }

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s file.pack table.bin\n", argv[0]); return 1; }
    int fd = open(argv[1], O_RDONLY); struct stat st; fstat(fd, &st);
    pk = mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE | MAP_POPULATE, fd, 0);
    pend = pk + st.st_size - 20;
    uint64_t L = st.st_size - 20;
    FILE *f = fopen(argv[2], "rb"); uint64_t n, maxu; fread(&n, 8, 1, f); fread(&maxu, 8, 1, f);
    uint64_t *truth = malloc(n * 8);
    for (uint64_t i = 0; i < n; i++) { uint64_t a, b, c; fread(&a, 8, 1, f); fread(&b, 8, 1, f); fread(&c, 8, 1, f); truth[i] = a; }
    fclose(f);
    // truth[] holds raw-deflate start (= zlib start + 2); recover object start by walking sequentially once below

    int maxT = omp_get_max_threads();
    for (int T = 1; T <= maxT; T *= 2) {
        double t0 = now();
        walk_t *W = calloc(T, sizeof(walk_t));
        uint64_t chunk = (L - 12) / T;
        #pragma omp parallel num_threads(T)
        {
            int k = omp_get_thread_num();
            ws_t w; memset(&w, 0, sizeof w); inflateInit(&w.zs); w.cap = 1 << 20; w.out = malloc(w.cap);
            uint64_t lo = 12 + k * chunk, hi = (k == T - 1) ? L : lo + chunk;
            uint64_t p = lo;
            if (k > 0) {                                   // sync: first p whose next 3 objects all decode
                for (; p < hi; p++) {
                    W[k].tried++;
                    uint64_t q = p; int ok = 1;
                    for (int j = 0; j < 3 && q < L; j++) { q = step(&w, q, 0); if (!q) { ok = 0; break; } }
                    if (ok) break;
                    W[k].fp++;
                }
            }
            while (p < hi) { push(&W[k], p); uint64_t q = step(&w, p, 1); if (!q) { fprintf(stderr, "walk fail t%d at %lu\n", k, p); exit(1); } p = q; }
            W[k].exit = p;
            inflateEnd(&w.zs); free(w.out);
        }
        double t_par = now() - t0;
        // stitch
        long fix = 0; uint64_t total = 0;
        ws_t w; memset(&w, 0, sizeof w); inflateInit(&w.zs); w.cap = 1 << 20; w.out = malloc(w.cap);
        size_t *start = calloc(T, sizeof(size_t));
        for (int k = 1; k < T; k++) {
            uint64_t e = W[k - 1].exit;
            // find e in W[k].v (sorted ascending)
            size_t lo = 0, hi = W[k].n; while (lo < hi) { size_t m = (lo + hi) / 2; if (W[k].v[m] < e) lo = m + 1; else hi = m; }
            if (lo < W[k].n && W[k].v[lo] == e) { start[k] = lo; continue; }
            // mismatch: k-1 walked past k's sync region or k synced on a false start. Re-walk from e until we meet W[k].
            fix++;
            uint64_t p = e; walk_t extra = {0};
            while (1) {
                size_t a = 0, b = W[k].n; while (a < b) { size_t m = (a + b) / 2; if (W[k].v[m] < p) a = m + 1; else b = m; }
                if (a < W[k].n && W[k].v[a] == p) { start[k] = a; break; }
                if (p >= W[k].exit) { start[k] = W[k].n; W[k].exit = p; break; }
                push(&extra, p); p = step(&w, p, 1);
            }
            total += extra.n; // (offsets in extra would be merged into the final list)
        }
        double t_all = now() - t0;
        for (int k = 0; k < T; k++) total += W[k].n - start[k];
        // verify: object starts must map 1:1 to truth (truth = raw deflate start = obj start + hdr + 2)
        int okv = (total == n);
        if (okv) {
            uint64_t idx = 0;
            for (int k = 0; k < T && okv; k++)
                for (size_t j = start[k]; j < W[k].n; j++, idx++) {
                    int type; uint64_t size, ofs;
                    int h = parse_hdr(pk + W[k].v[j], &type, &size, &ofs);
                    if (W[k].v[j] + h + 2 != truth[idx]) { okv = 0; break; }
                }
        }
        long tried = 0, fp = 0; for (int k = 0; k < T; k++) { tried += W[k].tried; fp += W[k].fp; }
        printf("T=%2d  walk %.3f s, +stitch %.3f s  objects %lu/%lu %s  (sync probes %ld, false starts %ld, stitch fixups %ld)\n",
               T, t_par, t_all - t_par, total, n, okv ? "VERIFIED" : "MISMATCH", tried, fp, fix);
        for (int k = 0; k < T; k++) free(W[k].v);
        free(W); free(start); inflateEnd(&w.zs); free(w.out);
    }
    return 0;
}
