#!/usr/bin/env python3
"""Paper figures for pidx, regenerated from the raw benchmark logs.

usage: make_figures.py --a6000 DIR --m1 LOG [--out DIR]
       make_figures.py --run 'Platform=DIR' [--run 'Platform=DIR' ...] [--threads N] [--out DIR]
  DIR (A6000 server): compare.log, scaling.log, ablation.log, sha1dc_test.log   (bench/*.sh output)
  LOG (Apple M1):     output of bench/macos.sh
Writes fig_*.pdf (for LaTeX) and fig_*.png (preview) and figures_data.txt (every plotted number).

Colours follow one entity across all figures (categorical slots in fixed order, validated for colour-vision
deficiency); git 2.56.1, the baseline, is neutral grey. Values are printed on bars, so no figure relies on
colour alone.
"""
import argparse, os, re, sys, statistics
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'bench'))
from parse_bench import parse, medians  # noqa: E402

# ---------------------------------------------------------------- style
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET = '#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#6250d6'
GREY, INK, INK2, MUTED, GRID, AXIS = '#9a9893', '#0b0b0b', '#52514e', '#898781', '#e1e0d9', '#c3c2b7'
TOOL = {  # entity -> (label, colour)
    'git':     ('git 2.56.1', GREY),
    'git-rs':  ('git + Rust sha1dc patch', YELLOW),
    'git-simd': ('git + SIMD/ARMv8 sha1dc patch', MAGENTA),
    'gix':     ('gitoxide', AQUA),
    'pidx-c':  ('pidx CPU (C sha1dc)', VIOLET),
    'pidx-rs': ('pidx CPU (Rust sha1dc)', ORANGE),
    'pidx-gpu': ('pidx GPU (GPU sha1dc)', BLUE),
}
REPO = {'linux': 'Linux kernel', 'llvm': 'llvm-project', 'git': 'git/git'}
plt.rcParams.update({
    'font.family': 'sans-serif', 'font.sans-serif': ['Helvetica', 'Arial', 'DejaVu Sans'],
    'font.size': 7.5, 'axes.titlesize': 8, 'axes.labelsize': 7.5, 'xtick.labelsize': 7, 'ytick.labelsize': 7,
    'legend.fontsize': 6.8, 'axes.edgecolor': AXIS, 'axes.linewidth': 0.6, 'axes.labelcolor': INK2,
    'xtick.color': MUTED, 'ytick.color': MUTED, 'xtick.major.width': 0.6, 'ytick.major.width': 0.6,
    'axes.spines.top': False, 'axes.spines.right': False, 'axes.grid': True, 'grid.color': GRID,
    'grid.linewidth': 0.5, 'axes.axisbelow': True, 'axes.titleweight': 'bold', 'axes.titlecolor': INK,
    'legend.frameon': False, 'savefig.bbox': 'tight', 'savefig.pad_inches': 0.02, 'pdf.fonttype': 42,
    'lines.linewidth': 1.4, 'lines.markersize': 4,
})
COL1, COL2 = 3.33, 7.0   # single / double column width (inches), ACM sigconf
DATA = []                # every plotted number, written to figures_data.txt


def note(fig, *vals):
    DATA.append('%s: %s' % (fig, ' '.join(str(v) for v in vals)))


def save(fig, name, out):
    for ext in ('pdf', 'png'):
        fig.savefig(os.path.join(out, '%s.%s' % (name, ext)), dpi=220)
    plt.close(fig)
    print('wrote', name)


def bar_label(ax, rects, texts, inside_min=None, pad=3):
    for r, t in zip(rects, texts):
        w = r.get_width()
        ax.annotate(t, (w, r.get_y() + r.get_height() / 2), xytext=(pad, 0), textcoords='offset points',
                    va='center', ha='left', fontsize=6.5, color=INK)


def med(G, tool, extra, T, repo):
    m = G.get((tool, extra, T, repo))
    return m


def repo_key(repo):  # compare.sh uses git/linux/llvm; scaling/ablation use free tags
    return repo


