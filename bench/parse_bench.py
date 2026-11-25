#!/usr/bin/env python3
import re,sys,statistics as S
# Summarize benchmark logs (output of compare.sh / scaling.sh / ablation.sh).
#   parse_bench.py LOG            one line per run
#   parse_bench.py LOG --median   one line per configuration, median of the repetitions
rows=[]; cur=None
for line in open(sys.argv[1]):
    m=re.match(r'## (\S+) (\S+) T=(\d+) (\S+)(.*?) load=([\d.]+)',line) or re.match(r'## (gix) T=(\d+) (\S+)()() load=([\d.]+)',line)
    if line.startswith('## '):
        m=re.match(r'## git (\S+) T=(\d+) (\S+) load=([\d.]+)',line)
        if m: cur=dict(tool='git-'+m[1],T=int(m[2]),repo=m[3],extra='',load=float(m[4])); rows.append(cur); continue
        m=re.match(r'## gix T=(\d+) (\S+) load=([\d.]+)',line)
        if m: cur=dict(tool='gix',T=int(m[1]),repo=m[2],extra='',load=float(m[3])); rows.append(cur); continue
        m=re.match(r'## (pidx\S*) T=(\d+) (\S+) (.*?) load=([\d.]+)',line)
        if m: cur=dict(tool=m[1],T=int(m[2]),repo=m[3],extra=m[4].strip(),load=float(m[5])); rows.append(cur); continue
    if cur is None: continue
    m=re.search(r'TOTAL ([\d.]+) s',line)
    if m: cur['total']=float(m[1])
    m=re.search(r'([\d.]+) (Indexing|Receiving) objects: 100%',line)
    if m: cur['p1']=float(m[1])
    m=re.search(r'([\d.]+) Resolving deltas: 100%',line)
    if m: cur['p2end']=float(m[1])
    m=re.search(r'pass1 walk ([\d.]+) .*?chunk max ([\d.]+), sum ([\d.]+)\) stitch ([\d.]+) \| tree ([\d.]+) resolve ([\d.]+) \| packsum ([\d.]+) \(wait ([\d.]+)\) \| sort ([\d.]+) write ([\d.]+) \| total ([\d.]+)',line)
    if m:
        v=list(map(float,m.groups())); cur.update(walk=v[0],cmax=v[1],csum=v[2],stitch=v[3],tree=v[4],p2=v[5],packsum=v[6],wait=v[7],sort=v[8],write=v[9],total=v[10])
    m=re.search(r'map ([\d.]+)',line)
    if m and 'pidx' in cur['tool']: cur['map']=float(m[1])
    m=re.search(r'gpu: .*prep ([\d.]+) h2d ([\d.]+).*gpu ([\d.]+) \[inflate ([\d.]+) apply ([\d.]+) sha ([\d.]+)\] out ([\d.]+).*cpu sha1dc ([\d.]+)',line)
    if m: v=list(map(float,m.groups())); cur.update(gprep=v[0],gh2d=v[1],ggpu=v[2],ginf=v[3],gapp=v[4],gsha=v[5],gout=v[6],gcpu=v[7])
    m=re.search(r'probes=(\d+) fixups=(\d+)',line)
    if m: cur['probes']=int(m[1]); cur['fixups']=int(m[2])
for r in rows:
    if 'p2end' in r: r['p2']=round(r['p2end']-r['p1'],2)
def show(f=lambda r:True):
    for r in rows:
        if f(r): print("%-9s %-14s T=%-2d %-6s total=%7.2f p1=%s p2=%s load=%.1f %s"%(r['tool'],r['extra'],r['T'],r['repo'],r.get('total',-1),r.get('p1',r.get('walk','')),r.get('p2',''),r['load'],
              ' '.join('%s=%s'%(k,r[k]) for k in ('stitch','packsum','sort','write','cmax','csum','ginf','gapp','gsha','gcpu','gout','fixups') if k in r)))
def median_table():
    import collections
    g = collections.OrderedDict()
    for r in rows: g.setdefault((r['tool'], r['extra'], r['T'], r['repo']), []).append(r)
    for (tool, extra, T, repo), v in g.items():
        t = [x['total'] for x in v if 'total' in x]
        if not t: continue
        m = sorted(v, key=lambda x: x.get('total', 0))[len(v) // 2]
        print("%-12s %-36s T=%-3d %-10s n=%d median=%8.2f s  pass1=%s pass2=%s" % (tool, extra, T, repo, len(t), S.median(t), m.get('p1', m.get('walk', '-')), m.get('p2', '-')))

if __name__ == '__main__':
    median_table() if '--median' in sys.argv else show()
