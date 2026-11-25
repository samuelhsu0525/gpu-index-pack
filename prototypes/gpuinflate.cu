// gpuinflate: given a pack and the object table from packscan (true boundaries),
// inflate every object (a) on GPU with nvCOMP batched Deflate, (b) on CPU with zlib (1..T threads, OpenMP),
// and verify the GPU output byte-for-byte against zlib.
// build: nvcc -O2 -Xcompiler -fopenmp -I$NVCOMP/include -L$NVCOMP/lib64 -lnvcomp -lz -o gpuinflate gpuinflate.cu
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <vector>
#include <chrono>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <zlib.h>
#include <omp.h>
#include <cuda_runtime.h>
#include <nvcomp/deflate.h>

#define CK(x) do { cudaError_t e = (x); if (e != cudaSuccess) { fprintf(stderr, "%s:%d %s\n", __FILE__, __LINE__, cudaGetErrorString(e)); exit(1); } } while (0)
#define NK(x) do { nvcompStatus_t nk_ = (x); if (nk_ != nvcompSuccess) { fprintf(stderr, "%s:%d nvcomp %d\n", __FILE__, __LINE__, (int)nk_); exit(1); } } while (0)
static double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s file.pack table.bin [reps]\n", argv[0]); return 1; }
    int reps = argc > 3 ? atoi(argv[3]) : 3;
    int fd = open(argv[1], O_RDONLY); struct stat st; fstat(fd, &st);
    const unsigned char *pk = (const unsigned char *)mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE | MAP_POPULATE, fd, 0);
    FILE *f = fopen(argv[2], "rb"); uint64_t n, maxu; fread(&n, 8, 1, f); fread(&maxu, 8, 1, f);
    std::vector<uint64_t> off(n), clen(n), ulen(n), uoff(n + 1);
    for (uint64_t i = 0; i < n; i++) { fread(&off[i], 8, 1, f); fread(&clen[i], 8, 1, f); fread(&ulen[i], 8, 1, f); }
    fclose(f);
    uoff[0] = 0; for (uint64_t i = 0; i < n; i++) uoff[i + 1] = uoff[i] + ((ulen[i] + 7) & ~7ull);  // 8-byte aligned outputs
    uint64_t totc = 0; for (auto c : clen) totc += c;
    uint64_t totu = 0; for (auto u : ulen) totu += u;
    printf("objects %lu, compressed %.1f MB, inflated %.1f MB\n", n, totc / 1e6, totu / 1e6);

    // ---- CPU reference: raw inflate each object (windowBits -15), known boundaries
    std::vector<unsigned char> ref(uoff[n]);
    for (int T : {1, 8, 16, 32}) {
        double best = 1e9;
        for (int r = 0; r < reps; r++) {
            double t0 = now();
            #pragma omp parallel num_threads(T)
            {
                z_stream zs; memset(&zs, 0, sizeof zs); inflateInit2(&zs, -15);
                #pragma omp for schedule(dynamic, 256)
                for (uint64_t i = 0; i < n; i++) {
                    inflateReset(&zs);
                    zs.next_in = (Bytef *)pk + off[i]; zs.avail_in = clen[i];
                    zs.next_out = ref.data() + uoff[i]; zs.avail_out = ulen[i];
                    int rc = inflate(&zs, Z_FINISH);
                    if (rc != Z_STREAM_END || zs.total_out != ulen[i]) { fprintf(stderr, "zlib fail %lu rc %d\n", i, rc); exit(1); }
                }
                inflateEnd(&zs);
            }
            double t = now() - t0; if (t < best) best = t;
        }
        printf("CPU zlib, known boundaries, %2d threads: %.3f s  (%.0f MB/s inflated)\n", T, best, totu / 1e6 / best);
    }

    // ---- GPU nvCOMP batched deflate
    unsigned char *d_in, *d_out; CK(cudaMalloc(&d_in, totc)); CK(cudaMalloc(&d_out, uoff[n]));
    std::vector<uint64_t> coff(n); uint64_t c = 0; for (uint64_t i = 0; i < n; i++) { coff[i] = c; c += clen[i]; }
    std::vector<unsigned char> hin(totc);
    for (uint64_t i = 0; i < n; i++) memcpy(hin.data() + coff[i], pk + off[i], clen[i]);
    std::vector<void *> hip(n), hop(n); std::vector<size_t> hcb(n), hub(n);
    for (uint64_t i = 0; i < n; i++) { hip[i] = d_in + coff[i]; hop[i] = d_out + uoff[i]; hcb[i] = clen[i]; hub[i] = ulen[i] ? ulen[i] : 1; }
    void **d_ip, **d_op; size_t *d_cb, *d_ub, *d_ab; nvcompStatus_t *d_st;
    CK(cudaMalloc(&d_ip, n * 8)); CK(cudaMalloc(&d_op, n * 8)); CK(cudaMalloc(&d_cb, n * 8)); CK(cudaMalloc(&d_ub, n * 8));
    CK(cudaMalloc(&d_ab, n * 8)); CK(cudaMalloc(&d_st, n * sizeof(nvcompStatus_t)));
    CK(cudaMemcpy(d_ip, hip.data(), n * 8, cudaMemcpyHostToDevice)); CK(cudaMemcpy(d_op, hop.data(), n * 8, cudaMemcpyHostToDevice));
    CK(cudaMemcpy(d_cb, hcb.data(), n * 8, cudaMemcpyHostToDevice)); CK(cudaMemcpy(d_ub, hub.data(), n * 8, cudaMemcpyHostToDevice));
    nvcompBatchedDeflateDecompressOpts_t opts = nvcompBatchedDeflateDecompressDefaultOpts;
    size_t temp = 0; NK(nvcompBatchedDeflateDecompressGetTempSize(n, maxu, opts, &temp, uoff[n], 0));
    void *d_temp; CK(cudaMalloc(&d_temp, temp ? temp : 1));
    cudaStream_t s; CK(cudaStreamCreate(&s));
    cudaEvent_t e0, e1; cudaEventCreate(&e0); cudaEventCreate(&e1);
    double h2d_best = 1e9; float k_best = 1e9;
    for (int r = 0; r < reps + 1; r++) {
        double t0 = now(); CK(cudaMemcpy(d_in, hin.data(), totc, cudaMemcpyHostToDevice)); double h2d = now() - t0;
        cudaEventRecord(e0, s);
        NK(nvcompBatchedDeflateDecompressAsync((const void *const *)d_ip, d_cb, d_ub, d_ab, n, d_temp, temp, (void *const *)d_op, opts, d_st, s));
        cudaEventRecord(e1, s); CK(cudaStreamSynchronize(s));
        float ms; cudaEventElapsedTime(&ms, e0, e1);
        if (r > 0) { if (ms < k_best) k_best = ms; if (h2d < h2d_best) h2d_best = h2d; }   // r=0 is warm-up
    }
    printf("GPU nvCOMP deflate, known boundaries: kernel %.3f s (%.0f MB/s inflated), H2D (pageable) %.3f s, temp %.1f MB\n",
           k_best / 1e3, totu / 1e6 / (k_best / 1e3), h2d_best, temp / 1e6);

    // ---- verify
    std::vector<nvcompStatus_t> hst(n); std::vector<size_t> hab(n);
    CK(cudaMemcpy(hst.data(), d_st, n * sizeof(nvcompStatus_t), cudaMemcpyDeviceToHost));
    CK(cudaMemcpy(hab.data(), d_ab, n * 8, cudaMemcpyDeviceToHost));
    std::vector<unsigned char> got(uoff[n]); CK(cudaMemcpy(got.data(), d_out, uoff[n], cudaMemcpyDeviceToHost));
    uint64_t bad = 0;
    for (uint64_t i = 0; i < n; i++)
        if (hst[i] != nvcompSuccess || hab[i] != ulen[i] || memcmp(got.data() + uoff[i], ref.data() + uoff[i], ulen[i])) { if (bad < 5) fprintf(stderr, "mismatch obj %lu st %d len %zu/%lu\n", i, (int)hst[i], hab[i], ulen[i]); bad++; }
    printf("verify: %lu / %lu objects differ from zlib\n", bad, n);
    return 0;
}