# ---------------------------------------------------------------- figures
def fig_motivation(C, out):
    """Where git index-pack spends its time (32 threads): the serial pass 1 dominates."""
    fig, ax = plt.subplots(figsize=(COL1, 1.25))
    repos = ['linux', 'llvm', 'git']
    segs = [('Pass 1 (serial)', BLUE), ('Pass 2 (32 threads)', ORANGE), ('Sort, write, other', GREY)]
    for y, r in enumerate(repos):
        m = med(C, 'git-dc', '', 32, r)
        p1, p2 = m['p1'], m['p2']; other = m['total'] - p1 - p2
        vals = [p1, p2, other]; left = 0
        for (lab, col), v in zip(segs, vals):
            ax.barh(y, v / m['total'] * 100, left=left, color=col, height=0.55, edgecolor='white', linewidth=1, label=lab if y == 0 else None)
            if v / m['total'] > 0.08:
                ax.text(left + v / m['total'] * 50, y, '%.0f%%' % (v / m['total'] * 100), ha='center', va='center',
                        color='white', fontsize=6.5, fontweight='bold')
            left += v / m['total'] * 100
        ax.text(101.5, y, '%.0f s' % m['total'] if m['total'] >= 10 else '%.1f s' % m['total'], va='center', fontsize=6.5, color=INK)
        note('motivation', r, 'total', m['total'], 'p1', p1, 'p2', p2, 'other', round(other, 2))
    ax.set_yticks(range(len(repos))); ax.set_yticklabels([REPO[r] for r in repos]); ax.invert_yaxis()
    ax.set_xlim(0, 100); ax.set_xlabel('Share of git index-pack time (%)')
    ax.grid(axis='y', visible=False)
    ax.legend(loc='lower center', bbox_to_anchor=(0.5, 1.0), ncol=3, handlelength=1, columnspacing=1)
    save(fig, 'fig_motivation', out)


def fig_speedup(C, out):
    """End-to-end time per tool, one panel per repository (32 threads, median of 3)."""
    rows = [('git', 'git-dc', ''), ('git-rs', 'git-dscho', ''), ('gix', 'gix', ''),
            ('pidx-c', 'pidx', '--sha1=dc'), ('pidx-rs', 'pidx-rs', '--sha1=dc-rs'), ('pidx-gpu', 'pidx-gpu-rs', '--gpu --sha1=dc-rs')]
    fig, axes = plt.subplots(1, 3, figsize=(COL2, 1.75), gridspec_kw={'wspace': 0.08})
    for ax, r in zip(axes, ['linux', 'llvm', 'git']):
        base = med(C, 'git-dc', '', 32, r)['total']
        vals, cols, labs, txt = [], [], [], []
        for key, tool, extra in rows:
            m = med(C, tool, extra, 32, r)
            vals.append(m['total']); cols.append(TOOL[key][1]); labs.append(TOOL[key][0])
            s = '%.1f s' % m['total'] if m['total'] >= 10 else '%.2f s' % m['total']
            txt.append(s if key == 'git' else '%s  %.1f×' % (s, base / m['total']))
            note('speedup', r, key, m['total'], 'x%.2f' % (base / m['total']), 'n=%d' % m['n'], m['all'])
        if r == 'git':
            txt[-1] += ' *'
        rects = ax.barh(range(len(vals)), vals, color=cols, height=0.62)
        bar_label(ax, rects, txt)
        ax.set_title(REPO[r], loc='left'); ax.invert_yaxis()
        ax.set_xlim(0, max(vals) * 1.55); ax.grid(axis='y', visible=False)
        ax.set_yticks(range(len(vals))); ax.set_yticklabels(labs if r == 'linux' else [])
        ax.set_xlabel('Time (s)')
    fig.text(0.99, -0.13, '* packs under 1 GB automatically use the CPU path', ha='right', fontsize=6, color=MUTED)
    save(fig, 'fig_speedup', out)


