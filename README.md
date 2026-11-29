# pidx: parallel and GPU-accelerated `git index-pack`

`pidx` builds the index of a git packfile (`.idx` v2 and `.rev`) **byte-for-byte identical to
`git index-pack`**, with all of git's checks kept: collision-detecting SHA-1 (sha1dc), per-object
CRC32, the whole-pack checksum, and zlib's Adler-32. It is 7–11.6× faster than git 2.56.1 on large
repositories.

| 32 threads, median of 3 | Linux kernel (6.6 GB pack) | llvm-project (4.1 GB) | git/git (0.33 GB) |
|---|---:|---:|---:|
| git 2.56.1 | 191.1 s | 128.2 s | 7.49 s |
| gitoxide | 74.2 s | 52.6 s | 3.70 s |
| pidx, CPU only (Rust sha1dc) | 24.9 s (7.7×) | 21.7 s (5.9×) | 1.07 s (7.0×) |
| **pidx, GPU** (sha1dc on the GPU) | **16.4 s (11.6×)** | **18.1 s (7.1×)** | 1.06 s (falls back to the CPU) |

Measured on 2× Xeon Gold 6226R (32 cores) and an RTX A6000. pidx scales to 18.4–19.2× over its own
single-thread time at 32 threads (git: 5.1×).

On an Apple M1 (8 threads, CPU only, C sha1dc) pidx is 1.6–1.7× faster than git 2.56.1. There, software
sha1dc dominates: pidx without collision detection is 3–4× faster again, and git with the SIMD/ARMv8 sha1dc
patch matches pidx on the Linux kernel (102 s vs 99 s) and beats it on llvm-project (75.5 s vs 93.1 s).

## How it works

`git index-pack` spends most of its time in a pass that can only run on one core. Pack entries store
no compressed length, so the next object's offset is only known after inflating the current one.
pidx keeps the result exact and removes that bottleneck:

1. **Speculative boundary discovery (pass 1).**
   - The pack is cut into 16×T chunks.
   - Each thread starts at the first offset in its chunk where the next 3 objects decode, then walks
     its chunk doing all of git's pass-1 work: inflate, CRC32, and sha1dc of base objects.
   - Chunks are stitched together. A wrong guess is repaired by re-walking sequentially, so the
     output is always exact.
   - The whole-pack checksum runs on its own thread, overlapped with everything else.
2. **Delta resolution (pass 2).**
   - On the CPU: OpenMP tasks over the delta trees.
   - On the GPU:
     - Whole delta trees are batched to fit device memory.
     - Only compressed bytes go to the GPU; nvCOMP inflates them.
     - Deltas are applied level by level, one warp per small delta and one block per large one.
     - Only the 20-byte object names come back.
3. **sha1dc on the GPU.**
   - `tools/gen_sha1dc_dev.py` mechanically turns git's own `sha1dc/` sources into CUDA device code.
     The algorithm is unchanged.
   - It matches the C version and detects the SHAttered collision.
   - It reaches about 65 GB/s on an A6000, so collision detection costs about the same as plain
     SHA-1 on the GPU.
   - Objects over 2 MB are hashed on the CPU.

See [`docs/report.md`](docs/report.md) for the full write-up: method, experiments, scaling, ablations, and
limitations.

## Build

