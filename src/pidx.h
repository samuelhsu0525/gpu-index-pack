// shared between pidx.c (CPU) and pidx_gpu.cu (GPU pass 2)
#pragma once
#include <stdint.h>
typedef struct {
    uint64_t off, next, base_off, size;   // size = inflated size (delta data size for deltas)
    uint64_t rsize;                        // reconstructed size (= size for bases, delta target size for deltas)
    uint16_t depth;
    uint32_t crc, hdr;                     // hdr = header length incl. ofs varint
    int32_t base;                          // index of base (deltas), -1 for bases
    uint8_t type, real;                    // type in pack (1-4, 6), real = resolved object type
    unsigned char sha[20];
} obj_t;
#ifdef __cplusplus
extern "C" {
#endif
extern const unsigned char *pk, *pend;
extern obj_t *O; extern uint64_t N;
extern uint32_t *kid_beg, *kids;
extern int64_t ndelta_done;
extern int use_dc;
void hash_obj(int type, const unsigned char *data, uint64_t size, unsigned char *md);
void *gpu_prewarm(void *arg);
extern int gpu_cpudc, gpu_split; extern uint64_t gpu_bigh, gpu_blk;
int gpu_resolve(int T, int use_dc, double budget_gb, int sortsz, int pinned);
void cpu_resolve_roots(const uint32_t *r, uint64_t n);   // CPU tree resolver for the given base objects
#ifdef __cplusplus
}
#endif