def fig_strong(S, out):
    """Strong scaling: speedup over the same program on 1 thread."""
    fig, ax = plt.subplots(figsize=(COL1, 2.0))
    series = [('pidx', '--sha1=dc', 'linux', BLUE, 'o', '-', 'pidx, Linux kernel'),
              ('pidx-rs', '--sha1=dc-rs', 'llvm', ORANGE, 'o', '-', 'pidx, llvm-project'),
              ('pidx', '--sha1=dc', 'git', AQUA, 'o', '-', 'pidx, git/git'),
              ('git-dc', '', 'llvm', ORANGE, 's', '--', 'git, llvm-project')]
    for tool, extra, repo, col, mk, ls, lab in series:
        pts = sorted((k[2], m['total']) for k, m in S.items() if k[0] == tool and k[1] == extra and k[3] == repo)
        if not pts or pts[0][0] != 1: continue
        t1 = pts[0][1]
        xs = [p[0] for p in pts]; ys = [t1 / p[1] for p in pts]
        ax.plot(xs, ys, color=col, marker=mk, linestyle=ls, label=lab, markeredgecolor='white', markeredgewidth=0.6)
        dy = {'pidx, Linux kernel': 5, 'pidx, llvm-project': -5}.get(lab, 0)
        ax.annotate('%.1f×' % ys[-1], (xs[-1], ys[-1]), xytext=(4, dy), textcoords='offset points', va='center', fontsize=6.5, color=INK)
        note('strong', lab, list(zip(xs, [round(p[1], 2) for p in pts], [round(y, 2) for y in ys])))
    xs = [1, 2, 4, 8, 16, 32, 64]
    ax.plot([1, 32], [1, 32], color=AXIS, linewidth=0.9, zorder=0); ax.text(22, 26, 'ideal', color=MUTED, fontsize=6.5, rotation=0)
    ax.set_xscale('log', base=2); ax.set_yscale('log', base=2)
    ax.xaxis.set_major_locator(FixedLocator(xs)); ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d' % v))
    ax.yaxis.set_major_locator(FixedLocator([1, 2, 4, 8, 16, 32])); ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d×' % v))
    ax.set_xlim(0.85, 80); ax.set_ylim(0.85, 40)
    ax.set_xlabel('Threads (32 physical cores; 64 = SMT)'); ax.set_ylabel('Speedup over 1 thread')
    ax.legend(loc='upper left', handlelength=2.2)
    save(fig, 'fig_strong_scaling', out)


# reconstructed bytes of the weak-scaling slices (GB): measured with pidx-gpu (see docs/report.md, weak scaling)
WEAK_REC = {8: 12.8, 16: 62.1, 32: 161.5}


def fig_weak(S, out):
    """Weak scaling with ~206 MB of pack per thread (nested prefixes of the Linux kernel pack)."""
    fig, (a, b) = plt.subplots(1, 2, figsize=(COL1, 1.6), gridspec_kw={'wspace': 0.42})
    for tool, extra, col, lab in (('pidx-rs', '--sha1=dc-rs', ORANGE, 'Rust sha1dc'), ('pidx', '--sha1=dc', VIOLET, 'C sha1dc')):
        pts = {}
        for k, m in S.items():
            mm = re.match(r'weak(\d+)$', k[3])
            if mm and k[0] == tool and k[1] == extra: pts[int(mm[1])] = m
        T = sorted(pts)
        a.plot(T, [pts[t]['walk'] for t in T], color=col, marker='o', label=lab, markeredgecolor='white', markeredgewidth=0.6)
        Tb = [t for t in T if t in WEAK_REC]
        b.plot(Tb, [WEAK_REC[t] / (pts[t]['p2'] * t) for t in Tb], color=col, marker='o', label=lab, markeredgecolor='white', markeredgewidth=0.6)
        note('weak', lab, 'pass1', [(t, pts[t]['walk']) for t in T], 'pass2 GB/s/thread', [(t, round(WEAK_REC[t] / (pts[t]['p2'] * t), 3)) for t in Tb])
    for ax in (a, b):
        ax.set_xscale('log', base=2); ax.xaxis.set_major_locator(FixedLocator([1, 2, 4, 8, 16, 32]))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d' % v)); ax.set_xlabel('Threads')
    a.set_ylim(0, 5); a.set_ylabel('Pass 1 time (s)'); a.set_title('Pass 1', loc='left')
    b.set_xlim(6, 40); b.set_ylim(0, 0.55); b.set_ylabel('GB/s per thread'); b.set_title('Pass 2', loc='left')
    a.legend(loc='lower left')
    save(fig, 'fig_weak_scaling', out)


