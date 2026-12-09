// pidx: parallel git index-pack. Writes .idx (v2) and .rev files byte-identical to `git index-pack`.
//
// Pass 1  The pack is split into 16*T chunks (dynamic schedule). Each chunk synchronizes on the first offset
//         whose next 3 objects decode, then walks past its end doing all of git's pass-1 work: zlib inflate
//         (Adler-32 checked), CRC32 of the raw bytes, sha1dc of non-delta objects. Objects over 16 MB are
//         inflated and hashed by two pipelined threads. Chunks are stitched; a mismatch is repaired by a
//         sequential re-walk, so the result is exact even when a guess was wrong.
//         One extra thread computes the whole-pack sha1dc checksum concurrently with everything else.
// Pass 2  Delta trees (OFS_DELTA by offset, REF_DELTA by base name) are resolved with OpenMP tasks
//         (default), level by level (--level), or on the GPU (--gpu, see pidx_gpu.cu).
// Output  Names are sorted in 256 fanout buckets in parallel; .idx v2 (fanout, names, CRC32, 32/64-bit
//         offsets, checksums) and .rev are filled in parallel.
//
// Build:  see the Makefile.   Usage: pidx --help
#define _GNU_SOURCE
#include <stdio.h>
#include <stdarg.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <pthread.h>
#include <omp.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <zlib.h>
#include <openssl/sha.h>
#include "sha1.h"   /* third_party/sha1dc */

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
// _exit, not exit: in GPU builds gpu_prewarm() may still be initializing CUDA on its own thread, and the
// runtime's exit-time teardown racing with that initialization crashes (exit 139 instead of 128)
static void die(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt); fputs("fatal: ", stderr); vfprintf(stderr, fmt, ap); fputc('\n', stderr); va_end(ap);
    fflush(stdout); fflush(stderr); _exit(128);
}
static void usage(void) {
    fprintf(stderr,
        "usage: pidx [options] <pack-file>\n"
        "  -o <file>          write the .idx here\n"
        "  --rev <file>       write the .rev (reverse index) here\n"
        "  -t <n>             threads (default: all)\n"
        "  --sha1=dc          collision-detecting SHA-1, git's C sha1dc (default)\n"
        "  --sha1=dc-rs       sha1dc from the Rust sha1dc crate (pidx-rs, pidx-gpu-rs builds)\n"
        "  --sha1=plain       plain SHA-1 without collision detection (for comparison only)\n"
        "  --level            CPU pass 2 level by level instead of task-parallel\n"
        "  --cpt <n>          pass-1 chunks per thread (default 16)\n"
        "  --probe-objs <n>   pass-1 probe: objects that must decode to accept an offset (default 3)\n"
        "  --probe-accept <MB> pass-1 probe: inflated output that accepts at once (default 4, 0 = never)\n"
        "GPU builds (pidx-gpu, pidx-gpu-rs):\n"
        "  --gpu              resolve deltas on the GPU (packs smaller than --gpu-min use the CPU)\n"
        "  --gpu-min <GB>     minimum pack size for the GPU path (default 1, 0 = always)\n"
        "  --budget <GB>      GPU memory budget (default: free memory - 8 GB)\n"
        "  --bigh <MB>        objects above this are hashed with sha1dc on the CPU (default 2)\n"
        "  --blk <KB>         deltas at least this large are applied by a whole thread block (default 8)\n"
        "  --cpudc            compute all sha1dc on the CPU (pipelined with the GPU)\n"
        "  --split/--nosplit  force/forbid two pipelined device work areas\n"
        "  --pageable         pageable instead of pinned staging buffers\n"
        "  --nosort           do not sort deltas by size within a level\n");
}

// ---------------------------------------------------------------- hashing (sha1dc or plain)
int use_dc = 1;
static int dc_rs = 0;     // 1: CPU sha1dc via the Rust sha1dc crate (SIMD), as in Schindelin's git patch
#ifdef PIDX_RSDC
void *rsdc_new(void); void rsdc_update(void *, const void *, size_t); int rsdc_final(void *, unsigned char *); void rsdc_free(void *);
#endif
typedef struct { SHA1_CTX dc; SHA_CTX ss; void *rs; } hctx;
static void h_init(hctx *c) {
#ifdef PIDX_RSDC
    if (use_dc && dc_rs) { c->rs = rsdc_new(); return; }
#endif
    if (use_dc) { SHA1DCInit(&c->dc); SHA1DCSetSafeHash(&c->dc, 0); } else SHA1_Init(&c->ss);
}
static void h_upd(hctx *c, const void *p, size_t n) {
#ifdef PIDX_RSDC
    if (use_dc && dc_rs) { rsdc_update(c->rs, p, n); return; }
#endif
    if (use_dc) { const char *q = p; while (n) { size_t k = n > (1u << 30) ? (1u << 30) : n; SHA1DCUpdate(&c->dc, q, k); q += k; n -= k; } }
    else SHA1_Update(&c->ss, p, n);
}
static void h_fin(hctx *c, unsigned char *md) {
#ifdef PIDX_RSDC
    if (use_dc && dc_rs) { if (rsdc_final(c->rs, md)) die("SHA-1 collision attack detected"); return; }
#endif
    if (use_dc) { if (SHA1DCFinal(md, &c->dc)) die("SHA-1 collision attack detected"); }
    else SHA1_Final(md, &c->ss);
}
static void h_abort(hctx *c) {   // drop a context without finishing it (only the Rust hasher owns heap memory)
#ifdef PIDX_RSDC
    if (use_dc && dc_rs) { rsdc_free(c->rs); return; }
#endif
    (void)c;
}
static const char *tname[] = {"", "commit", "tree", "blob", "tag"};
void hash_obj(int type, const unsigned char *data, uint64_t size, unsigned char *md) {
    hctx c; char hdr[64]; int hl = sprintf(hdr, "%s %lu", tname[type], (unsigned long)size) + 1;
    h_init(&c); h_upd(&c, hdr, hl); h_upd(&c, data, size); h_fin(&c, md);
}

