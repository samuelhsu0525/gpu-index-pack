#!/usr/bin/env python3
"""Rebuttal figure: extra datasets (bench/datasets.sh), from 1.6 MB packs to a 4.2 GB REF_DELTA-only pack.

usage: make_datasets_figure.py LOGDIR [--out DIR]
  LOGDIR: datasets.log (Linux incremental fetches, llvm REF_DELTA), datasets2.log (small and binary-heavy
  repositories) and mkdata_extra2.log (pack sizes, `ls -l`).
Writes fig_datasets.pdf/.png and datasets_data.txt (every plotted number).
(a) end-to-end time of git, gitoxide and PIDX (default: --gpu with the 1 GB threshold), T=32, mean of 3,
    log scale, speedup over git on the right;
(b) PIDX-Rust strong scaling on the smallest packs, and the same packs with the GPU forced (--gpu-min 0).
Same style and entity colours as make_figures.py.
"""
import argparse, os, re, statistics as st, sys
from collections import defaultdict
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, '..', '..', 'bench'))
import make_figures as mf          # noqa: E402  (style, colours, save())
from parse_bench import parse      # noqa: E402

NAMES = {'awesome': 'awesome', 'zlib': 'zlib', 'jq': 'jq', 'inc_v7.4-rc3_v7.4-rc4': 'Linux fetch rc3..rc4',
         'libgit2': 'libgit2', 'curl': 'curl', 'inc_v7.3_v7.4-rc4': 'Linux fetch v7.3..rc4', 'redis': 'redis',
         'inc_v7.0_v7.4-rc4': 'Linux fetch v7.0..rc4', 'godot-demo-projects': 'godot demos (binary)',
         'twemoji': 'twemoji (PNG/SVG)', 'llvm_ref': 'llvm, REF_DELTA only'}
TOOLS = [('git-dc', '', 'git', 's'), ('gix', '', 'gix', '^'), ('pidx-gpu-rs', '--gpu --sha1=dc-rs', 'pidx-gpu', 'o')]
SMALL = ['awesome', 'zlib', 'jq', 'inc_v7.4-rc3_v7.4-rc4']
SMALL_COL = dict(zip(SMALL, [mf.YELLOW, mf.MAGENTA, mf.GREEN, mf.VIOLET]))   # packs, not tools: avoid the tool colours of (a)
BAR_PACKS = ['awesome', 'jq', 'inc_v7.4-rc3_v7.4-rc4', 'libgit2', 'curl']   # fig_datasets_bars: small packs only, 1.6-135 MB
BAR_SMALL = ['awesome', 'jq', 'inc_v7.4-rc3_v7.4-rc4']
DATA = []


def human(b):
    return '%.1f MB' % (b / 1e6) if b < 1e9 else '%.1f GB' % (b / 1e9)