def fig_breakdown(C, out):
    """pidx phase times, CPU vs GPU (Rust sha1dc), with the concurrent whole-pack checksum."""
    fig, ax = plt.subplots(figsize=(COL2 * 0.62, 1.55))
    cfgs = [('linux', 'pidx-rs', '--sha1=dc-rs', 'Linux kernel, CPU'), ('linux', 'pidx-gpu-rs', '--gpu --sha1=dc-rs', 'Linux kernel, GPU'),
            ('llvm', 'pidx-rs', '--sha1=dc-rs', 'llvm-project, CPU'), ('llvm', 'pidx-gpu-rs', '--gpu --sha1=dc-rs', 'llvm-project, GPU')]
    segs = [('Pass 1', BLUE), ('Stitch + delta tree', YELLOW), ('Pass 2 (delta resolution)', ORANGE), ('Sort + write', AQUA)]
    labels = []
    for y, (repo, tool, extra, lab) in enumerate(cfgs):
        m = med(C, tool, extra, 32, repo)
        vals = [m.get('map', 0) + m['walk'], m['stitch'] + m['tree'], m['p2'], m['sort'] + m['write']]
        left = 0
        for (sl, col), v in zip(segs, vals):
            ax.barh(y, v, left=left, color=col, height=0.5, edgecolor='white', linewidth=1, label=sl if y == 0 else None)
            if v > 1.6: ax.text(left + v / 2, y, '%.1f' % v, ha='center', va='center', color='white' if col != YELLOW else INK, fontsize=6.3, fontweight='bold')
            left += v
        ax.text(left + 0.3, y, '%.1f s' % m['total'], va='center', fontsize=6.5, color=INK)
        ax.plot([0, m['packsum']], [y + 0.36, y + 0.36], color=INK2, linewidth=1.6, solid_capstyle='butt')
        labels.append(lab)
        note('breakdown', lab, 'pass1', round(vals[0], 2), 'stitch+tree', round(vals[1], 2), 'pass2', vals[2], 'sort+write', round(vals[3], 2),
             'packsum', m['packsum'], 'total', m['total'])
    ax.plot([], [], color=INK2, linewidth=1.6, label='Whole-pack sha1dc (concurrent)')
    h, l = ax.get_legend_handles_labels(); order = [l.index(x) for x in [s[0] for s in segs] + ['Whole-pack sha1dc (concurrent)']]
    ax.set_yticks(range(len(cfgs))); ax.set_yticklabels(labels); ax.invert_yaxis(); ax.grid(axis='y', visible=False)
    ax.set_xlabel('Time (s)'); ax.set_xlim(0, 30)
    ax.legend([h[i] for i in order], [l[i] for i in order], loc='upper center', bbox_to_anchor=(0.45, 1.32), ncol=3, handlelength=1.2, columnspacing=1)
    save(fig, 'fig_breakdown', out)


def fig_gpu_pass2(C, out):
    """What the GPU pass 2 is made of (pidx GPU, Rust sha1dc)."""
    fig, ax = plt.subplots(figsize=(COL1, 1.15))
    segs = [('Plan', GREY, lambda m: m['gplan']), ('Gather + H2D', YELLOW, lambda m: m['gprep'] + m['gh2d']),
            ('Inflate (nvCOMP)', AQUA, lambda m: m['ginf']), ('Apply deltas', ORANGE, lambda m: m['gapp']),
            ('sha1dc (GPU)', BLUE, lambda m: m['gsha']), ('Large objects, CPU', MAGENTA, lambda m: m['gout']),
            ('Other (sync, bookkeeping)', '#d9d8d2', lambda m: max(0.0, m['p2'] - m['gplan'] - m['gprep'] - m['gh2d'] - m['ginf'] - m['gapp'] - m['gsha'] - m['gout']))]
    for y, r in enumerate(['linux', 'llvm']):
        m = med(C, 'pidx-gpu-rs', '--gpu --sha1=dc-rs', 32, r); left = 0
        for lab, col, f in segs:
            v = f(m)
            ax.barh(y, v, left=left, color=col, height=0.5, edgecolor='white', linewidth=1, label=lab if y == 0 else None)
            if v > 0.9: ax.text(left + v / 2, y, '%.1f' % v, ha='center', va='center', color='white' if col not in (YELLOW, '#d9d8d2') else INK, fontsize=6.2, fontweight='bold')
            left += v
        ax.text(left + 0.15, y, '%.1f s' % m['p2'], va='center', fontsize=6.5, color=INK)
        note('gpu_pass2', r, {lab: round(f(m), 3) for lab, _, f in segs}, 'pass2', m['p2'])
    ax.set_yticks([0, 1]); ax.set_yticklabels([REPO['linux'], REPO['llvm']]); ax.invert_yaxis(); ax.grid(axis='y', visible=False)
    ax.set_xlabel('GPU pass-2 time (s)')
    ax.legend(loc='upper center', bbox_to_anchor=(0.45, 1.75), ncol=3, handlelength=1.1, columnspacing=0.8)
    save(fig, 'fig_gpu_pass2', out)


