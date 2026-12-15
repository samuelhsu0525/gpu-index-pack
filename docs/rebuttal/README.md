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

Regenerate:

    python3 bench/rebuttal_tables.py docs/rebuttal/logs
    python3 docs/figures/make_rebuttal_figures.py docs/rebuttal/logs/scaling_all.log --out docs/rebuttal/figures
