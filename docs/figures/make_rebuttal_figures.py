#!/usr/bin/env python3
"""Rebuttal figure: strong scaling of every configuration on every repository (bench/scaling_all.sh).

usage: make_rebuttal_figures.py LOG [--out DIR]
  LOG: scaling_all.log (REPS repetitions of git, PIDX-C, PIDX-Rust, PIDX-GPU at T = 1..64 on git/git, llvm-project, Linux)
Writes fig_scaling_all.pdf/.png (rebuttal), fig_strong_scaling_all.pdf/.png (camera-ready Fig. 4: the speedup row only)
and the six single panels, and writes the plotted numbers to scaling_all_data.txt.
Same style and entity colours as make_figures.py. Points are medians; whiskers span min..max of the repetitions.
"""
import argparse, os, statistics as st, sys
from collections import defaultdict
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, '..', '..', 'bench'))
import make_figures as mf          # noqa: E402  (style, colours, save())
from parse_bench import parse      # noqa: E402

TS = [1, 2, 4, 8, 16, 32, 64]
# (tool, extra on git/git, extra elsewhere) -> entity. git/git (0.33 GB) is below the 1 GB GPU threshold, so the
# GPU series there is the forced-GPU run (--gpu-min 0); the default run is the CPU resolver, i.e. PIDX-Rust.
SERIES = [('git-dc', '', '', 'git', 's', '--'),
          ('pidx', '--sha1=dc', '--sha1=dc', 'pidx-c', 'o', '-'),
          ('pidx-rs', '--sha1=dc-rs', '--sha1=dc-rs', 'pidx-rs', 'o', '-'),
          ('pidx-gpu-rs', '--gpu --gpu-min 0 --sha1=dc-rs', '--gpu --sha1=dc-rs', 'pidx-gpu', 'D', '-')]
REPOS = ['git', 'llvm', 'linux']


def series(G, repo):
    """Yield (entity, label, style kwargs, xs, medians, lo, hi, raw) for every configuration measured on repo."""
    for tool, ex_git, ex, ent, mk, ls in SERIES:
        extra = ex_git if repo == 'git' else ex
        pts = [(t, G[(repo, tool, extra, t)]) for t in TS if G.get((repo, tool, extra, t))]
        if not pts or pts[0][0] != 1: continue
        xs = [t for t, _ in pts]; md = [st.median(v) for _, v in pts]
        lo = [m - min(v) for m, (_, v) in zip(md, pts)]; hi = [max(v) - m for m, (_, v) in zip(md, pts)]
        lab, col = mf.TOOL[ent]
        if ent == 'pidx-gpu' and repo == 'git': lab += ' (forced)'
        kw = dict(color=col, marker=mk, linestyle=ls, markeredgecolor='white', markeredgewidth=0.6, capsize=1.5, elinewidth=0.7)
        yield ent, extra, lab, kw, xs, md, lo, hi, pts


def xaxis(ax):
    ax.set_xscale('log', base=2); ax.set_xlim(0.8, 90)
    ax.xaxis.set_major_locator(FixedLocator(TS)); ax.xaxis.set_minor_locator(NullLocator())
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d' % v))


def draw_time(ax, G, repo, data=None):
    for ent, extra, lab, kw, xs, md, lo, hi, pts in series(G, repo):
        ax.errorbar(xs, md, yerr=[lo, hi], label=lab, **kw)
        if data is not None:
            data.append('%s %s %s: %s' % (repo, ent, extra or '-', ' '.join('T%d %.2f [%.2f..%.2f] %.2fx' % (t, m, min(v), max(v), md[0] / m)
                                                                               for (t, v), m in zip(pts, md))))
    ax.set_yscale('log')
    ax.yaxis.set_major_locator(FixedLocator([1, 2, 5, 10, 20, 50, 100, 200, 500])); ax.yaxis.set_minor_locator(NullLocator())
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: ('%g' % v)))
    xaxis(ax)


