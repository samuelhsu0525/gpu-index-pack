#!/usr/bin/env python3
# Tables for the rebuttal experiments.  usage: rebuttal_tables.py <dir with the logs>
#   speculation.log adversarial.log datasets.log network.log ablation_reps.log scaling_all.log (any subset)
import os, re, sys, statistics as st
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parse_bench as pb
D = sys.argv[1]
SPEC = re.compile(r'spec probe_objs=(\d+) accept_mb=([-\d.]+) \| chunks ok (\d+) resync (\d+) discarded (\d+) empty (\d+)(?: \(no candidate (\d+)\))? \| probes (\d+) '
                  r'inflated (\d+) near (\d+) probe_t ([\d.]+) \| bogus objs (\d+) MB ([\d.]+) waste_t ([\d.]+) \| rewalk objs (\d+) MB ([\d.]+)')
KEYS = 'objs accept ok resync disc empty nocand probes infl near probe_t bobj bmb waste robj rmb'.split()

def parse_spec(path):
    rows = pb.parse(path); i = 0
    for line in open(path, errors='replace'):
        if line.startswith('## pidx'): i += 1
        m = SPEC.search(line)
        if m: rows_pidx = [r for r in rows if r['tool'].startswith('pidx')]; rows_pidx[i - 1].update(zip(KEYS, [float(x) if x is not None else -1 for x in m.groups()]))
    return rows

def ms(v): return '%.2f' % st.mean(v) + (' ± %.2f' % st.stdev(v) if len(v) > 1 else '')
def med(v): return st.median(v)
def path(n): p = os.path.join(D, n); return p if os.path.exists(p) else None

if path('speculation.log'):
    print('\n=== E2/E8: speculation statistics (T=32)')
    print('%-6s %-28s %6s %5s %5s %5s %5s %9s %7s %5s %7s %7s %7s %7s %6s' % ('repo', 'config', 'chunks', 'ok', 'resyn', 'disc', 'empty', 'probes',
          'inflat', 'near', 'bogusMB', 'waste_s', 'rewlkMB', 'walk_s', 'stitch'))
    for r in parse_spec(path('speculation.log')):
        if 'ok' not in r: continue
        n = int(r['ok'] + r['resync'] + r['disc'] + r['empty'])
        print('%-6s %-28s %6d %5d %5d %5d %5d %9d %7d %5d %7.2f %7.3f %7.2f %7.3f %6.3f  total %.2f' % (r['repo'], r['extra'].replace('--sha1=dc', '').strip() or 'default', n,
              r['ok'], r['resync'], r['disc'], r['empty'], r['probes'], r['infl'], r['near'], r['bmb'], r['waste'], r['rmb'], r['walk'], r['stitch'], r['total']))

if path('adversarial.log'):
    print('\n=== E3: worst cases (median of 3; pidx T=1 = sequential pidx)')
    rows = parse_spec(path('adversarial.log')); g = defaultdict(list)
    for r in rows: g[(r['repo'], r['tool'], r['T'], r['extra'])].append(r)
    for k in sorted(g):
        v = g[k]; t = [x['total'] for x in v if 'total' in x]
        s = ''
        if 'walk' in v[0]: s = 'walk %.2f stitch %.2f resolve %.2f' % (med([x['walk'] for x in v]), med([x['stitch'] for x in v]), med([x['p2'] for x in v]))
        if 'ok' in v[0]: s += ' | ok %d resync %d disc %d empty %d bogusMB %.0f waste %.2f rewalkMB %.0f' % tuple(v[0][x] for x in ('ok', 'resync', 'disc', 'empty', 'bmb', 'waste', 'rmb'))
        if 'p1' in v[0]: s = 'git pass1 %.2f pass2 %.2f' % (med([x['p1'] for x in v]), med([x.get('p2', 0) for x in v]))
        print('%-13s %-12s T=%-3d %-26s n=%d total %s  %s' % (k[0], k[1], k[2], k[3], len(t), ms(t) if t else '-', s))

if path('datasets.log'):
    print('\n=== E6: extra datasets (mean ± sd of 3)')
    rows = pb.parse(path('datasets.log')); g = defaultdict(list)
    for r in rows: g[(r['repo'], r['tool'], r['extra'], r['T'])].append(r.get('total'))
    for k in sorted(g): print('%-22s %-12s %-32s T=%-3d %s' % (k[0], k[1], k[2], k[3], ms([x for x in g[k] if x is not None])))
    for line in open(path('datasets.log')):
        if 'check' in line or 'wall' in line: pass
    print(''.join(l for l in open(path('datasets.log')) if 'check ' in l))

if path('network.log'):
    print('\n=== E4: indexing during a download (replayed at fixed bandwidth)')
    cur = None
    for line in open(path('network.log')):
        m = re.match(r'## net (git|pidx) (\S+) bw=(\d+)', line)
        if m: cur = m.groups(); continue
        m = re.match(r'## clone (\S+)', line)
        if m: cur = ('clone', m[1], ''); print('clone', m[1]); continue
        if cur and cur[0] == 'clone':
            if re.search(r'done|TOTAL|start', line): print('   ', line.rstrip())
            continue
        for key in ('TOTAL', 'DOWNLOAD', 'GPU total', 'RS total'):
            if line.startswith(key): print('%-5s %-6s bw=%-5s %s' % (cur + (line.strip(),)))

if path('ablation_reps.log'):
    print('\n=== E7: ablation, mean ± sd over repetitions')
    rows = pb.parse(path('ablation_reps.log')); g = defaultdict(list)
    seen = defaultdict(int)
    for r in rows:
        if 'total' not in r: continue
        tag = r['repo']
        if re.match(r'(blk|bigh)\d', tag):   # ablation.sh runs these on the Linux pack, then the llvm pack, under one tag
            k0 = (tag, r['tool'], r['extra']); tag += '/' + ('linux', 'llvm')[seen[k0] % 2]; seen[k0] += 1
        g[(tag, r['tool'], r['extra'])].append(r['total'])
    for k, v in g.items(): print('%-18s %-12s %-40s n=%d %s' % (k + (len(v), ms(v))))

if path('scaling_all.log'):
    print('\n=== E5: strong scaling, every configuration on every repo (median of reps; speedup vs own T=1)')
    rows = pb.parse(path('scaling_all.log')); g = defaultdict(list)
    for r in rows:
        if 'total' in r: g[(r['repo'], r['tool'], r['T'])].append(r['total'])
    for repo in ('git', 'llvm', 'linux'):
        for tool in ('pidx', 'pidx-rs', 'pidx-gpu-rs', 'git-dc'):
            if (repo, tool, 1) not in g: continue
            b = med(g[(repo, tool, 1)])
            print('%-6s %-12s ' % (repo, tool) + ' '.join('T%d %.1fs(%.1fx,sd %.2f)' % (t, med(g[(repo, tool, t)]), b / med(g[(repo, tool, t)]),
                  st.stdev(g[(repo, tool, t)]) if len(g[(repo, tool, t)]) > 1 else 0) for t in (1, 2, 4, 8, 16, 32, 64) if (repo, tool, t) in g))
