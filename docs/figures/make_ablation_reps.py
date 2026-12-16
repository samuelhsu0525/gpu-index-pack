#!/usr/bin/env python3
"""Camera-ready fig_ablation and fig_depth from the repeated ablation run (bench/ablation.sh with REPS=3).

usage: make_ablation_reps.py LOG [--out DIR]
  LOG: ablation_reps.log. Every configuration ran 3 times; the blk*/bigh* sweeps ran on the Linux kernel and then on
  llvm-project under the same tag, so their k-th occurrence is Linux for even k and llvm-project for odd k.
Each plotted point is the mean of the repetitions; the per-point sd is written to ablation_reps_data.txt.
Draws with the same functions (and style) as make_figures.py.
"""
import argparse, os, re, statistics as st, sys
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, '..', '..', 'bench'))
import make_figures as mf          # noqa: E402
from parse_bench import parse      # noqa: E402

FIELDS = ('walk', 'cmax', 'gapp', 'total', 'p2')


def averaged(rows):
    """One row per configuration with the mean of every timing field; blk/bigh sweeps keep the Linux, llvm order."""
    groups, seen = OrderedDict(), {}
    for r in rows:
        if 'total' not in r: continue
        key = (r['repo'], r['tool'], r['extra'])
        if re.match(r'(blk|bigh)\d+$', r['repo']):
            k = seen.get(key, 0); seen[key] = k + 1
            key += ('linux' if k % 2 == 0 else 'llvm',)
        groups.setdefault(key, []).append(r)
    # blk/bigh: emit Linux then llvm for each threshold, as fig_ablation expects
    out, sd = [], []
    for key, rs in sorted(groups.items(), key=lambda kv: (kv[0][:3], kv[0][3:] != ('linux',))):
        m = dict(rs[0])
        for f in FIELDS:
            v = [r[f] for r in rs if f in r]
            if v: m[f] = st.mean(v)
            if len(v) > 1: sd.append('%s %s %s %s: %s mean %.3f sd %.3f n=%d' % (*key[:1], key[1], key[2] or '-', key[3] if len(key) > 3 else '', f, st.mean(v), st.stdev(v), len(v)))
        out.append(m)
    return out, sd


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('log'); ap.add_argument('--out', default=HERE); a = ap.parse_args()
    A, sd = averaged(parse(a.log))
    mf.fig_ablation(A, a.out); mf.fig_depth(A, a.out)
    with open(os.path.join(a.out, 'ablation_reps_data.txt'), 'w') as f: f.write('\n'.join(sd) + '\n')


if __name__ == '__main__':
    main()