def draw_speedup(ax, G, repo):
    for ent, extra, lab, kw, xs, md, lo, hi, pts in series(G, repo):
        t1 = md[0]; sp = [t1 / m for m in md]
        sp_lo = [s - t1 / (m + h) for s, m, h in zip(sp, md, hi)]; sp_hi = [t1 / (m - l) - s for s, m, l in zip(sp, md, lo)]
        ax.errorbar(xs, sp, yerr=[sp_lo, sp_hi], label=lab, **kw)
        if ent in ('pidx-c', 'git'):   # selective labels: the two ends of the range; every value is in the data file
            i32 = xs.index(32)
            ax.annotate('%.1f×' % sp[i32], (32, sp[i32]), xytext=(0, 6), textcoords='offset points', ha='center', fontsize=7, color=mf.INK)
    ax.plot([1, 32], [1, 32], color=mf.AXIS, linewidth=0.9, zorder=0)
    ax.set_yscale('log', base=2); ax.set_ylim(0.85, 40)
    ax.yaxis.set_major_locator(FixedLocator([1, 2, 4, 8, 16, 32])); ax.yaxis.set_minor_locator(NullLocator())
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d×' % v))
    xaxis(ax)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('log'); ap.add_argument('--out', default=HERE); a = ap.parse_args()
    G = defaultdict(list)
    for r in parse(a.log):
        if 'total' in r: G[(r['repo'], r['tool'], r['extra'], r['T'])].append(r['total'])
    # the 2 x 3 grid (time on top, speedup below)
    fig, axs = plt.subplots(2, 3, figsize=(mf.COL2, 3.6), sharex=True)
    data = []
    for c, repo in enumerate(REPOS):
        draw_time(axs[0][c], G, repo, data); axs[0][c].set_title(mf.REPO[repo])
        draw_speedup(axs[1][c], G, repo); axs[1][c].set_xlabel('Threads')
    axs[0][0].set_ylabel('Time (s, log)'); axs[1][0].set_ylabel('Speedup over 1 thread')
    h, l = axs[0][1].get_legend_handles_labels()
    fig.legend(h, l, loc='lower center', ncol=4, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(h_pad=0.6, w_pad=0.8)
    mf.WIDE.add('fig_scaling_all')
    mf.save(fig, 'fig_scaling_all', a.out)
    with open(os.path.join(a.out, 'scaling_all_data.txt'), 'w') as f: f.write('\n'.join(data) + '\n')
    # camera-ready Fig. 4: the speedup row only, full width (fig_strong_scaling_all)
    fig, axs = plt.subplots(1, 3, figsize=(mf.COL2, 2.15), sharey=True)
    for c, repo in enumerate(REPOS):
        draw_speedup(axs[c], G, repo); axs[c].set_title(mf.REPO[repo]); axs[c].set_xlabel('Threads')
    axs[0].set_ylabel('Speedup over 1 thread')
    h, l = axs[1].get_legend_handles_labels()
    fig.legend(h, l, loc='lower center', ncol=4, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(w_pad=0.8)
    mf.WIDE.add('fig_strong_scaling_all')
    mf.save(fig, 'fig_strong_scaling_all', a.out)
    # the same six panels as single-column figures: fig_scaling_<repo>_{time,speedup}
    for repo in REPOS:
        for kind, draw, ylab in (('time', draw_time, 'Time (s, log)'), ('speedup', draw_speedup, 'Speedup over 1 thread')):
            fig, ax = plt.subplots(figsize=(mf.COL1, 2.4))
            draw(ax, G, repo)
            ax.set_title(mf.REPO[repo], pad=30); ax.set_xlabel('Threads'); ax.set_ylabel(ylab)
            h, l = ax.get_legend_handles_labels()
            ax.legend(h, l, loc='lower center', ncol=2, bbox_to_anchor=(0.5, 1.0), columnspacing=1.2, handlelength=2.2)
            mf.save(fig, 'fig_scaling_%s_%s' % (repo, kind), a.out)


if __name__ == '__main__':
    main()