// ---------------------------------------------------------------- pack parsing
const unsigned char *pk, *pend;   // pend = start of trailer
#include "pidx.h"

static int parse_hdr(const unsigned char *p, int *type, uint64_t *size, uint64_t *ofs) {
    const unsigned char *q = p;
    if (q >= pend) return 0;
    unsigned c = *q++; *type = (c >> 4) & 7;
    uint64_t sz = c & 15; int sh = 4;
    while (c & 0x80) { if (q >= pend || sh > 60) return 0; c = *q++; sz |= (uint64_t)(c & 0x7f) << sh; sh += 7; }
    *size = sz;
    if (*type == 0 || *type == 5) return 0;
    if (*type == 7) { if (q + 20 > pend) return 0; q += 20; }   // REF_DELTA: 20-byte base object name
    else if (*type == 6) {
        if (q >= pend) return 0;
        c = *q++; uint64_t o = c & 0x7f; int n = 0;
        while (c & 0x80) { if (q >= pend || ++n > 9) return 0; c = *q++; o = ((o + 1) << 7) | (c & 0x7f); }
        *ofs = o;
        if (o == 0 || o > (uint64_t)(p - pk) - 12) return 0;
    }
    const unsigned char *z = q;
    if (z + 2 > pend || (z[0] & 0x0f) != 8 || (z[0] >> 4) > 7 || ((z[0] << 8) | z[1]) % 31 || (z[1] & 0x20)) return 0;
    return (int)(q - p);
}

#define OBUF (1u << 20)
// pass-1 probe: a candidate offset is accepted when probe_objs consecutive objects decode, or when one of them
// inflates probe_accept bytes of valid output (--probe-objs / --probe-accept, for the sensitivity study)
static int probe_objs = 3; static uint64_t probe_accept = 4ull << 20;
#define BIG (16ull << 20)              // objects above this: inflate and hash in two pipelined threads
#define NSLOT 8
#define SLOT (4u << 20)
typedef struct {
    hctx *hc; unsigned char *buf[NSLOT]; size_t len[NSLOT]; int head, tail, done;
    pthread_mutex_t m; pthread_cond_t cv;
} hpipe_t;
static void *hpipe_consumer(void *a) {
    hpipe_t *hp = a;
    for (;;) {
        pthread_mutex_lock(&hp->m);
        while (hp->head == hp->tail && !hp->done) pthread_cond_wait(&hp->cv, &hp->m);
        if (hp->head == hp->tail && hp->done) { pthread_mutex_unlock(&hp->m); break; }
        int s = hp->tail % NSLOT; pthread_mutex_unlock(&hp->m);
        h_upd(hp->hc, hp->buf[s], hp->len[s]);
        pthread_mutex_lock(&hp->m); hp->tail++; pthread_cond_broadcast(&hp->cv); pthread_mutex_unlock(&hp->m);
    }
    return NULL;
}
typedef struct { const unsigned char *p; uint64_t n; uLong crc; } crcseg_t;
static void *crc_seg(void *a) { crcseg_t *c = a; c->crc = crc32(0, c->p, (uInt)c->n); return NULL; }
static uint32_t crc_parallel(const unsigned char *p, uint64_t n) {   // for big objects: 8 segments + crc32_combine
    if (n < (64u << 20)) return crc32(0, p, (uInt)n);
    enum { K = 8 }; crcseg_t s[K]; pthread_t t[K]; uint64_t q = n / K;
    for (int k = 0; k < K; k++) { s[k].p = p + k * q; s[k].n = k == K - 1 ? n - k * q : q; pthread_create(&t[k], NULL, crc_seg, &s[k]); }
    uLong c = 0; for (int k = 0; k < K; k++) { pthread_join(t[k], NULL); c = k ? crc32_combine(c, s[k].crc, (z_off_t)s[k].n) : s[k].crc; }
    return (uint32_t)c;
}
typedef struct { z_stream zs; unsigned char *buf; long infl; } ws_t;   // infl: probes whose header passed (inflate tried)
static void ws_init(ws_t *w) { memset(w, 0, sizeof *w); if (inflateInit(&w->zs) != Z_OK) die("zlib"); w->buf = malloc(OBUF); }
static void ws_free(ws_t *w) { inflateEnd(&w->zs); free(w->buf); }

// zlib takes at most 4 GB of input per call: top the input window up from the mapped pack as it drains
static void zrefill(z_stream *zs) {
    if (!zs->avail_in) { uint64_t r = (uint64_t)(pend - zs->next_in); zs->avail_in = r > 0x7fffffff ? 0x7fffffff : (uInt)r; }
}

