# Apple M5 CPU benchmark results

This run used Apple M5, 16 GiB RAM, and macOS 26.6. The end-to-end comparison used 8 threads and 3 repetitions. The three repository packs were freshly cloned. [inputs.json](inputs.json) records their byte sizes and SHA-256 fingerprints.

| Pack | Git 2.56.1 | pidx Rust sha1dc | Speedup |
|---|---:|---:|---:|
| git/git | 5.85 s | 1.53 s | 3.82× |
| LLVM | 106.59 s | 31.81 s | 3.35× |
| Linux | 139.32 s | 36.55 s | 3.81× |

The run recorded 72 end-to-end measurements, 26 strong-scaling measurements, and 24 weak-scaling measurements. The supplementary correctness suite passed 57 index comparisons and 32 corrupt-input checks. See [cpu-extra.md](cpu-extra.md) for analysis and the five full-pack level-mode cases skipped for memory constraints.

The archived plotting inputs are the split comparison and strong logs, `cpu-extra.csv`, `weak-workload.json`, and `inputs.json`. The `figures/` directory contains the rendered PNG/PDF plots and their numerical data table. The per-command `raw/` paths in `cpu-extra.csv` refer to the original measurement workspace.
