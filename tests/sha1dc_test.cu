// Test + benchmark of the GPU port of sha1dc (sha1dc_dev.cuh) against git's C sha1dc.
// build: make test-sha1dc   usage: build/sha1dc_test [collision files, e.g. git's t/t0013/shattered-1.pdf]
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <time.h>
#include <cuda_runtime.h>
#include "sha1dc_dev.cuh"
#include "sha1.h"   /* third_party/sha1dc */
#define CK(x) do { cudaError_t e_ = (x); if (e_ != cudaSuccess) { fprintf(stderr, "%s:%d %s\n", __FILE__, __LINE__, cudaGetErrorString(e_)); exit(1); } } while (0)
static double now() { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

__global__ void k(int n, const unsigned char *data, const uint64_t *off, const uint64_t *len, unsigned char *out, int *coll) {
    int i = blockIdx.x * blockDim.x + threadIdx.x; if (i >= n) return;
    gdc::SHA1_CTX c; gdc::SHA1DCInit(&c); gdc::SHA1DCSetSafeHash(&c, 0);
    gdc::SHA1DCUpdate(&c, (const char *)data + off[i], len[i]);
    coll[i] = gdc::SHA1DCFinal(out + 20 * i, &c);
}
static void run(std::vector<std::vector<unsigned char>> &bufs, int check, const char *name) {
    int n = bufs.size(); std::vector<uint64_t> off(n), len(n); uint64_t tot = 0;
    for (int i = 0; i < n; i++) { off[i] = tot; len[i] = bufs[i].size(); tot += (len[i] + 15) & ~15ull; }
    std::vector<unsigned char> h(tot); for (int i = 0; i < n; i++) memcpy(h.data() + off[i], bufs[i].data(), len[i]);
    unsigned char *d, *dout; uint64_t *doff, *dlen; int *dcoll;
    CK(cudaMalloc(&d, tot + 64)); CK(cudaMalloc(&dout, n * 20)); CK(cudaMalloc(&doff, n * 8)); CK(cudaMalloc(&dlen, n * 8)); CK(cudaMalloc(&dcoll, n * 4));
    CK(cudaMemcpy(d, h.data(), tot, cudaMemcpyHostToDevice)); CK(cudaMemcpy(doff, off.data(), n * 8, cudaMemcpyHostToDevice)); CK(cudaMemcpy(dlen, len.data(), n * 8, cudaMemcpyHostToDevice));
    cudaEvent_t a, b; cudaEventCreate(&a); cudaEventCreate(&b);
    k<<<(n + 127) / 128, 128>>>(n, d, doff, dlen, dout, dcoll); CK(cudaDeviceSynchronize());   // warm-up
    cudaEventRecord(a); k<<<(n + 127) / 128, 128>>>(n, d, doff, dlen, dout, dcoll); cudaEventRecord(b); CK(cudaEventSynchronize(b));
    float ms; cudaEventElapsedTime(&ms, a, b);
    uint64_t bytes = 0; for (auto &x : len) bytes += x;
    std::vector<unsigned char> go(n * 20); std::vector<int> gc(n);
    CK(cudaMemcpy(go.data(), dout, n * 20, cudaMemcpyDeviceToHost)); CK(cudaMemcpy(gc.data(), dcoll, n * 4, cudaMemcpyDeviceToHost));
    int bad = 0, colls = 0; double tc = now();
    for (int i = 0; i < n && check; i++) {
        SHA1_CTX c; SHA1DCInit(&c); SHA1DCSetSafeHash(&c, 0); SHA1DCUpdate(&c, (const char *)bufs[i].data(), len[i]);
        unsigned char md[20]; int cc = SHA1DCFinal(md, &c);
        if (memcmp(md, go.data() + 20 * i, 20) || cc != gc[i]) bad++;
        colls += gc[i];
    }
    tc = now() - tc;
    printf("%-28s n=%-8d %8.1f MB  GPU %8.2f ms = %7.1f GB/s | CPU(1 core) %s %.1f MB/s | mismatches %d, GPU collisions %d\n",
           name, n, bytes / 1e6, ms, bytes / ms / 1e6, check ? "checked" : "skipped", check ? bytes / tc / 1e6 : 0, bad, colls);
    cudaFree(d); cudaFree(dout); cudaFree(doff); cudaFree(dlen); cudaFree(dcoll);
}
int main(int argc, char **argv) {
    srand(1);
    { std::vector<std::vector<unsigned char>> v; for (int i = 0; i < 20000; i++) { std::vector<unsigned char> b(rand() % 70000); for (auto &x : b) x = rand(); v.push_back(b); } run(v, 1, "random 0-70KB"); }
    { std::vector<std::vector<unsigned char>> v; for (int L = 0; L < 300; L++) { std::vector<unsigned char> b(L); for (auto &x : b) x = rand(); v.push_back(b); } run(v, 1, "lengths 0..299"); }
    if (argc > 1) {   // collision files (e.g. git's t/t0013/shattered-1.pdf)
        for (int a = 1; a < argc; a++) {
            FILE *f = fopen(argv[a], "rb"); std::vector<unsigned char> b; int c; while ((c = fgetc(f)) != EOF) b.push_back(c); fclose(f);
            std::vector<std::vector<unsigned char>> v{b}; run(v, 1, argv[a]);
        }
    }
    for (int sz : {1 << 10, 1 << 14, 1 << 17, 1 << 20}) {   // throughput
        int n = (int)(4e9 / sz); if (n > 2000000) n = 2000000;
        std::vector<std::vector<unsigned char>> v(n, std::vector<unsigned char>(sz)); for (auto &b : v) b[0] = rand();
        char nm[64]; sprintf(nm, "throughput %d B", sz); run(v, 0, nm);
    }
    return 0;
}