def fig_sha1dc_gpu(path, out):
    """GPU sha1dc throughput by buffer size (one thread per buffer) vs. the CPU."""
    sizes, gbs, cpu1 = [], [], None
    for line in open(path):
        m = re.match(r'throughput (\d+) B .*= +([\d.]+) GB/s', line)
        if m: sizes.append(int(m[1])); gbs.append(float(m[2]))
        m = re.search(r'CPU\(1 core\) checked ([\d.]+) MB/s', line)
        if m and line.startswith('random'): cpu1 = float(m[1]) / 1000
    fig, ax = plt.subplots(figsize=(COL1, 1.5))
    labels = ['1 KB' if s == 1024 else '%d KB' % (s // 1024) if s < 1 << 20 else '%d MB' % (s >> 20) for s in sizes]
    rects = ax.bar(range(len(sizes)), gbs, color=BLUE, width=0.55)
    for r, v in zip(rects, gbs):
        ax.annotate('%.0f' % v, (r.get_x() + r.get_width() / 2, v), xytext=(0, 2), textcoords='offset points', ha='center', fontsize=6.5, color=INK)
    cpu32 = cpu1 * 32
    ax.axhline(cpu32, color=VIOLET, linewidth=1.3)
    ax.text(len(sizes) - 0.5, cpu32 + 2, 'CPU sha1dc × 32 cores (%.1f GB/s)' % cpu32, ha='right', fontsize=6.3, color=INK2,
            bbox=dict(boxstyle='round,pad=0.2', facecolor='white', edgecolor='none'), zorder=5)
    ax.set_xticks(range(len(sizes))); ax.set_xticklabels(labels); ax.set_xlabel('Buffer size (one GPU thread per buffer)')
    ax.set_ylabel('Throughput (GB/s)'); ax.set_ylim(0, max(gbs) * 1.18); ax.grid(axis='x', visible=False)
    note('sha1dc_gpu', list(zip(labels, gbs)), 'cpu1core GB/s', cpu1)
    save(fig, 'fig_sha1dc_gpu', out)


def fig_ablation(A, out):
    """(a) pass-1 chunks per thread, (b) block-per-delta threshold, (c) CPU hand-off size for sha1dc."""
    rows = A
    fig, axes = plt.subplots(1, 3, figsize=(COL2, 1.5), gridspec_kw={'wspace': 0.38})
    a, b, c = axes
    # (a) chunks per thread: rows tagged linux with --cpt N
    cpt = sorted((int(re.search(r'--cpt (\d+)', r['extra'])[1]), r) for r in rows if r['tool'] == 'pidx' and '--cpt' in r['extra'])
    xs = [k for k, _ in cpt]
    a.plot(xs, [r['walk'] for _, r in cpt], color=BLUE, marker='o', label='Pass 1', markeredgecolor='white', markeredgewidth=0.6)
    a.plot(xs, [r['cmax'] for _, r in cpt], color=ORANGE, marker='o', label='Slowest chunk', markeredgecolor='white', markeredgewidth=0.6)
    a.set_xscale('log', base=2); a.xaxis.set_major_locator(FixedLocator(xs)); a.xaxis.set_major_formatter(FuncFormatter(lambda v, _: '%d' % v))
    a.set_xlabel('Chunks per thread'); a.set_ylabel('Time (s)'); a.set_ylim(0, None); a.legend(loc='upper right')
    a.set_title('(a) Pass-1 decomposition', loc='left')
    note('ablation_cpt', [(k, r['walk'], r['cmax']) for k, r in cpt])
    # (b) block threshold: rows tagged blkN, linux first then llvm for every N
    blk = [r for r in rows if re.match(r'blk\d+$', r['repo'])]
    for idx, (repo, col) in enumerate((('Linux kernel', BLUE), ('llvm-project', ORANGE))):
        pts = [(int(r['repo'][3:]), r['gapp']) for r in blk[idx::2] if 'gapp' in r]
        pts.sort(); warp = [p for p in pts if p[0] >= 10 ** 6]; pts = [p for p in pts if p[0] < 10 ** 6]
        b.plot([p[0] for p in pts], [p[1] for p in pts], color=col, marker='o', label=repo, markeredgecolor='white', markeredgewidth=0.6)
        if warp: b.scatter([1024], [warp[0][1]], color=col, marker='x', s=18, zorder=3)
        note('ablation_blk', repo, pts, 'warp-only', warp)
    b.set_xscale('log', base=2); b.set_xticks([4, 16, 64, 256, 1024]); b.set_xticklabels(['4', '16', '64', '256', 'warp\nonly'])
    b.set_xlabel('Block-per-delta threshold (KB)'); b.set_ylabel('GPU apply time (s)'); b.set_ylim(0, None); b.legend(loc='upper left')
    b.set_title('(b) Delta kernel granularity', loc='left')
    # (c) bigh
    big = [r for r in rows if re.match(r'bigh\d+$', r['repo'])]
    for idx, (repo, col) in enumerate((('Linux kernel', BLUE), ('llvm-project', ORANGE))):
        pts = sorted((int(r['repo'][4:]), r['total']) for r in big[idx::2])
        c.plot([p[0] for p in pts], [p[1] for p in pts], color=col, marker='o', label=repo, markeredgecolor='white', markeredgewidth=0.6)
        note('ablation_bigh', repo, pts)
    c.set_xscale('log', base=2); c.set_xticks([2, 8, 32]); c.set_xticklabels(['2', '8', '32'])
    c.set_xlabel('CPU-hash threshold (MB)'); c.set_ylabel('Total time (s)'); c.set_ylim(0, 23); c.legend(loc='lower left')
    c.set_title('(c) sha1dc CPU/GPU split', loc='left')
    save(fig, 'fig_ablation', out)


def fig_depth(A, out):
    """Sensitivity to the maximum delta-chain depth (git/git repacked)."""
    fig, ax = plt.subplots(figsize=(COL1, 1.5))
    for tool, extra, key in (('git-dc', '', 'git'), ('pidx-rs', '--sha1=dc-rs', 'pidx-rs'), ('pidx-gpu-rs', '--gpu --gpu-min 0 --sha1=dc-rs', 'pidx-gpu')):
        pts = sorted((int(r['repo'][1:]), r['total']) for r in A if r['tool'] == tool and r['extra'] == extra and re.match(r'd\d+$', r['repo']))
        lab = TOOL[key][0] + (', forced on' if key == 'pidx-gpu' else '')
        ax.plot([p[0] for p in pts], [p[1] for p in pts], color=TOOL[key][1], marker='o', label=lab, markeredgecolor='white', markeredgewidth=0.6)
        note('depth', key, pts)
    ax.set_xscale('log'); ax.set_xticks([10, 50, 250]); ax.set_xticklabels(['10', '50', '250'])
    ax.set_xlabel('Maximum delta depth'); ax.set_ylabel('Time (s)'); ax.set_ylim(0, None); ax.legend(loc='center right')
    save(fig, 'fig_depth', out)


def fig_platforms(C, M, out):
    """Speedup over git 2.56.1 on each machine (same packs)."""
    fig, axes = plt.subplots(1, 2, figsize=(COL2 * 0.75, 1.65), gridspec_kw={'wspace': 0.1, 'width_ratios': [1.25, 1]})
    plans = [
        ('A6000 server: 2× Xeon 6226R, 32 threads', C, 32, [('git-simd', 'git-chacon', ''), ('git-rs', 'git-dscho', ''), ('pidx-c', 'pidx', '--sha1=dc'),
                                                           ('pidx-rs', 'pidx-rs', '--sha1=dc-rs'), ('pidx-gpu', 'pidx-gpu-rs', '--gpu --sha1=dc-rs')]),
        ('Apple M1 (4P+4E cores), 8 threads', M, 8, [('git-simd', 'git-chacon', ''), ('pidx-c', 'pidx', '--sha1=dc')]),
    ]
    for ax, (title, G, T, tools) in zip(axes, plans):
        repos = ['linux', 'llvm', 'git']; w = 0.8 / len(tools)
        for i, (key, tool, extra) in enumerate(tools):
            ys = []
            for r in repos:
                base = G[('git-dc', '', T, r)]['total']; m = G.get((tool, extra, T, r))
                ys.append(base / m['total'] if m else 0)
            xs = [j + (i - (len(tools) - 1) / 2) * w for j in range(len(repos))]
            rects = ax.bar(xs, ys, width=w * 0.9, color=TOOL[key][1], label=TOOL[key][0])
            for rr, v in zip(rects, ys):
                ax.annotate('%.1f' % v, (rr.get_x() + rr.get_width() / 2, v), xytext=(0, 1.5), textcoords='offset points', ha='center', fontsize=5.6, color=INK)
            note('platforms', title, key, list(zip(repos, [round(y, 2) for y in ys])))
        ax.axhline(1, color=GREY, linewidth=0.9)
        ax.set_xticks(range(len(repos))); ax.set_xticklabels([REPO[r] for r in repos]); ax.grid(axis='x', visible=False)
        ax.set_title(title, loc='left', fontsize=7.2)
    axes[0].set_ylabel('Speedup over git 2.56.1')
    ymax = max(ax.get_ylim()[1] for ax in axes)
    for ax in axes: ax.set_ylim(0, ymax * 1.08)
    axes[1].set_yticklabels([])
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc='upper center', bbox_to_anchor=(0.5, 1.27), ncol=3, handlelength=1, columnspacing=0.9)
    save(fig, 'fig_platforms', out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--a6000'); ap.add_argument('--m1'); ap.add_argument('--out')
    ap.add_argument('--run', action='append', metavar='LABEL=DIRECTORY', help='plot one result directory; repeat for each platform')
    ap.add_argument('--threads', type=int, help='restrict cross-platform comparison to this thread count')
    a = ap.parse_args()
    if a.run:
        if a.a6000 or a.m1:
            ap.error('--run cannot be combined with --a6000 or --m1')
        if a.threads is not None and a.threads < 1:
            ap.error('--threads must be positive')
        from pathlib import Path
        from platform_figures import draw_results
        try:
            draw_results(a.run, Path(a.out or 'results/platform-figures'), a.threads)
        except (ValueError, OSError) as error:
            ap.error(str(error))
        return
    if not a.a6000 or a.threads is not None:
        ap.error('provide --run for platform plots or --a6000 for the legacy paper plots; --threads requires --run')
    a.out = a.out or os.path.dirname(os.path.abspath(__file__))
    os.makedirs(a.out, exist_ok=True)
    C = medians(parse(os.path.join(a.a6000, 'compare.log')))
    S = medians(parse(os.path.join(a.a6000, 'scaling.log')))
    A = parse(os.path.join(a.a6000, 'ablation.log'))
    fig_motivation(C, a.out); fig_speedup(C, a.out); fig_breakdown(C, a.out); fig_gpu_pass2(C, a.out)
    fig_strong(S, a.out); fig_weak(S, a.out); fig_ablation(A, a.out); fig_depth(A, a.out)
    fig_sha1dc_gpu(os.path.join(a.a6000, 'sha1dc_test.log'), a.out)
    if a.m1:
        fig_platforms(C, medians(parse(a.m1)), a.out)
    with open(os.path.join(a.out, 'figures_data.txt'), 'w') as f:
        f.write('\n'.join(DATA) + '\n')


if __name__ == '__main__':
    main()