// Consume one object at p. full=1: fill *o (crc, sha of bases). Returns next offset or 0 if not a valid object.
// Output is streamed through a 1 MiB buffer, so huge blobs never need to be held in memory (bigFileThreshold).
static uint64_t step(ws_t *w, uint64_t p, int full, obj_t *o) {
    int type; uint64_t size, ofs = 0;
    int h = parse_hdr(pk + p, &type, &size, &ofs);
    if (!h) return 0;
    if (!full) w->infl++;
    inflateReset(&w->zs);
    const unsigned char *in = pk + p + h;
    w->zs.next_in = (Bytef *)in; w->zs.avail_in = 0;
    hctx hc; int hashing = full && type <= 4;
    if (hashing) { char hdr[64]; int hl = sprintf(hdr, "%s %lu", tname[type], (unsigned long)size) + 1; h_init(&hc); h_upd(&hc, hdr, hl); }
    uint64_t out = 0, rs = size; int r;
    if (hashing && size > BIG) {   // pipelined: this thread inflates, a helper thread runs sha1dc
        hpipe_t hp; memset(&hp, 0, sizeof hp); hp.hc = &hc; pthread_mutex_init(&hp.m, NULL); pthread_cond_init(&hp.cv, NULL);
        for (int k = 0; k < NSLOT; k++) hp.buf[k] = malloc(SLOT);
        pthread_t th; pthread_create(&th, NULL, hpipe_consumer, &hp);
        int bad = 0;
        do {
            pthread_mutex_lock(&hp.m); while (hp.head - hp.tail >= NSLOT) pthread_cond_wait(&hp.cv, &hp.m); pthread_mutex_unlock(&hp.m);
            int sl = hp.head % NSLOT;
            w->zs.next_out = hp.buf[sl]; w->zs.avail_out = SLOT; zrefill(&w->zs);
            r = inflate(&w->zs, Z_NO_FLUSH);
            uint64_t got = SLOT - w->zs.avail_out;
            if ((r != Z_OK && r != Z_STREAM_END) || out + got > size || (r == Z_OK && got == 0 && w->zs.avail_in == 0)) { bad = 1; break; }
            out += got;
            if (got) { pthread_mutex_lock(&hp.m); hp.len[sl] = got; hp.head++; pthread_cond_broadcast(&hp.cv); pthread_mutex_unlock(&hp.m); }
        } while (r != Z_STREAM_END);
        pthread_mutex_lock(&hp.m); hp.done = 1; pthread_cond_broadcast(&hp.cv); pthread_mutex_unlock(&hp.m);
        pthread_join(th, NULL);
        for (int k = 0; k < NSLOT; k++) free(hp.buf[k]);
        if (bad || out != size) goto fail;
        uint64_t next = p + h + w->zs.total_in;
        o->off = p; o->next = next; o->size = size; o->type = type; o->hdr = h; o->rsize = size; o->depth = 0;
        o->base_off = 0; o->base = -1; o->real = type;
        o->crc = crc_parallel(pk + p, next - p);
        h_fin(&hc, o->sha);
        return next;
    }
    do {
        w->zs.next_out = w->buf; w->zs.avail_out = OBUF; zrefill(&w->zs);
        r = inflate(&w->zs, Z_NO_FLUSH);
        uint64_t got = OBUF - w->zs.avail_out;
        if (r != Z_OK && r != Z_STREAM_END) goto fail;
        out += got;
        if (out > size) goto fail;
        if (!full && out >= probe_accept) return UINT64_MAX;   // probe: long valid output is enough evidence
        if (hashing && got) h_upd(&hc, w->buf, got);
        if (full && type >= 6 && out == got && got) {   // first output block holds the delta header
            const unsigned char *d = w->buf, *e = w->buf + got; uint64_t v; int sh; unsigned c;
            for (int k = 0; k < 2; k++) { v = 0; sh = 0; do { if (d >= e || sh > 63) { v = ~0ull; break; } c = *d++; v |= (uint64_t)(c & 0x7f) << sh; sh += 7; } while (c & 0x80); rs = v; }
        }
        if (r == Z_OK && got == 0 && w->zs.avail_in == 0) goto fail;   // input ran out at the trailer
    } while (r != Z_STREAM_END);
    if (out != size) goto fail;
    uint64_t next = p + h + w->zs.total_in;
    if (full) {
        o->off = p; o->next = next; o->size = size; o->type = type; o->hdr = h; o->rsize = rs; o->depth = 0;
        o->base_off = type == 6 ? p - ofs : 0; o->base = -1; o->real = type <= 4 ? type : 0;
        o->crc = next - p > (64u << 20) ? crc_parallel(pk + p, next - p) : crc32(0, pk + p, (uInt)(next - p));
        if (hashing) h_fin(&hc, o->sha);
    }
    return next;
fail:
    if (hashing) h_abort(&hc);
    return 0;
}

typedef struct { obj_t *v; size_t n, cap; uint64_t lo, hi, exit; long probes, near, infl; int acc; double t, tp; } chunk_t;
static obj_t *push(chunk_t *c) { if (c->n == c->cap) { c->cap = c->cap ? c->cap * 2 : 4096; c->v = realloc(c->v, c->cap * sizeof(obj_t)); } return &c->v[c->n++]; }

// ---------------------------------------------------------------- whole-pack checksum thread
static unsigned char pack_sum[20]; static double t_packsum;
static void *packsum_thread(void *a) {
    double t0 = now(); hctx c; h_init(&c);
    uint64_t L = (uint64_t)(pend - pk), B = 1 << 24;
    for (uint64_t o = 0; o < L; o += B) h_upd(&c, pk + o, o + B > L ? L - o : B);
    h_fin(&c, pack_sum); t_packsum = now() - t0; return a;
}

// ---------------------------------------------------------------- delta application
// delta header varint; more than 10 bytes (shift past 63) is corrupt and must not be shifted (undefined in C)
static uint64_t dvar(const unsigned char **p, const unsigned char *e) {
    uint64_t v = 0; int sh = 0; unsigned c;
    do { if (*p >= e || sh > 63) return ~0ull; c = *(*p)++; v |= (uint64_t)(c & 0x7f) << sh; sh += 7; } while (c & 0x80);
    return v;
}
// returns malloc'ed result or NULL on corrupt delta
static unsigned char *patch(const unsigned char *src, uint64_t ssz, const unsigned char *d, uint64_t dsz, uint64_t *osz) {
    const unsigned char *e = d + dsz;
    if (dvar(&d, e) != ssz) return NULL;
    uint64_t n = dvar(&d, e); if (n == ~0ull) return NULL;
    unsigned char *out = malloc(n ? n : 1), *o = out, *oe = out + n;
    if (!out) die("out of memory allocating %llu bytes for a delta result", (unsigned long long)n);
    while (d < e) {
        unsigned c = *d++;
        if (c & 0x80) {
            uint64_t off = 0, sz = 0;
            for (int i = 0; i < 4; i++) if (c & (1 << i)) { if (d >= e) goto bad; off |= (uint64_t)*d++ << (8 * i); }
            for (int i = 0; i < 3; i++) if (c & (0x10 << i)) { if (d >= e) goto bad; sz |= (uint64_t)*d++ << (8 * i); }
            if (!sz) sz = 0x10000;
            if (off + sz > ssz || sz > (uint64_t)(oe - o)) goto bad;
            memcpy(o, src + off, sz); o += sz;
        } else if (c) {
            if (c > (uint64_t)(oe - o) || c > (uint64_t)(e - d)) goto bad;
            memcpy(o, d, c); o += c; d += c;
        } else goto bad;
    }
    if (o != oe) goto bad;
    *osz = n; return out;
bad: free(out); return NULL;
}

