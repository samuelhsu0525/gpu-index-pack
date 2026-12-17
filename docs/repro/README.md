# Inputs and baselines of the A6000 server results

Everything the paper's main evaluation (2× Xeon Gold 6226R + RTX A6000, 32 threads) ran on.

## Packs

Each pack is the one GitHub sent to `git clone --bare <url>` (no repack), cloned 2026-11-23 (git/git, Linux)
and 2026-11-25 (llvm-project). GitHub builds the pack on the server, so a new clone of the same refs can give
a different pack; compare against `packs.sha256`. `refs-<repo>.txt` lists every ref in the clone.

| Repository | URL | HEAD | Refs | Pack bytes |
|---|---|---|---|---:|
| git/git | https://github.com/git/git.git | `f7de81456940dd6f3274e461149bba12965de609` (2026-11-19) | 8 heads, 1,019 tags | 326,944,658 |
| Linux kernel | https://github.com/torvalds/linux.git | `b6a9fa34ce4187cb69d3c588a4bbffc31ce5db8f` (v7.4-rc4, 2026-11-22) | 1 head, 955 tags | 6,592,093,337 |
| llvm-project | https://github.com/llvm/llvm-project.git | `ef65d53042eda9630e1fb4390637040d44c82401` (2026-11-24) | 1,483 heads, 331 tags | 4,052,853,145 |

## Baselines (built by `bench/setup.sh`)

| Tool | Source commit | Build |
|---|---|---|
| git 2.56.1 | tag `v2.56.1` (`03b41523c576f26ad34085378717a0c1b287470f`) | default sha1dc, git's default compiler flags |
| git, no collision detection (analysis only) | same | `OPENSSL_SHA1=YesPlease` |
| git + Rust sha1dc patch (Schindelin) | gitgitgadget/git PR 2240, `aac6a83a8ebd91f33cbe2074245b6d45cb264105` (2026-09-28) | `DC_SHA1_RS=YesPlease` |
| git + SIMD/ARMv8 sha1dc patch (Chacon) | maschwenk/git PR 1, `5cd339ea00273845babdb5253920f8fa49245a1e` (2026-11-06) | default |
| gitoxide (gix 0.62.0) | `27ed3a4624a90a98842eec9417c5f6c7383c4baf` (2026-11-24) | `cargo build --release --no-default-features --features max-pure` |
| PIDX | `fee37bb998d58f7f4147f55b1c45ad3018871a9d` (end-to-end, strong scaling, ablations); `c063f1a15b67b92fb546f28610e700665ebb9460` (weak scaling, sha1dc cost) | `make all-variants`: gcc 11.4 `-O3 -march=native`, nvcc 12.2 `-arch=sm_86`, nvCOMP 6.0.0.12, Rust 1.100.0 (`-C target-cpu=native`), zlib 1.2.11, OpenSSL 3.0.2 |

All git builds also use `NO_CURL NO_EXPAT NO_TCLTK NO_GETTEXT NO_PERL NO_PYTHON NO_GITWEB`.

## Timing (`bench/env.sh`, `bench/compare.sh`)

- 32 threads; three repetitions with the tools interleaved in each repetition; the median is reported.
- Before each repository the pack is read once (`cat pack > /dev/null`), so every run reads it from the page
  cache. The pack is used in place, not copied.
- git: `git index-pack --threads=32 -v --rev-index -o <out>.idx <pack>`, wall time of the process
  (`/usr/bin/time`), including start-up and writing `.idx` and `.rev`.
- gitoxide: `gix --threads 32 free pack index create -p <pack> <dir>`, wall time of the process. This command
  also writes a copy of the pack (and a `.keep` file) into `<dir>` and writes no `.rev`.
- PIDX: `pidx -t 32 [--gpu] --sha1=<dc|dc-rs> -o <out>.idx --rev <out>.rev <pack>`, PIDX's own timer from
  opening the pack to writing `.idx` and `.rev`, including CUDA initialization (overlapped with pass 1). It
  excludes process start-up and exit, which `/usr/bin/time` measured at 0.02–0.5 s
  (git/git: 1.16 s vs 1.22 s; Linux kernel, PIDX-GPU: 22.4 s vs 22.9 s).
- Every timed configuration keeps collision detection (sha1dc) on, except the runs labelled plain SHA-1 or
  `OPENSSL_SHA1`, which only measure its cost.
