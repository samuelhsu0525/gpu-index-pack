// packscan: sequentially parse a git .pack (like index-pack pass 1) and report
//   - pass-1 cost split: inflate vs SHA-1 of base objects
//   - object/size statistics, delta-chain depth histogram (OFS_DELTA + REF_DELTA)
//   - how many byte positions look like a plausible object start (speculative boundary finding)
// Optionally dumps a raw-deflate batch file for the GPU inflate test.
//
// build: gcc -O2 -o packscan packscan.c -lz -lcrypto
// usage: ./packscan file.pack [dump.bin]
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <zlib.h>
#include <openssl/sha.h>

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

typedef struct {
    uint64_t off, data_off, clen, size;  // object start, zlib start, compressed len, inflated len
    int type;                            // 1..4 base, 6 ofs, 7 ref
    int64_t base;                        // index of base object (-1 if none / unresolved)
    unsigned char refsha[20];
    unsigned char sha[20];               // only for base objects
} obj_t;

// parse object header at p; returns header length or 0 if invalid
static int parse_hdr(const unsigned char *p, const unsigned char *end, int *type, uint64_t *size, uint64_t *ofs) {
    const unsigned char *q = p;
    if (q >= end) return 0;
    unsigned c = *q++;
    *type = (c >> 4) & 7;
    uint64_t sz = c & 15; int sh = 4;
    while (c & 0x80) { if (q >= end || sh > 60) return 0; c = *q++; sz |= (uint64_t)(c & 0x7f) << sh; sh += 7; }
    *size = sz;
    if (*type == 0 || *type == 5) return 0;
    if (*type == 6) {
        if (q >= end) return 0;
        c = *q++; uint64_t o = c & 0x7f; int n = 0;
        while (c & 0x80) { if (q >= end || ++n > 9) return 0; c = *q++; o = ((o + 1) << 7) | (c & 0x7f); }
        *ofs = o;
    } else if (*type == 7) {
        if (q + 20 > end) return 0;
        q += 20;
    }
    return (int)(q - p);
}

