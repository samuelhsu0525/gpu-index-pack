#!/usr/bin/env python3
# Parse the benchmark logs (output of compare.sh / scaling.sh / ablation.sh / macos.sh).
#   parse_bench.py LOG            one line per run
#   parse_bench.py LOG --median   one line per configuration, median of the repetitions
# As a module: rows = parse(path); groups = medians(rows) -> {(tool, extra, T, repo): median row}
import re, sys, statistics


def parse(path):
    rows, cur = [], None
    section = ''
    for line in open(path, errors='replace'):
        if line.startswith('#### '):
            section = line[5:].strip()
            cur = None
        if line.startswith('## '):
            cur = None
            m = re.match(r'## git (\S+) T=(\d+) (\S+) load=([\d.]+)', line)
            if m:
                cur = dict(tool='git-' + m[1], T=int(m[2]), repo=m[3], extra='', load=float(m[4]), section=section); rows.append(cur); continue
            m = re.match(r'## gix T=(\d+) (\S+) load=([\d.]+)', line)
            if m:
                cur = dict(tool='gix', T=int(m[1]), repo=m[2], extra='', load=float(m[3]), section=section); rows.append(cur); continue
            m = re.match(r'## (pidx\S*) T=(\d+) (\S+) ?(.*?) load=([\d.]+)', line)
            if m:
                cur = dict(tool=m[1], T=int(m[2]), repo=m[3], extra=m[4].strip(), load=float(m[5]), section=section); rows.append(cur); continue
        if cur is None:
            continue
        m = re.search(r'TOTAL\s+([\d.]+) s', line)
        if m: cur['total'] = float(m[1])
        m = re.search(r'\bmode=(tree|level|gpu)\b', line)
        if m: cur['mode'] = m[1]
        m = re.search(r'\binput_repo=(git|linux|llvm)\b', line)
        if m: cur['input_repo'] = m[1]
        m = re.search(r'\bRSS\s+(\d+) KB\b', line)
        if m: cur['rss_bytes'] = int(m[1]) * 1024
        m = re.search(r'([\d.]+) (Indexing|Receiving) objects: 100%', line)
        if m: cur['p1'] = float(m[1])
        m = re.search(r'([\d.]+) Resolving deltas: 100%', line)
        if m: cur['p2end'] = float(m[1])
        m = re.search(r'pass1 walk ([\d.]+) .*?chunk max ([\d.]+), sum ([\d.]+)\) stitch ([\d.]+) \| tree ([\d.]+) resolve ([\d.]+) '
                      r'\| packsum ([\d.]+) \(wait ([\d.]+)\) \| sort ([\d.]+) write ([\d.]+) \| total ([\d.]+)', line)
        if m:
            v = list(map(float, m.groups()))
            cur.update(walk=v[0], cmax=v[1], csum=v[2], stitch=v[3], tree=v[4], p2=v[5], packsum=v[6], wait=v[7],
                       sort=v[8], write=v[9], total=v[10])
        m = re.search(r'\bmap ([\d.]+)', line)
        if m and cur['tool'].startswith('pidx'): cur['map'] = float(m[1])
        if 'gpu: batches' in line or 'gpu: sha1' in line:
            for key, pat in (('gplan', r'\bplan ([\d.]+)'), ('gprep', r'\bprep ([\d.]+)'), ('gh2d', r'\bh2d ([\d.]+)'),
                             ('ginf', r'inflate ([\d.]+)'), ('gapp', r'apply ([\d.]+)'), ('gsha', r'\bsha ([\d.]+) GPU'),
                             ('gfin', r'\bfin ([\d.]+)'), ('gout', r'\bout ([\d.]+)'), ('gd2h', r'd2h ([\d.]+) GB'),
                             ('gcpu', r'cpu sha1dc ([\d.]+)'), ('grec', r'([\d.]+) GB reconstructed'), ('gbatches', r'batches (\d+)')):
                mm = re.search(pat, line)
                if mm: cur[key] = float(mm[1])
        m = re.search(r'probes=(\d+) fixups=(\d+)', line)
        if m: cur['probes'] = int(m[1]); cur['fixups'] = int(m[2])
    for r in rows:
        if 'p2end' in r and 'p1' in r: r['p2'] = round(r['p2end'] - r['p1'], 3)
    return rows


def medians(rows):
    """{(tool, extra, T, repo): row of the median-total run, with 'n' and 'all' (all totals) added}"""
    g = {}
    for r in rows:
        if 'total' in r: g.setdefault((r['tool'], r['extra'], r['T'], r['repo']), []).append(r)
    out = {}
    for k, v in g.items():
        v = sorted(v, key=lambda x: x['total'])
        m = dict(v[len(v) // 2]); m['n'] = len(v); m['all'] = [x['total'] for x in v]; m['total'] = statistics.median(m['all'])
        out[k] = m
    return out


if __name__ == '__main__':
    rows = parse(sys.argv[1])
    if '--median' in sys.argv:
        for (tool, extra, T, repo), m in medians(rows).items():
            print("%-12s %-38s T=%-3d %-10s n=%d median=%8.2f s  pass1=%s pass2=%s" %
                  (tool, extra, T, repo, m['n'], m['total'], m.get('p1', m.get('walk', '-')), m.get('p2', '-')))
    else:
        for r in rows:
            print("%-10s %-30s T=%-3d %-10s total=%8.2f p1=%s p2=%s load=%.1f" %
                  (r['tool'], r['extra'], r['T'], r['repo'], r.get('total', -1), r.get('p1', r.get('walk', '')), r.get('p2', ''), r['load']))