// inflate an object's data fully into a malloc'ed buffer (in windows of at most 1 GB: zlib counts in 32 bits)
static unsigned char *inflate_obj(z_stream *zs, const obj_t *o) {
    unsigned char *b = malloc(o->size ? o->size : 1);
    if (!b) die("out of memory allocating %llu bytes for object at offset %llu", (unsigned long long)o->size, (unsigned long long)o->off);
    const unsigned char *ie = pk + o->next, *oe = b + o->size;
    inflateReset(zs);
    zs->next_in = (Bytef *)pk + o->off + o->hdr; zs->avail_in = 0;
    zs->next_out = b; zs->avail_out = 0;
    for (;;) {
        if (!zs->avail_in) { uint64_t r = (uint64_t)(ie - zs->next_in); zs->avail_in = r > (1u << 30) ? (1u << 30) : (uInt)r; }
        if (!zs->avail_out) { uint64_t r = (uint64_t)(oe - zs->next_out); zs->avail_out = r > (1u << 30) ? (1u << 30) : (uInt)r; }
        int r = inflate(zs, Z_NO_FLUSH);
        if (r == Z_STREAM_END) break;
        if (r != Z_OK) die("inflate failed in pass 2 (object at offset %llu)", (unsigned long long)o->off);
    }
    if (zs->next_out != oe) die("inflate failed in pass 2 (object at offset %llu)", (unsigned long long)o->off);
    return b;
}

// ---------------------------------------------------------------- pass 2: delta trees
obj_t *O; uint64_t N;
uint32_t *kid_beg, *kids;          // CSR children lists
int64_t ndelta_done;

static void resolve(uint32_t i, unsigned char *buf, uint64_t sz, uint64_t ra, uint64_t rb);
// REF_DELTA children: (base name, index) sorted by name; looked up once the base's name is known
typedef struct { unsigned char sha[20]; uint32_t idx; } ref_t;
static ref_t *refs; static uint64_t nref;
static unsigned char *ref_claimed;   // per name (indexed by the first refs[] slot of that name): children taken
static int cmp_ref(const void *a, const void *b) { return memcmp(a, b, 20); }
static int cmp_ref_idx(const void *a, const void *b) {   // name, then pack order (deterministic for duplicates)
    int c = memcmp(a, b, 20); if (c) return c;
    uint32_t x = ((const ref_t *)a)->idx, y = ((const ref_t *)b)->idx; return x < y ? -1 : x > y;
}
static void ref_range(const unsigned char *sha, uint64_t *lo, uint64_t *hi) {
    uint64_t a = 0, b = nref; while (a < b) { uint64_t m = (a + b) / 2; if (memcmp(refs[m].sha, sha, 20) < 0) a = m + 1; else b = m; }
    uint64_t c = a; while (c < nref && !memcmp(refs[c].sha, sha, 20)) c++;
    *lo = a; *hi = c;
}
// The REF_DELTA children of a name are expanded by the first object with that name that gets here; any
// duplicate of it (the same object stored twice) leaves them alone, as git index-pack does since 2.50.
// Bases are claimed in pack order (see main), so for them it is the first occurrence in the pack.
static void claim_refs(uint32_t i, uint64_t *ra, uint64_t *rb) {
    *ra = *rb = 0;
    if (!nref) return;
    uint64_t a, b; ref_range(O[i].sha, &a, &b);
    if (a < b && !__atomic_exchange_n(&ref_claimed[a], 1, __ATOMIC_ACQ_REL)) { *ra = a; *rb = b; }
}
static __thread z_stream *tzs;
static z_stream *my_zs(void) { if (!tzs) { tzs = calloc(1, sizeof(z_stream)); inflateInit(tzs); } return tzs; }
static void do_child(uint32_t c, const unsigned char *pbuf, uint64_t psz, int real) {
    unsigned char *d = inflate_obj(my_zs(), &O[c]);
    uint64_t osz; unsigned char *res = patch(pbuf, psz, d, O[c].size, &osz); free(d);
    if (!res) die("corrupt delta");
    O[c].real = real; hash_obj(real, res, osz, O[c].sha);
    __atomic_fetch_add(&ndelta_done, 1, __ATOMIC_RELAXED);
    uint64_t ra, rb; claim_refs(c, &ra, &rb);
    if (kid_beg[c + 1] > kid_beg[c] || rb > ra) resolve(c, res, osz, ra, rb); else free(res);
}
// resolves i's OFS_DELTA children and the REF_DELTA children refs[ra..rb) (claimed by the caller)
static void resolve(uint32_t i, unsigned char *buf, uint64_t sz, uint64_t ra, uint64_t rb) {   // owns buf
    int real = O[i].real;
    uint64_t nk = (kid_beg[i + 1] - kid_beg[i]) + (rb - ra);
    for (uint64_t k = 0; k < nk; k++) {
        uint32_t c = k < kid_beg[i + 1] - kid_beg[i] ? kids[kid_beg[i] + k] : refs[ra + k - (kid_beg[i + 1] - kid_beg[i])].idx;
        if (O[c].type == 6 && kid_beg[c + 1] == kid_beg[c] && !nref) do_child(c, buf, sz, real);   // leaf: inline
        else {
            #pragma omp task firstprivate(c) untied
            do_child(c, buf, sz, real);
        }
    }
    #pragma omp taskwait
    free(buf);
}
// Resolve the delta trees under the base objects r[0..n) (r == NULL: every object), task-parallel.
// Bases are claimed in the given order, so a duplicated base's first occurrence expands its REF_DELTA children.
void cpu_resolve_roots(const uint32_t *r, uint64_t n) {
    if (!r) n = N;
    #pragma omp parallel
    #pragma omp single
    {
        for (uint64_t k = 0; k < n; k++) {
            uint32_t i = r ? r[k] : (uint32_t)k;
            if (O[i].type > 4) continue;
            uint64_t ra, rb; claim_refs(i, &ra, &rb);
            if (kid_beg[i + 1] == kid_beg[i] && rb == ra) continue;
            #pragma omp task firstprivate(i, ra, rb) untied
            {
                unsigned char *b = inflate_obj(my_zs(), &O[i]);
                resolve(i, b, O[i].size, ra, rb);
            }
        }
    }
}