static int cmp_sha(const void *a, const void *b) { return memcmp(a, b, 20); }

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s file.pack [dump.bin]\n", argv[0]); return 1; }
    int fd = open(argv[1], O_RDONLY); struct stat st; fstat(fd, &st);
    size_t N = st.st_size;
    const unsigned char *pk = mmap(NULL, N, PROT_READ, MAP_PRIVATE | MAP_POPULATE, fd, 0);
    if (memcmp(pk, "PACK", 4)) { fprintf(stderr, "not a pack\n"); return 1; }
    uint32_t nobj = (pk[8] << 24) | (pk[9] << 16) | (pk[10] << 8) | pk[11];
    const unsigned char *end = pk + N - 20;
    obj_t *O = calloc(nobj, sizeof(obj_t));
    size_t outcap = 1 << 20; unsigned char *out = malloc(outcap);

    // ---- pass 1a: sequential inflate to find boundaries (this is the serial part of index-pack)
    double t0 = now(), t_sha = 0;
    uint64_t pos = 12, tot_c = 0, tot_u = 0, maxu = 0;
    z_stream zs; memset(&zs, 0, sizeof zs); inflateInit(&zs);
    for (uint32_t i = 0; i < nobj; i++) {
        int type; uint64_t size, ofs = 0;
        int h = parse_hdr(pk + pos, end, &type, &size, &ofs);
        if (!h) { fprintf(stderr, "bad header at %lu (obj %u)\n", pos, i); return 1; }
        obj_t *o = &O[i]; o->off = pos; o->type = type; o->size = size; o->base = -1;
        if (type == 6) o->base = (int64_t)(pos - ofs);           // offset for now, mapped to index below
        if (type == 7) memcpy(o->refsha, pk + pos + h - 20, 20);
        o->data_off = pos + h;
        if (size + 1 > outcap) { while (size + 1 > outcap) outcap *= 2; out = realloc(out, outcap); }
        inflateReset(&zs);
        zs.next_in = (unsigned char *)pk + o->data_off; zs.avail_in = (uInt)(end - (pk + o->data_off) > 0x7fffffff ? 0x7fffffff : end - (pk + o->data_off));
        zs.next_out = out; zs.avail_out = (uInt)(size + 1);
        int r = inflate(&zs, Z_FINISH);
        if (r != Z_STREAM_END || zs.total_out != size) { fprintf(stderr, "inflate fail obj %u r=%d\n", i, r); return 1; }
        o->clen = zs.total_in;
        if (type >= 1 && type <= 4) {                             // base object: hash "<type> <size>\0" + data
            double ts = now();
            static const char *tn[] = {"", "commit", "tree", "blob", "tag"};
            char hdr[64]; int hl = sprintf(hdr, "%s %lu", tn[type], size) + 1;
            SHA_CTX c; SHA1_Init(&c); SHA1_Update(&c, hdr, hl); SHA1_Update(&c, out, size); SHA1_Final(o->sha, &c);
            t_sha += now() - ts;
        }
        pos = o->data_off + o->clen;
        tot_c += o->clen; tot_u += size; if (size > maxu) maxu = size;
    }
    double t_pass1 = now() - t0;
    if (pos != N - 20) fprintf(stderr, "warning: parsed to %lu, pack data ends at %lu\n", pos, N - 20);

    // ---- map OFS_DELTA base offsets to indices (objects are in offset order -> binary search)
    uint64_t n_ofs = 0, n_ref = 0, n_base = 0, n_ref_unres = 0;
    for (uint32_t i = 0; i < nobj; i++) {
        if (O[i].type == 6) {
            n_ofs++;
            uint64_t want = (uint64_t)O[i].base; int64_t lo = 0, hi = i - 1, f = -1;
            while (lo <= hi) { int64_t m = (lo + hi) / 2; if (O[m].off == want) { f = m; break; } if (O[m].off < want) lo = m + 1; else hi = m - 1; }
            O[i].base = f;
        } else if (O[i].type == 7) n_ref++; else n_base++;
    }
    // REF_DELTA: only resolvable here if the base is a non-delta object (sha known); enough for stats
    if (n_ref) {
        typedef struct { unsigned char s[20]; uint32_t i; } se_t;
        se_t *S = malloc(sizeof(se_t) * n_base); uint64_t k = 0;
        for (uint32_t i = 0; i < nobj; i++) if (O[i].type <= 4) { memcpy(S[k].s, O[i].sha, 20); S[k].i = i; k++; }
        qsort(S, k, sizeof(se_t), cmp_sha);
        for (uint32_t i = 0; i < nobj; i++) if (O[i].type == 7) {
            se_t key; memcpy(key.s, O[i].refsha, 20);
            se_t *f = bsearch(&key, S, k, sizeof(se_t), cmp_sha);
            if (f) O[i].base = f->i; else n_ref_unres++;
        }
        free(S);
    }
    // depth = chain length (base objects depth 0); objects sorted by offset, OFS bases always earlier
    int *depth = calloc(nobj, sizeof(int)); int maxd = 0;
    for (uint32_t i = 0; i < nobj; i++) {
        if (O[i].type <= 4) { depth[i] = 0; continue; }
        int64_t b = O[i].base;
        if (b < 0) { depth[i] = -1; continue; }
        if (b > (int64_t)i) { depth[i] = -1; continue; }           // REF base later: skip for stats
        depth[i] = depth[b] < 0 ? -1 : depth[b] + 1;
        if (depth[i] > maxd) maxd = depth[i];
    }
    uint64_t *hist = calloc(maxd + 2, sizeof(uint64_t)); uint64_t unk = 0;
    for (uint32_t i = 0; i < nobj; i++) if (depth[i] >= 0) hist[depth[i]]++; else unk++;

    // ---- pass 1 again, inflate only (to separate parse+inflate from sha)
    printf("pack: %s\n  bytes %.1f MB, objects %u (base %lu, ofs_delta %lu, ref_delta %lu, ref unresolved %lu)\n",
           argv[1], N / 1e6, nobj, n_base, n_ofs, n_ref, n_ref_unres);
    printf("  compressed %.1f MB -> inflated %.1f MB (x%.2f), max object %.1f MB, avg clen %.0f B\n",
           tot_c / 1e6, tot_u / 1e6, (double)tot_u / tot_c, maxu / 1e6, (double)tot_c / nobj);
    printf("pass1 (sequential parse+inflate+sha of bases): %.2f s  (sha %.2f s, inflate/parse %.2f s) -> %.0f MB/s inflated\n",
           t_pass1, t_sha, t_pass1 - t_sha, tot_u / 1e6 / (t_pass1 - t_sha));
    printf("delta depth histogram (level = depth; objects per level = parallelism available per level):\n");
    for (int d = 0; d <= maxd; d++) if (hist[d]) printf("  depth %3d: %lu\n", d, hist[d]);
    if (unk) printf("  unknown depth (ref to later/unresolved): %lu\n", unk);

    // ---- speculative boundary finding: how many positions look like "valid header + zlib header"?
    double t1 = now(); uint64_t cand = 0, cand_strict = 0;
    for (uint64_t p = 12; p + 4 < N - 20; p++) {
        int type; uint64_t size, ofs = 0;
        int h = parse_hdr(pk + p, end, &type, &size, &ofs);
        if (!h || p + h + 2 > N - 20) continue;
        const unsigned char *z = pk + p + h;
        if ((z[0] & 0x0f) != 8 || (z[0] >> 4) > 7 || ((z[0] << 8) | z[1]) % 31 || (z[1] & 0x20)) continue;
        if (type == 6 && ofs > p) continue;
        cand++;
        if (type == 6) { // strict: OFS base offset must land exactly on a real object -> needs known boundaries; approximate with "base inside pack"
            cand_strict++;
        } else cand_strict++;
    }
    printf("speculative scan: %lu candidate starts for %u true objects (%.2fx), scan %.2f s single-thread\n",
           cand, nobj, (double)cand / nobj, now() - t1);

    // ---- optional dump for GPU test: [u32 n][u64 maxu] then per object [u64 off][u64 clen-2][u64 size], then raw pack copy
    if (argc >= 3) {
        FILE *f = fopen(argv[2], "wb");
        uint64_t n = nobj; fwrite(&n, 8, 1, f); fwrite(&maxu, 8, 1, f);
        for (uint32_t i = 0; i < nobj; i++) {
            uint64_t a = O[i].data_off + 2, b = O[i].clen - 2 - 4, c = O[i].size;   // strip zlib hdr + adler32
            fwrite(&a, 8, 1, f); fwrite(&b, 8, 1, f); fwrite(&c, 8, 1, f);
        }
        fclose(f);
        printf("dumped object table to %s\n", argv[2]);
    }
    return 0;
}