Requirements:
- gcc with OpenMP, zlib, and OpenSSL (`libcrypto`);
- for the GPU variants: CUDA (tested with 12.2) and [nvCOMP](https://developer.nvidia.com/nvcomp)
  (tested with 6.0);
- for the `-rs` variants (sha1dc from the Rust `sha1dc` crate): a Rust toolchain.

```bash
make                                   # build/pidx           CPU, git's C sha1dc
make rs                                # build/pidx-rs        CPU, Rust sha1dc (faster single-stream hashing)
make gpu NVCOMP=/path/to/nvcomp        # build/pidx-gpu       GPU pass 2 and GPU sha1dc
make all-variants NVCOMP=/path/to/nvcomp CUDA_ARCH=sm_86
make test-sha1dc NVCOMP=...            # GPU sha1dc unit test and throughput
```

nvCOMP can also come from pip: `pip install --target DIR nvidia-nvcomp-cu12`, then
`NVCOMP=DIR/nvidia/libnvcomp`. If only `libnvcomp.so.N` exists there, create a `libnvcomp.so` symlink.

### macOS (Apple silicon, CPU only)

Use Apple clang with Homebrew `libomp` and `openssl@3` (Homebrew gcc does not work with recent macOS SDKs):

```bash
make CC=clang CFLAGS="-O3 -mcpu=apple-m1" \
     OMPFLAGS="-Xpreprocessor -fopenmp -I/opt/homebrew/opt/libomp/include" \
     OMPLIBS="-L/opt/homebrew/opt/libomp/lib -lomp" \
     CPPFLAGS=-I/opt/homebrew/opt/openssl@3/include LDFLAGS=-L/opt/homebrew/opt/openssl@3/lib
```

## Usage

```bash
build/pidx -t 32 -o pack-X.idx --rev pack-X.rev pack-X.pack                         # CPU
build/pidx-gpu-rs --gpu -t 32 --sha1=dc-rs -o pack-X.idx --rev pack-X.rev pack-X.pack   # fastest
build/pidx --help
```

Packs smaller than 1 GB use the CPU path even with `--gpu` (`--gpu-min 0` forces the GPU).
Delta trees too large for the GPU memory budget are resolved on the CPU after the GPU batches.
`--sha1=plain` disables collision detection and exists only for comparison.

Supported:
- OFS_DELTA and REF_DELTA packs;
- packs over 2 GB (64-bit offset table);
- blobs of any size, streamed in pass 1;
- duplicate objects (the same object stored twice), accepted as `git index-pack` does without `--strict`
  since git 2.50: the first occurrence of a name expands its REF_DELTA children.

Not supported:
- thin packs (`--fix-thin`);
- reading from `--stdin`;
- collision checks against objects that already exist in a repository.

Corrupt packs are rejected with exit code 128, and no `.idx` / `.rev` is left behind (outputs are written to a
temporary file and renamed). Usage errors exit with 1, as do CUDA or nvCOMP failures in the GPU builds.

## Capture one Linux result directory (Intel CPU or NVIDIA CPU+GPU)

Run from the repo root. Use a fresh absolute `WORK` outside the project Git
checkout for the original setup script. If comparing hosts, place copies of
the same bare repositories in each `WORK` before setup and retain the pack hashes.

```bash
export WORK=/scratch/pidx-work
export RUN_DIR="$PWD/results/intel-cpu"    # Use a new directory per run
export THREADS=8 REPS=3                   # Set to the intended test matrix
export SCALING_THREADS='1 2 4 8' WEAK_THREADS='1 2 4 8'
mkdir -p "$RUN_DIR"

# Choose one profile before continuing.
export CPU_ONLY=1
make -j"$(nproc)" default rs

# NVIDIA profile instead: set RUN_DIR, NVCOMP and CUDA_ARCH for this machine.
# export CPU_ONLY=0 NVCOMP=/path/to/nvcomp CUDA_ARCH=sm_86  # sm_86 is the original A6000 setting
# make -j"$(nproc)" all-variants test-sha1dc

bench/setup.sh       > "$RUN_DIR/setup.log" 2>&1
bench/correctness.sh > "$RUN_DIR/correctness.log" 2>&1
bench/compare.sh     > "$RUN_DIR/compare.log" 2>&1
bench/scaling.sh     > "$RUN_DIR/scaling.log" 2>&1
bench/ablation.sh    > "$RUN_DIR/ablation.log" 2>&1

bash -c 'source bench/env.sh; cd "$WORK" || exit; for repo in git linux llvm; do
  hash=$(sha256sum "$(pack_of "$repo")") || exit
  printf '%s  %s.pack\n' "${hash%% *}" "$repo"
done' > "$RUN_DIR/packs.sha256"

# NVIDIA profile only.
# build/sha1dc_test "$WORK/src/dc/t/t0013/shattered-1.pdf" > "$RUN_DIR/sha1dc_test.log" 2>&1
```

`setup.sh` prepares the baselines, the three source packs, and the derived
packs. `correctness.sh` compares indexes and checks rejection of damaged packs.
`compare.sh` records end-to-end timings and the Git OpenSSL controls.
`scaling.sh` records strong and weak scaling. `ablation.sh` records changes in
chunk count, CPU scheduling, input structure and, with CUDA enabled, GPU
settings. The CUDA test logs GPU/CPU hash agreement and throughput. The three
benchmark scripts share scratch output under `WORK/out`; run them sequentially.
Check that correctness ends with `ALL CORRECT` and that all intended variants
were present. If RAM is limited, set `SKIP_LEVEL=1` and record the omitted cases.
Scaling currently measures CPU paths even in the NVIDIA profile. GPU correctness
forces GPU use for small packs; end-to-end comparison retains the default CPU
fallback threshold. For a smaller GPU such as a GTX 1060, verify the local CUDA
toolchain, target architecture, nvCOMP support and available VRAM. Set
`GPU_BUDGET` and the space-separated `GPU_BUDGETS` ablation sweep to sizes the
device can support; `GPU_BUDGETS=''` omits the fixed-size sweep.

## Reproducing the experiments

```bash
export WORK=/scratch/pidx-work        # ~80 GB: git builds, three repositories, generated packs
bench/setup.sh                        # git 2.56.1 (+ SIMD sha1dc series, + no-collision-detection build),
                                      # gitoxide, git/git + linux + llvm-project clones, synthetic packs
bench/correctness.sh                  # .idx/.rev byte comparison against git, corrupted packs
bench/compare.sh    > compare.log     # end-to-end comparison (3 repetitions)
bench/scaling.sh    > scaling.log     # strong and weak scaling
bench/ablation.sh   > ablation.log    # ablations and sensitivity
bench/parse_bench.py compare.log --median
bench/macos.sh      > macos.log       # Apple silicon: correctness, comparison, strong scaling (CPU only)
python3 docs/figures/make_figures.py --a6000 DIR_WITH_THE_THREE_LOGS --m1 macos.log --out docs/figures
```

`make_figures.py` redraws every figure in `docs/figures/` (PDF and PNG) from the raw logs and writes each
plotted number to `figures_data.txt`. It also reads `sha1dc_test.log` (output of `build/sha1dc_test`).

## Repository layout

| Path | Contents |
|---|---|
| `src/pidx.c`, `src/pidx.h` | pass 1, whole-pack checksum, delta trees, CPU pass 2, sort and `.idx` / `.rev` output |
| `src/pidx_gpu.cu` | GPU pass 2: batching, transfers, delta kernels, GPU sha1dc hybrid |
| `tools/gen_sha1dc_dev.py` | generates `build/sha1dc_dev.cuh` (GPU sha1dc) from `third_party/sha1dc` |
| `third_party/sha1dc/` | git's sha1dc (Marc Stevens, Dan Shumow; MIT, see its `LICENSE.txt`) |
| `rsdc/` | C-ABI wrapper around the Rust `sha1dc` crate |
| `tests/sha1dc_test.cu` | GPU sha1dc vs. C sha1dc: random buffers, all short lengths, collision files, throughput |
| `prototypes/` | feasibility tools: sequential pack scanner, first boundary-search prototype, nvCOMP inflate test |
| `bench/` | experiment scripts (`macos.sh` for Apple silicon) and log parser |
| `docs/figures/` | paper figures and `make_figures.py`, which regenerates them from the logs |
| `docs/report.md` | full report |
