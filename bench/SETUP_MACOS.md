# macOS CPU prerequisites

Run from a terminal with internet access:

```bash
python3 /Users/mimichen/115-1/pp/final/gpu-index-pack/bench/setup_macos.py
```

Requires Apple silicon, Xcode command-line tools, Python 3.9+, Homebrew
`libomp` and `openssl@3`. These dependencies are already present on this laptop.
Allow substantial download and build time, and about 80 GB of available disk
for the full project workflow (114.4 GiB was available during preflight).
The setup builds sequentially, with at most four build jobs by default.

The command prepares only the first three prerequisites:

1. Installs a minimal Rust toolchain under `work/tools`, without changing shell
   profiles or the system Git.
2. Builds Git 2.56.1 (`dc`), Chacon's SIMD SHA-1 collision detection branch
   (`chacon`), Schindelin's Rust SHA-1 collision detection branch (`dscho`),
   and gitoxide with `max-pure`. Commit pins are in `setup_macos.py` and the
   status manifest. Patch branches have their own Git base revisions; they are
   not described as Git 2.56.1 with rebased patches.
3. Builds `build/pidx` and `build/pidx-rs` using the existing Rust lockfile.
4. Downloads full-history bare clones of git/git, Linux, and LLVM and exposes
   complete standalone packfiles as `work/packs/{git,linux,llvm}.pack`.
   A SHA-256 manifest records each pack. These are fresh snapshots, not the
   original paper's exact input bytes. No shallow clone substitutes are used.
5. Checks all three Git builds and both pidx builds on duplicate/stitch cases,
   then compares `.idx`/`.rev` against Git 2.56.1 on all three real datasets.
   Checks gitoxide `.idx` on the real datasets, and checks that both pidx
   builds reject a bad trailer with exit 128 and leave no output files.

No GPU setup, synthetic scaling datasets, or timing experiments are included.
This is not a replacement for the full original `bench/setup.sh` workflow.

## Status and logs

- `work/setup_macos_status.json`: per-stage status, versions and commits.
- `work/logs/setup-macos-*.log`: complete command output and build errors.
- `work/datasets_macos.json`: input paths, sizes, heads and SHA-256 hashes.
- `work/out/macos-verify/`: reference and candidate indexes.
- `work/macos-env.sh`: source this to use the local toolchain and baselines.

Completed checkouts and installations are reused. For example, after a build
failure, rerun `baselines`, then `pidx`, `datasets`, and `verify`, or simply
rerun the full command. A partial failed dataset clone is retained with an
`.incomplete` suffix; inspect and move/remove that directory before retrying.
Existing dataset clones are not automatically updated, keeping a rerun's input
stable. Use a separate `--work` directory for a new snapshot.

```bash
python3 bench/setup_macos.py check
python3 bench/setup_macos.py toolchain
python3 bench/setup_macos.py baselines
python3 bench/setup_macos.py pidx
python3 bench/setup_macos.py datasets
python3 bench/setup_macos.py verify
source work/macos-env.sh
```

The default Rust channel is `stable`; the exact compiler version is recorded.
Pass `--rust-toolchain VERSION` consistently to pin a compiler on reruns.

## OpenSSL baseline for the timing script

`macos.sh` also expects the `OPENSSL_SHA1` variant of Git 2.56.1. After setup,
build it from an archive of the same pinned checkout if `work/inst/ossl/bin/git`
is absent. Run from the project root.

```bash
source work/macos-env.sh
if [ ! -x "$WORK/inst/ossl/bin/git" ]; then
  ossl_src=$(mktemp -d "$WORK/src/ossl.XXXXXX")
  git -C "$WORK/src/dc" archive HEAD | tar -xf - -C "$ossl_src" &&
  make -C "$ossl_src" -j4 CC=clang CFLAGS=-O2 OPENSSL_SHA1=YesPlease \
    OPENSSLDIR=/opt/homebrew/opt/openssl@3 DC_SHA1_SUBMODULE= \
    NO_CURL=1 NO_EXPAT=1 NO_TCLTK=1 NO_GETTEXT=1 NO_PERL=1 NO_PYTHON=1 \
    NO_GITWEB=1 NO_INSTALL_HARDLINKS=1 prefix="$WORK/inst/ossl" all install
fi
```

## Checking the latest run

Use `work/setup_macos_status.json` to see which stages passed and which
repositories and tool versions were used. `work/datasets_macos.json` records
each completed dataset as it becomes available. If preflight fails with
`Could not resolve host`, run the setup from a terminal with network access.
