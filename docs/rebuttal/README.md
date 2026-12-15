# Rebuttal experiments

Raw logs and figures for the rebuttal experiments (NVIDIA RTX A6000 host, T=32 unless noted).
Paths under the scratch directory are shown as `$WORK`; user names are replaced by `user`.

- `logs/` raw output of the `bench/*.sh` rebuttal scripts:
  `e1prof.log`/`e1post.log` (git phase timers), `speculation.log`, `adversarial.log`,
  `correctness2.log` (full correctness sweep incl. `postfail4m`), `datasets*.log`, `network.log`,
  `ablation_reps.log`, `scaling_all.log`,
  `compare.log` (end-to-end rerun for the camera-ready, `bench/compare.sh`), `e1pass1.log` (components of git's pass 1,
  `bench/mkgitprof_pass1.py`), `memory.log` (peak memory, tasks vs level-synchronous).
- `figures/` strong scaling of every configuration on every repository (`fig_scaling_all`, 2x3)
  and its six panels as single-column figures.
  `fig_datasets` (2 panels): the extra datasets from 1.6 MB to a 4.2 GB REF_DELTA pack (time and speedup over git),
  and PIDX-Rust thread scaling vs forced GPU on the smallest packs; numbers in `datasets_data.txt`.
  `fig_datasets_bars`: the same in the style of `fig_speedup`, small packs only (1.6–135 MB): speedup over git as bars.

Regenerate:

    python3 bench/rebuttal_tables.py docs/rebuttal/logs
    python3 docs/figures/make_rebuttal_figures.py docs/rebuttal/logs/scaling_all.log --out docs/rebuttal/figures
    python3 docs/figures/make_datasets_figure.py docs/rebuttal/logs --out docs/rebuttal/figures
