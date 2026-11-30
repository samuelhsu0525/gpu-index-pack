# pidx: parallel / GPU-accelerated git index-pack
#
#   make                 CPU build          -> build/pidx
#   make gpu             + CUDA/nvCOMP      -> build/pidx-gpu
#   make rs              + Rust sha1dc      -> build/pidx-rs
#   make all-variants    all four binaries  (pidx, pidx-rs, pidx-gpu, pidx-gpu-rs)
#   make test-sha1dc     GPU sha1dc unit test / benchmark
#   make prototypes      feasibility tools (packscan, bfind, gpuinflate)
#
# Requirements: gcc with OpenMP, zlib, OpenSSL (libcrypto); for GPU builds CUDA (nvcc) and nvCOMP;
# for -rs builds a Rust toolchain (cargo).

CC        ?= gcc
NVCC      ?= nvcc
CUDA_ARCH ?= sm_86
# nvCOMP install: must contain include/nvcomp/ and lib64/ (or lib/)
NVCOMP    ?= /usr/local/nvcomp
CFLAGS    ?= -O3 -march=native
CPPFLAGS  ?=
LDFLAGS   ?=
PY        ?= python3
OMPFLAGS  ?= -fopenmp
OMPLIBS   ?=
# macOS (Apple silicon, Homebrew libomp + openssl@3, Apple clang), CPU variants only:
#   make CC=clang CFLAGS="-O3 -mcpu=apple-m1" OMPFLAGS="-Xpreprocessor -fopenmp -I/opt/homebrew/opt/libomp/include" \
#        OMPLIBS="-L/opt/homebrew/opt/libomp/lib -lomp" CPPFLAGS=-I/opt/homebrew/opt/openssl@3/include \
#        LDFLAGS=-L/opt/homebrew/opt/openssl@3/lib

B        := build
SHA1DC   := third_party/sha1dc
NVLIBDIR := $(firstword $(wildcard $(NVCOMP)/lib64) $(NVCOMP)/lib)
RSLIB    := rsdc/target/release/libpidx_sha1dc.a
# The sha1dc crate's SHA-NI path is about 100x slower than its portable code (measured on a Xeon 8480+),
# so on x86-64 keep target-cpu=native for AVX-512/AVX2 but turn the SHA extension off.
RSFLAGS  ?= -C target-cpu=native $(if $(filter x86_64,$(shell uname -m)),-C target-feature=-sha)

COMMON   := $(CFLAGS) $(CPPFLAGS) $(OMPFLAGS) -Wall -Wno-deprecated-declarations -I$(SHA1DC)
LIBS     := $(LDFLAGS) $(OMPLIBS) -lz -lcrypto -lpthread
NVFLAGS  := -O3 -arch=$(CUDA_ARCH) -Xcompiler -fopenmp -I$(SHA1DC) -I$(B) -I$(NVCOMP)/include
NVLINK   := -L$(NVLIBDIR) -Xlinker -rpath=$(NVLIBDIR) -lnvcomp
RSLIBS   := -ldl -lm

.PHONY: default gpu rs all-variants test-sha1dc prototypes clean
default: $(B)/pidx
gpu: $(B)/pidx-gpu
rs: $(B)/pidx-rs
all-variants: $(B)/pidx $(B)/pidx-rs $(B)/pidx-gpu $(B)/pidx-gpu-rs
test-sha1dc: $(B)/sha1dc_test
prototypes: $(B)/packscan $(B)/bfind $(B)/gpuinflate

$(B):
	mkdir -p $(B)

# git's sha1dc (C), shared by all variants
$(B)/sha1.o: $(SHA1DC)/sha1.c | $(B)
	$(CC) $(CFLAGS) -c -o $@ $<
$(B)/ubc_check.o: $(SHA1DC)/ubc_check.c | $(B)
	$(CC) $(CFLAGS) -c -o $@ $<
SHA1DC_O := $(B)/sha1.o $(B)/ubc_check.o

# GPU port of sha1dc, generated mechanically from the C sources
$(B)/sha1dc_dev.cuh: tools/gen_sha1dc_dev.py $(SHA1DC)/sha1.c $(SHA1DC)/ubc_check.c $(SHA1DC)/sha1.h $(SHA1DC)/ubc_check.h | $(B)
	$(PY) tools/gen_sha1dc_dev.py $(SHA1DC) > $@

# Rust sha1dc crate (static library with a C ABI)
$(RSLIB): rsdc/Cargo.toml rsdc/src/lib.rs
	cd rsdc && RUSTFLAGS="$(RSFLAGS)" cargo build --release

# CPU-only
$(B)/pidx: src/pidx.c src/pidx.h $(SHA1DC_O)
	$(CC) $(COMMON) -o $@ src/pidx.c $(SHA1DC_O) $(LIBS)
$(B)/pidx-rs: src/pidx.c src/pidx.h $(SHA1DC_O) $(RSLIB)
	$(CC) $(COMMON) -DPIDX_RSDC -o $@ src/pidx.c $(SHA1DC_O) $(RSLIB) $(LIBS) $(RSLIBS)

# GPU
$(B)/pidx_gpu.o: src/pidx_gpu.cu src/pidx.h $(B)/sha1dc_dev.cuh
	$(NVCC) $(NVFLAGS) -c -o $@ src/pidx_gpu.cu
$(B)/pidx_g.o: src/pidx.c src/pidx.h | $(B)
	$(CC) $(COMMON) -DPIDX_GPU -c -o $@ src/pidx.c
$(B)/pidx_gr.o: src/pidx.c src/pidx.h | $(B)
	$(CC) $(COMMON) -DPIDX_GPU -DPIDX_RSDC -c -o $@ src/pidx.c
$(B)/pidx-gpu: $(B)/pidx_g.o $(B)/pidx_gpu.o $(SHA1DC_O)
	$(NVCC) -O3 -arch=$(CUDA_ARCH) -Xcompiler -fopenmp -o $@ $^ $(NVLINK) $(LIBS) -lgomp
$(B)/pidx-gpu-rs: $(B)/pidx_gr.o $(B)/pidx_gpu.o $(SHA1DC_O) $(RSLIB)
	$(NVCC) -O3 -arch=$(CUDA_ARCH) -Xcompiler -fopenmp -o $@ $^ $(NVLINK) $(LIBS) -lgomp $(RSLIBS)

# tests and prototypes
$(B)/sha1dc_test: tests/sha1dc_test.cu $(B)/sha1dc_dev.cuh $(SHA1DC_O)
	$(NVCC) -O3 -arch=$(CUDA_ARCH) -I$(SHA1DC) -I$(B) -o $@ tests/sha1dc_test.cu $(SHA1DC_O)
$(B)/packscan: prototypes/packscan.c | $(B)
	$(CC) -O2 $(CPPFLAGS) -o $@ $< $(LDFLAGS) -lz -lcrypto -Wno-deprecated-declarations
$(B)/bfind: prototypes/bfind.c | $(B)
	$(CC) -O2 $(OMPFLAGS) $(CPPFLAGS) -o $@ $< $(LDFLAGS) $(OMPLIBS) -lz -lcrypto -Wno-deprecated-declarations -Wno-unused-result
$(B)/gpuinflate: prototypes/gpuinflate.cu | $(B)
	$(NVCC) -O2 -arch=$(CUDA_ARCH) -Xcompiler -fopenmp -I$(NVCOMP)/include -o $@ $< $(NVLINK) -lz

clean:
	rm -rf $(B)