// ---------------------------------------------------------------- output
static void be32(unsigned char *p, uint32_t v) { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
// write to a temporary file next to path, then rename: path never holds a partial file
static void write_file(const char *path, const unsigned char *b, size_t n) {
    size_t pl = strlen(path); char *tmp = malloc(pl + 16); memcpy(tmp, path, pl); memcpy(tmp + pl, ".tmp-XXXXXX", 12);
    int fd = mkstemp(tmp);
    if (fd < 0) die("cannot create %s: %s", tmp, strerror(errno));
    mode_t um = umask(0); umask(um); fchmod(fd, 0666 & ~um);   // same mode as fopen() would give
    for (size_t o = 0; o < n;) {
        ssize_t w = write(fd, b + o, n - o > (1u << 30) ? (1u << 30) : n - o);
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) { int e = errno; unlink(tmp); die("cannot write %s: %s", tmp, strerror(e)); }
        o += (size_t)w;
    }
    if (close(fd)) { int e = errno; unlink(tmp); die("cannot write %s: %s", tmp, strerror(e)); }
    if (rename(tmp, path)) { int e = errno; unlink(tmp); die("cannot rename %s to %s: %s", tmp, path, strerror(e)); }
    free(tmp);
}

// option arguments: missing or malformed values are usage errors (exit 1), as for unknown options
static const char *opt_arg(int argc, char **argv, int *i) {
    if (*i + 1 >= argc) { fprintf(stderr, "option %s needs a value\n", argv[*i]); usage(); exit(1); }
    return argv[++*i];
}
static int opt_int(int argc, char **argv, int *i, int min) {
    const char *o = argv[*i], *a = opt_arg(argc, argv, i); char *e; long v = strtol(a, &e, 10);
    if (!*a || *e || v < min || v > 1000000) { fprintf(stderr, "invalid value for %s: %s\n", o, a); exit(1); }
    return (int)v;
}
static double opt_num(int argc, char **argv, int *i) {
    const char *o = argv[*i], *a = opt_arg(argc, argv, i); char *e; double v = strtod(a, &e);
    if (!*a || *e || !(v >= 0)) { fprintf(stderr, "invalid value for %s: %s\n", o, a); exit(1); }
    return v;
}

int main(int argc, char **argv) {
    int T = omp_get_max_threads(), cpt = 16, level = 0, gpu = 0, sortsz = 1, pinned = 1; double budget = 0;   /* 0 = auto */ double gpu_min_gb = 1.0; const char *idxp = NULL, *revp = NULL, *packp = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-t")) T = opt_int(argc, argv, &i, 1);
        else if (!strcmp(argv[i], "--cpt")) cpt = opt_int(argc, argv, &i, 1);
        else if (!strcmp(argv[i], "--probe-objs")) probe_objs = opt_int(argc, argv, &i, 1);
        else if (!strcmp(argv[i], "--probe-accept")) { double m = opt_num(argc, argv, &i); probe_accept = m > 0 ? (uint64_t)(m * 1048576) : UINT64_MAX; }
        else if (!strcmp(argv[i], "--sha1=plain")) use_dc = 0;
        else if (!strcmp(argv[i], "--sha1=dc")) use_dc = 1;
#ifdef PIDX_RSDC
        else if (!strcmp(argv[i], "--sha1=dc-rs")) { use_dc = 1; dc_rs = 1; }
#endif
        else if (!strcmp(argv[i], "--level")) level = 1;
        else if (!strcmp(argv[i], "--gpu")) gpu = 1;
        else if (!strcmp(argv[i], "--budget")) budget = opt_num(argc, argv, &i);
        else if (!strcmp(argv[i], "--gpu-min")) gpu_min_gb = opt_num(argc, argv, &i);
        else if (!strcmp(argv[i], "--nosort")) sortsz = 0;
        else if (!strcmp(argv[i], "--pageable")) pinned = 0;
#ifdef PIDX_GPU
        else if (!strcmp(argv[i], "--cpudc")) gpu_cpudc = 1;
        else if (!strcmp(argv[i], "--split")) gpu_split = 1;
        else if (!strcmp(argv[i], "--blk")) gpu_blk = (uint64_t)(opt_num(argc, argv, &i) * 1024);
        else if (!strcmp(argv[i], "--nosplit")) gpu_split = 0;
        else if (!strcmp(argv[i], "--bigh")) gpu_bigh = (uint64_t)(opt_num(argc, argv, &i) * 1048576);
#endif
        else if (!strcmp(argv[i], "-o")) idxp = opt_arg(argc, argv, &i);
        else if (!strcmp(argv[i], "--rev")) revp = opt_arg(argc, argv, &i);
        else if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) { usage(); return 0; }
        else if (argv[i][0] == '-') { fprintf(stderr, "unknown option %s\n", argv[i]); usage(); return 1; }
        else packp = argv[i];
    }
    if (!packp) { usage(); return 1; }
    (void)budget; (void)pinned; (void)sortsz;   /* used only by GPU builds */
    omp_set_num_threads(T);
    double t0 = now();
    int fd = open(packp, O_RDONLY); struct stat st; if (fd < 0 || fstat(fd, &st)) die("cannot open %s: %s", packp, strerror(errno));
    if (st.st_size < 32) die("not a pack: %s", packp);
#ifdef MAP_POPULATE
    pk = mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE | MAP_POPULATE, fd, 0);
#else   /* macOS: no MAP_POPULATE; ask for read-ahead instead */
    pk = mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (pk != MAP_FAILED) madvise((void *)pk, st.st_size, MADV_WILLNEED);
