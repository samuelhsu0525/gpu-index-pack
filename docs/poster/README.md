# Poster data

Every number on the poster, from the newest A6000 logs in `docs/rebuttal/logs/`.

- `poster_data.md`: the numbers for each poster section (header strip, 01–07, takeaways).
- `fig_poster_pass1.{pdf,png}`: section 01, components of git's single-threaded pass 1 on the Linux kernel.
- Sections 05 and 06 use the paper figures `docs/figures/fig_speedup` and `docs/figures/fig_breakdown`, regenerated from the same `compare.log`.

Regenerate:

    python3 docs/poster/make_poster.py docs/rebuttal/logs