def draw_small(bx, mean, record, small=SMALL):
    """(b) small packs: PIDX-Rust strong scaling on the CPU path, and the forced-GPU time."""
    TS = [1, 4, 16, 32]
    for p in small:
        col = SMALL_COL[p]
        ys = [mean((p, 'pidx-rs', '--sha1=dc-rs', t)) for t in TS]
        bx.plot(TS, ys, color=col, marker='o', markeredgecolor='white', markeredgewidth=0.6, label=NAMES[p])
        gpu = mean((p, 'pidx-gpu-rs', '--gpu --gpu-min 0 --sha1=dc-rs', 32))
        bx.scatter([128], [gpu], marker='D', s=20, color=col, edgecolor='white', linewidth=0.6, zorder=3)
        if record: DATA.append('small: %s pidx-rs %s forced-gpu %.3f' % (p, ' '.join('T%d %.3f' % (t, y) for t, y in zip(TS, ys)), gpu))
    bx.axvline(64, color=mf.AXIS, linewidth=0.6)
    bx.annotate('GPU\nforced', (128, 0.5), ha='center', va='top', fontsize=8, color=mf.INK2)
    bx.set_xscale('log', base=2); bx.set_yscale('log')
    bx.xaxis.set_major_locator(FixedLocator(TS + [128]))
    bx.xaxis.set_major_formatter(FuncFormatter(lambda v, _: 'GPU' if v == 128 else '%d' % v)); bx.xaxis.set_minor_locator(NullLocator())
    bx.yaxis.set_major_locator(FixedLocator([0.01, 0.03, 0.1, 0.3, 1])); bx.yaxis.set_minor_locator(NullLocator())
    bx.yaxis.set_major_formatter(FuncFormatter(lambda v, _: '%g' % v)); bx.set_ylim(0.01, 1.5); bx.set_xlim(0.8, 180)
    bx.set_xlabel('PIDX-Rust threads (CPU path)'); bx.set_ylabel('Time (s), log scale')
    bx.set_title('(b) Small packs: CPU threads vs forced GPU', loc='left')
    bx.legend(loc='lower center', bbox_to_anchor=(0.45, 1.07), ncol=len(small) if len(small) <= 3 else 2, handlelength=1.2, columnspacing=0.8)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('logdir'); ap.add_argument('--out', default=HERE); a = ap.parse_args()
    G = defaultdict(list)
    for f in ('datasets.log', 'datasets2.log'):
        for r in parse(os.path.join(a.logdir, f)):
            if 'total' in r: G[(r['repo'], r['tool'], r['extra'], r['T'])].append(r['total'])
    size = {}
    for line in open(os.path.join(a.logdir, 'mkdata_extra2.log'), errors='replace'):
        m = re.search(r'\s(\d+) \w+ +\d+ [\d:]+ data/extra/(\S+)\.pack$', line)
        if m: size[m.group(2)] = int(m.group(1))
    packs = sorted(NAMES, key=lambda p: size[p])
    mean = lambda k: st.mean(G[k])

    mf.WIDE.add('fig_datasets')
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(mf.COL2, 2.9), gridspec_kw={'width_ratios': [1.55, 1], 'wspace': 0.55})
    # (a) every pack, three tools
    for tool, extra, ent, mk in TOOLS:
        xs = [mean((p, tool, extra, 32)) for p in packs]
        ax.scatter(xs, range(len(packs)), marker=mk, s=26, color=mf.TOOL[ent][1], edgecolor='white', linewidth=0.6, zorder=3,
                   label='PIDX (default)' if ent == 'pidx-gpu' else mf.TOOL[ent][0])
    for y, p in enumerate(packs):
        g, x = mean((p, 'git-dc', '', 32)), mean((p, 'pidx-gpu-rs', '--gpu --sha1=dc-rs', 32))
        ax.plot([x, g], [y, y], color=mf.GRID, linewidth=1.2, zorder=1)
        ax.annotate('%.1f×' % (g / x), (1.0, y), xycoords=('axes fraction', 'data'),
                    xytext=(4, 0), textcoords='offset points', va='center', ha='left', fontsize=8, color=mf.INK)
        DATA.append('datasets: %s %s git %.3f gix %.3f pidx-c %.3f pidx %.3f x%.1f' % (p, size[p], g, mean((p, 'gix', '', 32)),
                    mean((p, 'pidx', '--sha1=dc', 32)), x, g / x))
    ax.set_xscale('log'); ax.set_xlim(0.01, 300)
    ax.xaxis.set_major_locator(FixedLocator([0.01, 0.1, 1, 10, 100]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: '%g' % v)); ax.xaxis.set_minor_locator(NullLocator())
    ax.set_yticks(range(len(packs))); ax.set_yticklabels(['%s, %s' % (NAMES[p], human(size[p])) for p in packs])
    ax.invert_yaxis(); ax.grid(axis='y', visible=False); ax.set_xlabel('Time (s), 32 threads, log scale')
    ax.set_title('(a) Every pack: speedup over git on the right', loc='left')
    ax.legend(loc='lower center', bbox_to_anchor=(0.45, 1.07), ncol=3, handletextpad=0.2, columnspacing=0.9)
    draw_small(bx, mean, True)
    mf.save(fig, 'fig_datasets', a.out)

    # Small packs only, drawn like fig_speedup: speedup over git as bars (linear axis), labelled with time and speedup.
    bpacks = BAR_PACKS
    mf.WIDE.add('fig_datasets_bars')
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(mf.COL2, 2.4), gridspec_kw={'width_ratios': [1.55, 1], 'wspace': 0.55})
    h = 0.36
    for off, (tool, extra, ent) in zip((-h / 2, h / 2), [('gix', '', 'gix'), ('pidx-gpu-rs', '--gpu --sha1=dc-rs', 'pidx-gpu')]):
        ts = [mean((p, tool, extra, 32)) for p in bpacks]; sp = [mean((p, 'git-dc', '', 32)) / t for p, t in zip(bpacks, ts)]
        r = ax.barh([y + off for y in range(len(bpacks))], sp, height=h, color=mf.TOOL[ent][1],
                    label='PIDX (default)' if ent == 'pidx-gpu' else mf.TOOL[ent][0])
        for rect, t, v in zip(r, ts, sp):
            ax.annotate('%s  %.1f×' % ('%.1f s' % t if t >= 10 else '%.2f s' % t, v), (rect.get_width(), rect.get_y() + rect.get_height() / 2),
                        xytext=(3, 0), textcoords='offset points', va='center', ha='left', fontsize=8, color=mf.INK)
    ax.set_yticks(range(len(bpacks)))
    ax.set_yticklabels(['%s, %s\ngit %s' % (NAMES[p], human(size[p]), '%.1f s' % mean((p, 'git-dc', '', 32)) if mean((p, 'git-dc', '', 32)) >= 10
                        else '%.2f s' % mean((p, 'git-dc', '', 32))) for p in bpacks], linespacing=1.0)
    ax.invert_yaxis(); ax.grid(axis='y', visible=False); ax.set_xlim(0, 18); ax.set_xlabel('Speedup over git 2.56.1 (32 threads)')
    ax.set_title('(a) Small packs: time and speedup over git', loc='left')
    ax.legend(loc='lower center', bbox_to_anchor=(0.45, 1.04), ncol=2, handlelength=1, columnspacing=0.9)
    draw_small(bx, mean, False, BAR_SMALL)
    mf.save(fig, 'fig_datasets_bars', a.out)
    with open(os.path.join(a.out, 'datasets_data.txt'), 'w') as f: f.write('\n'.join(DATA) + '\n')


if __name__ == '__main__':
    main()