#endif
    if (pk == MAP_FAILED) die("cannot map %s: %s", packp, strerror(errno));
    if (memcmp(pk, "PACK", 4)) die("not a pack: %s", packp);
    uint32_t ver = (pk[4] << 24) | (pk[5] << 16) | (pk[6] << 8) | pk[7];
    if (ver != 2 && ver != 3) die("pack version %u unsupported", ver);
    pend = pk + st.st_size - 20;
    uint64_t L = st.st_size - 20;
    uint32_t nobj = (pk[8] << 24) | (pk[9] << 16) | (pk[10] << 8) | pk[11];
    pthread_t pth; pthread_create(&pth, NULL, packsum_thread, NULL);
    if (gpu && gpu_min_gb > 0 && (double)st.st_size < gpu_min_gb * 1e9) {   // small packs: GPU fixed costs outweigh the gain
        fprintf(stderr, "pidx: pack is %.2f GB < %.2f GB, using the CPU resolver (--gpu-min 0 to force the GPU)\n", st.st_size / 1e9, gpu_min_gb);
        gpu = 0;
    }
#ifdef PIDX_GPU
    pthread_t gth; static int pin_arg; pin_arg = pinned; if (gpu) pthread_create(&gth, NULL, gpu_prewarm, &pin_arg);
