# pidx: parallel and GPU-accelerated `git index-pack`

`pidx` builds the index of a git packfile (`.idx` v2 and `.rev`) **byte-for-byte identical to
`git index-pack`**, with all of git's checks kept: collision-detecting SHA-1 (sha1dc), per-object
CRC32, the whole-pack checksum, and zlib's Adler-32. It is 6.9–11.3× faster than git 2.56.1 on large
repositories.

Paper: *PIDX: Accelerating Git Packfile Indexing through Speculative Parallelism*, NTU-PP-MiniConf 2026
(camera-ready). The numbers below are the camera-ready results.

| 32 threads, median of 3 | Linux kernel (6.6 GB pack) | llvm-project (4.1 GB) | git/git (0.33 GB) |
|---|---:|---:|---:|
| git 2.56.1 | 188.9 s | 123.7 s | 7.35 s |
| git + Rust sha1dc patch | 161.9 s (1.2×) | 106.3 s (1.2×) | 6.45 s (1.1×) |
| gitoxide 0.62.0 | 73.2 s (2.6×) | 51.0 s (2.4×) | 3.67 s (2.0×) |
| pidx, CPU only (git's C sha1dc) | 29.3 s (6.5×) | 26.8 s (4.6×) | 1.30 s (5.6×) |
| pidx, CPU only (Rust sha1dc) | 24.9 s (7.6×) | 20.8 s (5.9×) | 1.04 s (7.1×) |
| **pidx, GPU** (sha1dc on the GPU) | **16.7 s (11.3×)** | **18.0 s (6.9×)** | 1.02 s (7.2×, falls back to the CPU) |

On the Linux kernel, pidx cuts git's sequential pass 1 from 130.5 s to about 4 s. At 32 threads the CPU
versions scale to 17.0–22.6× over their own single-thread time (git: 3.5–5.1×).

On six more machines (an H100 node, two desktops with 6 GB GPUs, and three Apple laptops), pidx with the
Rust sha1dc is 3.1–12.5× faster than git on the Linux kernel, and the GPU version reaches 17.9× on the
H100 node. On Apple silicon (CPU only), pidx with git's C sha1dc gains only 1.2–2.0× because software
sha1dc dominates; the Rust sha1dc raises this to 3.4–5.5×. See the paper's appendix and
`docs/figures/make_appendix_figures.py`.

## How it works

`git index-pack` spends most of its time in a pass that can only run on one core. Pack entries store
no compressed length, so the next object's offset is only known after inflating the current one.
pidx keeps the result exact and removes that bottleneck:

1. **Speculative boundary discovery (pass 1).**
   - The pack is cut into 16×T chunks.
   - Each thread starts at the first offset in its chunk where the next 3 objects decode (or one large object inflates 4 MiB cleanly), then walks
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

The paper has the full method and evaluation. [`docs/report.md`](docs/report.md) is our earlier internal
write-up in Chinese, with review-version numbers.

## Environment

The main results come from one server:

| | |
|---|---|
| CPU | 2× Intel Xeon Gold 6226R (2×16 cores, 2.9 GHz); 32 worker threads unless noted |
| Memory | 503 GB |
| GPU | NVIDIA RTX A6000, 48 GB, PCIe 3.0 x16 |
| OS | Ubuntu 22.04 |
| Compilers | gcc 11.4 (`-O3 -march=native`), nvcc 12.2 (`-arch=sm_86`), Rust 1.100.0 (`-C target-cpu=native`) |
| Libraries | zlib 1.2.11, OpenSSL 3.0.2, nvCOMP 6.0.0.12 |

Inputs, baseline commits, and the timing method are in [`docs/repro/README.md`](docs/repro/README.md);
the other platforms are listed in the paper's appendix.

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

## Reproducing the experiments

```bash
export WORK=/scratch/pidx-work        # ~80 GB: git builds, three repositories, generated packs
bench/setup.sh                        # git 2.56.1 (+ SIMD sha1dc series, + no-collision-detection build),
                                      # gitoxide, git/git + linux + llvm-project clones, synthetic packs
bench/correctness.sh                  # .idx/.rev byte comparison against git, corrupted packs
bench/compare.sh    > compare.log     # end-to-end comparison (3 repetitions)
bench/scaling.sh    > scaling.log     # strong and weak scaling
bench/ablation.sh   > ablation.log    # ablations and sensitivity
bench/ablation_reps.sh > ablation_reps.log   # three repetitions of each ablation (camera-ready)
bench/scaling_all.sh   > scaling_all.log     # strong scaling of every configuration (camera-ready)
bench/parse_bench.py compare.log --median
bench/macos.sh      > macos.log       # Apple silicon: correctness, comparison, strong scaling (CPU only)
python3 docs/figures/make_figures.py --a6000 DIR_WITH_THE_THREE_LOGS --m1 macos.log --out docs/figures
```

The rebuttal and camera-ready experiments (speculation statistics, adversarial packs, extra packs, network
replay) have their own scripts in `bench/` and are listed with their logs in
[`docs/rebuttal/README.md`](docs/rebuttal/README.md).

`make_figures.py` redraws every figure in `docs/figures/` (PDF and PNG) from the raw logs and writes each
plotted number to `figures_data.txt`. It also reads `sha1dc_test.log` (output of `build/sha1dc_test`).

## Versions

| Tag / commit | Contents |
|---|---|
| `paper-v1` | code, figures, and logs of the review version (submitted 2026-12-01) |
| `rebuttal` | rebuttal experiments and poster data |
| `fee37bb` | build used for the camera-ready main results (end-to-end, strong scaling, ablations) |
| `main` | camera-ready figures and logs |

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
| `docs/rebuttal/` | rebuttal and camera-ready raw logs (end-to-end rerun, speculation, adversarial packs, extra packs, network, ablation repeats, strong scaling of every configuration) and their figures |
| `docs/repro/` | exact inputs (pack SHA-256, refs) and baseline commits of the server results |
| `docs/poster/` | poster numbers and figure |
| `docs/report.md` | full report |

`fig_strong_scaling` and `fig_platforms` in `docs/figures/` are from the review version; the camera-ready uses
`fig_strong_scaling_all` and the appendix tables instead.

## License

pidx is released under the MIT License (see [`LICENSE`](LICENSE)). `third_party/sha1dc/` keeps its own MIT
license.