#endif
    double t_map = now() - t0;

    // ---- pass 1
    double t1 = now();
    int C = T == 1 ? 1 : T * cpt;
    chunk_t *W = calloc(C, sizeof(chunk_t));
    uint64_t chunk = (L - 12) / C;
    #pragma omp parallel
    {
        ws_t w; ws_init(&w);
        #pragma omp for schedule(dynamic, 1)
        for (int k = 0; k < C; k++) {
            double ts = now();
            uint64_t lo = 12 + k * chunk, hi = (k == C - 1) ? L : lo + chunk, p = lo;
            W[k].lo = lo; W[k].hi = hi;
            if (k > 0) {
                for (; p < hi; p++) {
                    W[k].probes++;
                    uint64_t q = p; int ok = 1;
                    for (int j = 0; j < probe_objs && q < L; j++) { q = step(&w, q, 0, NULL); if (!q) { ok = 0; if (j) W[k].near++; break; } if (q == UINT64_MAX) break; }
                    if (ok) { W[k].acc = 1; break; }
                }
            }
            W[k].tp = now() - ts; W[k].infl = w.infl; w.infl = 0;
            while (p < hi) { obj_t *o = push(&W[k]); uint64_t q = step(&w, p, 1, o); if (!q) { W[k].n--; break; } p = q; }
            W[k].exit = W[k].n ? W[k].v[W[k].n - 1].next : p;
            W[k].t = now() - ts;
        }
        ws_free(&w);
    }
    double t_walk = now() - t1;
    // stitch
    double t2 = now();
    long fixups = 0;
    size_t *from = calloc(C, sizeof(size_t)), *to = calloc(C, sizeof(size_t));
    chunk_t extra = {0};
    {
        ws_t w; ws_init(&w);
        uint64_t e = 12;
        for (int k = 0; k < C; k++) {
            chunk_t *c = &W[k]; from[k] = to[k] = 0;
            if (!c->n || c->exit <= e) continue;
            size_t a = 0, b = c->n; while (a < b) { size_t m = (a + b) / 2; if (c->v[m].off < e) a = m + 1; else b = m; }
            if (a < c->n && c->v[a].off == e) { from[k] = a; to[k] = c->n; e = c->exit; continue; }
            fixups++;   // re-walk sequentially from e until we meet this chunk's walk
            int met = 0;
            while (e < c->exit) {
                while (a < c->n && c->v[a].off < e) a++;
                if (a < c->n && c->v[a].off == e) { met = 1; break; }
                obj_t *o = push(&extra); uint64_t q = step(&w, e, 1, o);
                if (!q) die("pack is corrupted (object at offset %llu does not decode)", (unsigned long long)e);
                o->base = k;   // remember: these objects precede chunk k's tail
                e = q;
            }
            // Not met: the re-walk stepped over the rest of this chunk's (bogus) walk, which must not be used.
            // The last true object may end past c->exit while bogus objects still start between it and c->exit.
            if (met) { from[k] = a; to[k] = c->n; e = c->exit; }
            else from[k] = to[k] = 0;
        }
        if (e != L) {   // tail not covered by any chunk walk (rare: the last chunks synced falsely): finish sequentially
            while (e < L) { obj_t *o = push(&extra); uint64_t q = step(&w, e, 1, o); if (!q) die("pack is corrupted (object at offset %llu does not decode)", (unsigned long long)e); o->base = C; e = q; fixups++; }
        }
        ws_free(&w);
    }
    // gather into one array in pack order
    N = extra.n; for (int k = 0; k < C; k++) N += to[k] - from[k];
    if (N != nobj) { fprintf(stderr, "found %llu objects, header says %u\n", (unsigned long long)N, nobj); die("object count mismatch"); }
    O = malloc(N * sizeof(obj_t));
    {
        uint64_t x = 0; size_t ei = 0; uint64_t *dst = malloc((C + 1) * 8);
        for (int k = 0; k <= C; k++) {   // extras (rare) are copied here; chunk tails get their destination
            while (ei < extra.n && extra.v[ei].base == k) { O[x] = extra.v[ei++]; O[x].base = -1; x++; }
            if (k < C) { dst[k] = x; x += to[k] - from[k]; }
        }
        #pragma omp parallel for schedule(dynamic, 1)
        for (int k = 0; k < C; k++) if (to[k] > from[k]) memcpy(O + dst[k], W[k].v + from[k], (to[k] - from[k]) * sizeof(obj_t));
        int bad = 0;
        #pragma omp parallel for reduction(|:bad)
        for (uint64_t i = 1; i < N; i++) if (O[i].off != O[i - 1].next) bad = 1;
        if (bad) die("stitch error");
        free(dst);
    }
    // speculation statistics: how each chunk's guess fared, and the work spent on objects that were thrown away
    int s_ok = 0, s_resync = 0, s_disc = 0, s_empty = 0, s_nocand = 0; long s_near = 0, s_infl = 0;
    uint64_t s_bobj = 0, s_bbytes = 0, s_rbytes = 0; double s_tp = 0, s_waste = 0;
    for (int k = 0; k < C; k++) {
        chunk_t *c = &W[k]; s_near += c->near; s_infl += c->infl; s_tp += c->tp;
        if (!c->n) { s_empty++; if (k && !c->acc) s_nocand++; continue; }
        size_t used = to[k] - from[k];
        if (used == c->n) { s_ok++; continue; }
        if (used) s_resync++; else s_disc++;
        uint64_t bb = 0, all = c->v[c->n - 1].next - c->v[0].off;
        for (size_t i = 0; i < c->n; i++) if (i < from[k] || i >= to[k] || !used) bb += c->v[i].next - c->v[i].off;
        s_bobj += c->n - used; s_bbytes += bb;
        if (all) s_waste += (c->t - c->tp) * (double)bb / (double)all;
    }
    for (size_t i = 0; i < extra.n; i++) s_rbytes += extra.v[i].next - extra.v[i].off;
    size_t s_robj = extra.n;
    long probes = 0; double wmax = 0, wsum = 0;
    for (int k = 0; k < C; k++) { probes += W[k].probes; free(W[k].v); if (W[k].t > wmax) wmax = W[k].t; wsum += W[k].t; }
    free(W); free(extra.v);
    double t_stitch = now() - t2;

    // ---- pass 2
    double t3 = now();
    uint64_t nd = 0;
    kid_beg = calloc(N + 2, 4); kids = malloc((N + 1) * 4);
    nref = 0; for (uint64_t i = 0; i < N; i++) if (O[i].type == 7) nref++;
    if (nref) {
        refs = malloc(nref * sizeof(ref_t)); uint64_t r = 0;
        for (uint64_t i = 0; i < N; i++) if (O[i].type == 7) { memcpy(refs[r].sha, pk + O[i].off + O[i].hdr - 20, 20); refs[r].idx = i; r++; }
        qsort(refs, nref, sizeof(ref_t), cmp_ref);
        ref_claimed = calloc(nref, 1);
        if (gpu || level) { fprintf(stderr, "pidx: pack has %llu REF_DELTA objects, using the CPU tree resolver\n", (unsigned long long)nref); gpu = 0; level = 0; }
    }
    nd = nref;
    #pragma omp parallel for reduction(+:nd)
    for (uint64_t i = 0; i < N; i++) if (O[i].type == 6) {
        uint64_t bo = O[i].base_off; uint64_t a = 0, b = i;
        while (a < b) { uint64_t m = (a + b) / 2; if (O[m].off < bo) a = m + 1; else b = m; }
        if (a >= i || O[a].off != bo) die("delta base offset out of bound");
        O[i].base = (int32_t)a; nd++;
    }
    #pragma omp parallel for
    for (uint64_t i = 0; i < N; i++) if (O[i].base >= 0) __atomic_fetch_add(&kid_beg[O[i].base + 2], 1, __ATOMIC_RELAXED);
    for (uint64_t i = 0; i <= N; i++) kid_beg[i + 1] += kid_beg[i];
    #pragma omp parallel for
    for (uint64_t i = 0; i < N; i++) if (O[i].base >= 0) kids[__atomic_fetch_add(&kid_beg[O[i].base + 1], 1, __ATOMIC_RELAXED)] = i;
    if (gpu || level) for (uint64_t i = 0; i < N; i++) if (O[i].base >= 0) O[i].depth = O[O[i].base].depth + 1;   // bases precede deltas
    // now kid_beg[i]..kid_beg[i+1] are i's children
    double t_tree = now() - t3;
    double t4 = now();
    if (gpu) {
#ifdef PIDX_GPU
        pthread_join(gth, NULL);
        gpu_resolve(T, use_dc, budget, sortsz, pinned);
#else
        die("built without GPU support");
#endif
    } else if (!level) {
        cpu_resolve_roots(NULL, N);
    } else {
        // level-synchronous: buffers for current level, freed after the next level is built
        unsigned char **buf = calloc(N, sizeof(void *)); uint64_t *bsz = calloc(N, 8);
        uint32_t *cur = malloc(N * 4), *nxt = malloc(N * 4); uint64_t nc = 0;
        for (uint64_t i = 0; i < N; i++) if (O[i].type <= 4 && kid_beg[i + 1] > kid_beg[i]) cur[nc++] = i;
        #pragma omp parallel for schedule(dynamic, 64)
        for (uint64_t j = 0; j < nc; j++) {
            z_stream zs; memset(&zs, 0, sizeof zs); inflateInit(&zs);
            buf[cur[j]] = inflate_obj(&zs, &O[cur[j]]); bsz[cur[j]] = O[cur[j]].size; inflateEnd(&zs);
        }
        while (nc) {
            uint64_t nn = 0;
            for (uint64_t j = 0; j < nc; j++) for (uint32_t k = kid_beg[cur[j]]; k < kid_beg[cur[j] + 1]; k++) nxt[nn++] = kids[k];
            #pragma omp parallel
            {
                z_stream zs; memset(&zs, 0, sizeof zs); inflateInit(&zs);
                #pragma omp for schedule(dynamic, 64)
                for (uint64_t j = 0; j < nn; j++) {
                    uint32_t c = nxt[j], p = O[c].base;
                    unsigned char *d = inflate_obj(&zs, &O[c]); uint64_t osz;
                    unsigned char *res = patch(buf[p], bsz[p], d, O[c].size, &osz); free(d);
                    if (!res) die("corrupt delta");
                    O[c].real = O[p].real; hash_obj(O[c].real, res, osz, O[c].sha);
                    __atomic_fetch_add(&ndelta_done, 1, __ATOMIC_RELAXED);
                    if (kid_beg[c + 1] > kid_beg[c]) { buf[c] = res; bsz[c] = osz; } else free(res);
                }
                inflateEnd(&zs);
            }
            #pragma omp parallel for
            for (uint64_t j = 0; j < nc; j++) { free(buf[cur[j]]); buf[cur[j]] = NULL; }
            uint64_t m = 0; for (uint64_t j = 0; j < nn; j++) if (buf[nxt[j]]) cur[m++] = nxt[j];
            nc = m;
        }
        free(buf); free(bsz); free(cur); free(nxt);
    }
    double t_resolve = now() - t4;
    if ((uint64_t)ndelta_done != nd) {
        if ((uint64_t)ndelta_done > nd) die("resolved %lld deltas, but the pack has only %llu (internal error)", (long long)ndelta_done, (unsigned long long)nd);
        die("pack has %llu unresolved deltas", (unsigned long long)(nd - ndelta_done));
    }

    // ---- whole-pack checksum
    double t5 = now();
    pthread_join(pth, NULL);
    double t_sumwait = now() - t5;
    if (memcmp(pack_sum, pend, 20)) die("pack is corrupted (SHA1 mismatch)");

    // ---- sort + write
    double t6 = now();
    uint32_t *ord = malloc(N * 4);
    uint64_t fan[257] = {0};
    for (uint64_t i = 0; i < N; i++) fan[O[i].sha[0] + 1]++;
    for (int i = 0; i < 256; i++) fan[i + 1] += fan[i];
    ref_t *rec = malloc(N * sizeof(ref_t));   // contiguous (name, index) records sort much faster than indirect compares
    { uint64_t pos[256]; memcpy(pos, fan, sizeof pos); for (uint64_t i = 0; i < N; i++) { ref_t *r = &rec[pos[O[i].sha[0]]++]; memcpy(r->sha, O[i].sha, 20); r->idx = i; } }
    #pragma omp parallel for schedule(dynamic, 1)
    for (int b = 0; b < 256; b++) qsort(rec + fan[b], fan[b + 1] - fan[b], sizeof(ref_t), cmp_ref_idx);
    // duplicate objects are kept, as git index-pack does without --strict (equal names stay in pack order)
    #pragma omp parallel for
    for (uint64_t i = 0; i < N; i++) ord[i] = rec[i].idx;
    free(rec);
    double t_sort = now() - t6;
    double t7 = now();
    if (idxp) {
        uint64_t nlarge = 0; for (uint64_t i = 0; i < N; i++) if (O[i].off > 0x7fffffff) nlarge++;
        size_t sz = 8 + 1024 + N * 28 + nlarge * 8 + 40;
        unsigned char *f = malloc(sz), *p = f;
        memcpy(p, "\377tOc", 4); be32(p + 4, 2); p += 8;
        for (int i = 0; i < 256; i++, p += 4) be32(p, (uint32_t)fan[i + 1]);
        unsigned char *names = p, *crcs = p + N * 20, *o32 = crcs + N * 4, *o64 = o32 + N * 4;
        // large-offset slots are numbered in index order: per-block counts + prefix sums
        int nbk = 1024; uint64_t *lb = calloc(nbk + 1, 8), bs = (N + nbk - 1) / nbk;
        #pragma omp parallel for
        for (int k = 0; k < nbk; k++) { uint64_t c = 0; for (uint64_t j = k * bs; j < N && j < (k + 1) * bs; j++) c += O[ord[j]].off > 0x7fffffff; lb[k + 1] = c; }
        for (int k = 0; k < nbk; k++) lb[k + 1] += lb[k];
        #pragma omp parallel for
        for (int k = 0; k < nbk; k++) {
            uint64_t li = lb[k];
            for (uint64_t j = k * bs; j < N && j < (k + 1) * bs; j++) {
                obj_t *o = &O[ord[j]];
                memcpy(names + j * 20, o->sha, 20); be32(crcs + j * 4, o->crc);
                if (o->off > 0x7fffffff) { be32(o32 + j * 4, 0x80000000u | (uint32_t)li); be32(o64 + li * 8, o->off >> 32); be32(o64 + li * 8 + 4, (uint32_t)o->off); li++; }
                else be32(o32 + j * 4, (uint32_t)o->off);
            }
        }
        free(lb);
        p = o64 + nlarge * 8; memcpy(p, pend, 20); p += 20;
        SHA1(f, p - f, p); p += 20;
        write_file(idxp, f, p - f); free(f);
    }
    if (revp) {
        uint32_t *pos = malloc(N * 4);
        #pragma omp parallel for
        for (uint64_t j = 0; j < N; j++) pos[ord[j]] = j;
        size_t sz = 12 + N * 4 + 40; unsigned char *f = malloc(sz), *p = f;
        memcpy(p, "RIDX", 4); be32(p + 4, 1); be32(p + 8, 1); p += 12;
        #pragma omp parallel for
        for (uint64_t i = 0; i < N; i++) be32(p + 4 * i, pos[i]);   // O[] is in pack order
        p += 4 * N;
        memcpy(p, pend, 20); p += 20; SHA1(f, p - f, p); p += 20;
        write_file(revp, f, p - f); free(f); free(pos);
    }
    double t_write = now() - t7;
    double tot = now() - t0;
    printf("pidx T=%d sha1=%s mode=%s objects=%llu deltas=%llu chunks=%d probes=%ld fixups=%ld\n",
           T, use_dc ? (dc_rs ? "dc-rs" : "dc") : "plain", gpu ? "gpu" : level ? "level" : "tree", (unsigned long long)N, (unsigned long long)nd, C, probes, fixups);
    printf("  map %.3f | pass1 walk %.3f (chunk max %.3f, sum %.3f) stitch %.3f | tree %.3f resolve %.3f | packsum %.3f (wait %.3f) | sort %.3f write %.3f | total %.3f s\n",
           t_map, t_walk, wmax, wsum, t_stitch, t_tree, t_resolve, t_packsum, t_sumwait, t_sort, t_write, tot);
    printf("  spec probe_objs=%d accept_mb=%.2f | chunks ok %d resync %d discarded %d empty %d (no candidate %d) | probes %ld inflated %ld near %ld probe_t %.3f "
           "| bogus objs %llu MB %.2f waste_t %.3f | rewalk objs %zu MB %.2f\n",
           probe_objs, probe_accept == UINT64_MAX ? -1.0 : probe_accept / 1048576.0, s_ok, s_resync, s_disc, s_empty, s_nocand, probes, s_infl, s_near, s_tp,
           (unsigned long long)s_bobj, s_bbytes / 1048576.0, s_waste, s_robj, s_rbytes / 1048576.0);
    return 0;
}
