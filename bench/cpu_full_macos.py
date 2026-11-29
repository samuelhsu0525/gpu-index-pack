#!/usr/bin/env python3
"""Prepare and run the CPU cases outside macos.sh, using the existing local builds."""

import argparse
import csv
import hashlib
import itertools
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import shutil
import statistics
import struct
import subprocess
import tempfile
import time

from parse_bench import medians, parse


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'work'
GIT = WORK / 'inst/dc/bin/git'
PACKS = {name: WORK / f'packs/{name}.pack' for name in ('git', 'linux', 'llvm')}
THREADS = 8
CONFIGS = {
    'dc': ('pidx', '--sha1=dc'),
    'plain': ('pidx', '--sha1=plain'),
    'level': ('pidx', '--sha1=dc', '--level'),
    'rs': ('pidx-rs', '--sha1=dc-rs'),
    'plain-level': ('pidx', '--sha1=plain', '--level'),
}


def command(args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def git(*args, **kwargs):
    return command([GIT, *args], **kwargs)


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def one_pack(repo):
    packs = list((repo / 'objects/pack').glob('*.pack'))
    if len(packs) != 1:
        raise RuntimeError(f'Expected a single complete pack in {repo}, got {len(packs)}')
    return packs[0]


def index_contains(path, oid):
    with path.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as index:
        if index[:8] != b'\xfftOc\0\0\0\2':
            raise RuntimeError(f'Unexpected index format: {path}')
        counts = struct.unpack_from('>256I', index, 8)
        lo = counts[oid[0] - 1] if oid[0] else 0
        hi = counts[oid[0]]
        while lo < hi:
            mid = (lo + hi) // 2
            key = index[1032 + mid * 20:1052 + mid * 20]
            if key == oid:
                return True
            if key < oid:
                lo = mid + 1
            else:
                hi = mid
    return False


def weak_pack(target, slots, scratch, log):
    repo = WORK / 'linux.git'
    oid = bytes.fromhex(git('-C', repo, 'rev-parse', 'HEAD', capture_output=True, text=True).stdout.strip())
    with tempfile.TemporaryDirectory(prefix='weak-', dir=scratch) as tmp:
        tmp = Path(tmp)
        args = [GIT, '-C', repo, 'pack-objects', '--all', '--revs', '--delta-base-offset',
                '--threads=4', f'--max-pack-size={206 * slots}m', tmp / 'slice']
        with log.open('a') as output, subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=output) as job:
            inspected = set()
            while True:
                status = job.poll()
                for idx in sorted(tmp.glob('slice-*.idx')):
                    if idx in inspected:
                        continue
                    pack = idx.with_suffix('.pack')
                    if not pack.is_file():
                        continue
                    inspected.add(idx)
                    if index_contains(idx, oid):
                        # Only the completed, standalone pack containing HEAD is used by setup.sh.
                        pack.rename(target)
                        idx.rename(target.with_suffix('.idx'))
                        if job.poll() is None:
                            job.terminate()
                            job.wait()
                        return
                if status is not None:
                    raise RuntimeError(f'No completed {slots}-thread pack containing HEAD (exit {status})')
                time.sleep(2)


def prepare(data, results):
    data.mkdir(exist_ok=True)
    log = results / 'prepare.log'
    with log.open('a') as output:
        for depth in (10, 50, 250):
            target = data / f'd{depth}.pack'
            if not target.exists():
                print(f'Preparing {target.name}', flush=True)
                with tempfile.TemporaryDirectory(prefix='depth-', dir=data) as source:
                    repo = Path(source) / 'repo.git'
                    git('clone', '--bare', WORK / 'git.git', repo, stdout=output, stderr=output)
                    git('-C', repo, '-c', 'pack.threads=4', 'repack', '-adfq', f'--depth={depth}',
                        '--window=250', stdout=output, stderr=output)
                    one_pack(repo).rename(target)

        target = data / 'big.pack'
        if not target.exists():
            print(f'Preparing {target.name}', flush=True)
            with tempfile.TemporaryDirectory(prefix='big-', dir=data) as source:
                source = Path(source)
                repo, blob_repo = source / 'repo.git', source / 'blobs'
                git('clone', '--bare', WORK / 'git.git', repo, stdout=output, stderr=output)
                git('init', '-q', blob_repo, stdout=output, stderr=output)
                archive = source / 'linux.tar'
                with archive.open('wb') as tar, subprocess.Popen(
                    [GIT, '-C', WORK / 'linux.git', 'archive', 'HEAD'], stdout=subprocess.PIPE, stderr=output,
                ) as job:
                    remaining = 1_600_000_000
                    while remaining and (chunk := job.stdout.read(min(8 << 20, remaining))):
                        tar.write(chunk)
                        remaining -= len(chunk)
                    job.stdout.close()
                    if remaining:
                        raise RuntimeError(f'Linux archive ended {remaining} bytes below the expected size')
                for i, (offset, size) in enumerate(((0, 1_000_000_000), (1_000_000_000, 600_000_000), (0, 300_000_000))):
                    with archive.open('rb') as tar, (blob_repo / f'big{i + 1}.tar').open('wb') as blob:
                        tar.seek(offset)
                        for remaining in range(size, 0, -(8 << 20)):
                            blob.write(tar.read(min(8 << 20, remaining)))
                git('-C', blob_repo, 'add', '.', stdout=output, stderr=output)
                git('-C', blob_repo, '-c', 'user.name=CPU Suite', '-c', 'user.email=cpu@example.invalid',
                    'commit', '-qm', 'big blobs', stdout=output, stderr=output)
                git('-C', blob_repo, 'push', '-q', repo, 'HEAD:refs/heads/bigblobs', stdout=output, stderr=output)
                git('-C', repo, '-c', 'pack.threads=4', 'repack', '-adq', stdout=output, stderr=output)
                one_pack(repo).rename(target)

        target = data / 'ref.pack'
        if not target.exists():
            print(f'Preparing {target.name}', flush=True)
            with tempfile.TemporaryDirectory(prefix='ref-', dir=data) as tmp:
                pending = Path(tmp) / target.name
                with pending.open('wb') as stream:
                    git('-C', WORK / 'git.git', 'pack-objects', '--revs', '--all', '--stdout', '--threads=4',
                        stdin=subprocess.DEVNULL, stdout=stream, stderr=output)
                pending.rename(target)

        if not (data / 'stitch.pack').exists():
            command(['python3', ROOT / 'bench/mkspecial.py', data], stdout=output, stderr=output)
        corrupt = data / 'corrupt'
        if not corrupt.exists():
            print('Preparing 8 damaged input fixtures', flush=True)
            with tempfile.TemporaryDirectory(prefix='corrupt-', dir=data) as tmp:
                tmp = Path(tmp)
                scanner, table = tmp / 'packscan', tmp / 'objects.bin'
                command(['clang', '-O2', '-DMAP_POPULATE=0', '-Wno-deprecated-declarations',
                         '-I/opt/homebrew/opt/openssl@3/include', ROOT / 'prototypes/packscan.c',
                         '-L/opt/homebrew/opt/openssl@3/lib', '-lz', '-lcrypto', '-o', scanner], stdout=output, stderr=output)
                command([scanner, PACKS['git'], table], stdout=output, stderr=output)
                command(['python3', ROOT / 'bench/mkcorrupt.py', PACKS['git'], table, tmp / 'corrupt'], stdout=output, stderr=output)
                (tmp / 'corrupt').rename(corrupt)

    for slots in (1, 2, 4, 8, 16):
        target = data / f'w{slots}.pack'
        if not target.exists():
            print(f'Preparing {target.name}', flush=True)
            weak_pack(target, slots, data, log)
    items = [*PACKS.values(), *sorted(data.rglob('*.pack'))]
    manifest = {p.stem: {'path': str(p), 'bytes': p.stat().st_size, 'sha256': checksum(p)} for p in items}
    (results / 'inputs.json').write_text(json.dumps(manifest, indent=2) + '\n')
    weak_workload(data, results, log)


def weak_workload(data, results, log):
    workloads = {}
    for slots in (1, 2, 4, 8, 16):
        pack = data / f'w{slots}.pack'
        idx = pack.with_suffix('.idx')
        with pack.open('rb') as stream:
            stream.seek(-20, os.SEEK_END)
            prefix = 'pack-' + stream.read(20).hex()
        with tempfile.TemporaryDirectory(prefix='weak-stats-', dir=data) as tmp, log.open('a') as output:
            repo = Path(tmp)
            git('init', '-q', '--bare', repo, stdout=output, stderr=output)
            pack_dir = repo / 'objects/pack'
            (pack_dir / f'{prefix}.pack').symlink_to(pack)
            (pack_dir / f'{prefix}.idx').symlink_to(idx)
            count, deltas, expanded = 0, 0, 0
            args = [GIT, '-C', repo, 'cat-file', '--batch-all-objects', '--unordered',
                    '--batch-check=%(objectsize) %(deltabase)']
            with subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=output) as process:
                for line in process.stdout:
                    size, base = line.split()
                    count += 1
                    if base != '0' * 40:
                        deltas += 1
                        expanded += int(size)
                if process.wait():
                    raise RuntimeError(f'Unable to count delta bytes in {pack}')
        workloads[pack.stem] = dict(pack_bytes=pack.stat().st_size, objects=count,
                                    deltas=deltas, reconstructed_delta_bytes=expanded)
    (results / 'weak-workload.json').write_text(json.dumps(workloads, indent=2) + '\n')


class Suite:
    def __init__(self, results, scratch, data, full_level):
        self.results, self.scratch, self.data, self.full_level = results, scratch, data, full_level
        self.log = results / 'cpu-extra.jsonl'
        self.raw = results / 'raw'
        self.raw.mkdir(exist_ok=True)
        self.rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        self.completed = {row['case']: row for row in self.rows if row['status'] == 'pass'}

    def save(self, row):
        self.rows.append(row)
        if row['status'] == 'pass':
            self.completed[row['case']] = row
        with self.log.open('a') as stream:
            stream.write(json.dumps(row) + '\n')
        print(f"{row['case']}: {row['status']} {row.get('wall_s', '')}", flush=True)

    def run(self, group, pack, config, threads=THREADS, rep=1, expected=0, ref=None, output=None, warm=False, cpt=None):
        case = f'{group}-{pack.stem}-{config}-t{threads}-r{rep}' + (f'-cpt{cpt}' if cpt else '')
        idx = output or self.scratch / 'candidate.idx'
        rev = idx.with_suffix('.rev')
        if case in self.completed and (output is None or (idx.exists() and rev.exists())):
            return
        idx.unlink(missing_ok=True)
        rev.unlink(missing_ok=True)
        if warm:
            with pack.open('rb') as stream:
                while stream.read(8 << 20):
                    pass
        if config in CONFIGS:
            binary, *options = CONFIGS[config]
            if cpt or pack.name == 'stitch.pack':
                options += ['--cpt', str(cpt or 1)]
            args = [ROOT / 'build' / binary, '-t', str(threads), *options, '-o', idx, '--rev', rev, pack]
        else:
            git_path = WORK / f'inst/{config.removeprefix("git-")}/bin/git'
            args = [git_path, 'index-pack', f'--threads={threads}', '--rev-index', '-o', idx, pack]
        args = list(map(str, args))
        raw = self.raw / f'{case}.log'
        print(f'Running {case}', flush=True)
        start = time.monotonic()
        with raw.open('w') as stream:
            stream.write(shlex.join(args) + '\n')
            stream.flush()
            process = subprocess.Popen(args, cwd=self.scratch, stdout=stream, stderr=subprocess.STDOUT)
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
        elapsed = time.monotonic() - start
        rc = process.returncode
        passed = rc == expected
        if expected:
            passed &= not idx.exists() and not rev.exists()
        else:
            passed &= idx.is_file() and rev.is_file()
        if ref and passed:
            passed = all(checksum(idx.with_suffix(ext)) == checksum(ref.with_suffix(ext)) for ext in ('.idx', '.rev'))
        row = dict(case=case, group=group, pack=pack.stem, pack_bytes=pack.stat().st_size, method=config,
                   threads=threads, rep=rep, cpt=cpt, exit=rc, wall_s=round(elapsed, 6), rss_bytes=usage.ru_maxrss,
                   status='pass' if passed else 'fail', log=str(raw.relative_to(self.results)))
        data = raw.read_text()
        for key in ('map', 'walk', 'stitch', 'tree', 'resolve', 'packsum', 'wait', 'sort', 'write', 'total'):
            value = re.search(rf'\b{key} ([\d.]+)', data)
            if value:
                row[f'{key}_s'] = float(value[1])
        for key in ('objects', 'deltas', 'probes', 'fixups'):
            value = re.search(rf'\b{key}=(\d+)', data)
            if value:
                row[key] = int(value[1])
        self.save(row)

    def skip(self, group, pack, mode):
        case = f'{group}-{pack.stem}-{mode}-memory'
        if any(row['case'] == case for row in self.rows):
            return
        self.save(dict(case=case, group=group, pack=pack.stem, method=mode, status='skipped',
                       reason='Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.'))

    def correctness(self):
        prior_status = json.loads((WORK / 'setup_macos_status.json').read_text())
        inputs = json.loads((self.results / 'inputs.json').read_text())
        reuse = prior_status['stages'].get('verify', {}).get('status') == 'passed'
        prior_dir = WORK / 'out/macos-verify'
        for pack in itertools.chain(PACKS.values(), (self.data / f'{name}.pack' for name in
                                       ('d10', 'd50', 'd250', 'big', 'ref', 'w1', 'w2', 'w4', 'w8', 'w16', 'dup', 'stitch'))):
            ref = self.scratch / f'reference-{pack.stem}.idx'
            prior_ref = prior_dir / f'{pack.stem}-dc.idx'
            expected = prior_status.get('datasets', {}).get(pack.stem, {}).get('sha256')
            prior_pack = prior_dir / pack.name
            if pack.stem in ('dup', 'stitch') and prior_pack.is_file():
                expected = checksum(prior_pack)
            if reuse and expected == inputs[pack.stem]['sha256'] and prior_ref.is_file() and prior_ref.with_suffix('.rev').is_file():
                ref = prior_ref
                print(f'Reusing verified Git reference for {pack.name}', flush=True)
            else:
                self.run('reference', pack, 'git-dc', output=ref)
            for mode in ('dc', 'plain', 'level', 'rs'):
                if mode == 'level' and pack.stem in ('linux', 'llvm', 'w16') and not self.full_level:
                    self.skip('correctness', pack, mode)
                    continue
                self.run('correctness', pack, mode, threads=2 if pack.stem == 'stitch' else THREADS, ref=ref)
        for pack, mode in itertools.product(sorted((self.data / 'corrupt').glob('*.pack')), ('dc', 'plain', 'level', 'rs')):
            self.run('corruption', pack, mode, expected=128)

    def scaling(self):
        for repo, config in (('linux', 'dc'), ('llvm', 'rs'), ('linux', 'git-dc')):
            for threads in (1, 2, 4, 8):
                self.run('strong', PACKS[repo], config, threads=threads, warm=True)
        for rep, threads, config in itertools.product((1, 2, 3), (1, 2, 4, 8), ('dc', 'rs')):
            self.run('weak', self.data / f'w{threads}.pack', config, threads=threads, rep=rep, warm=True)

    def ablation(self):
        for cfg in ('git-dc', 'git-ossl'):
            self.run('hash-baseline', PACKS['git'], cfg, threads=1, warm=True)
        for cpt in (1, 4, 16, 64):
            self.run('chunks', PACKS['linux'], 'dc', cpt=cpt, warm=True)
        for cfg in ('dc', 'plain', 'level', 'plain-level'):
            self.run('schedule', self.data / 'w8.pack', cfg, warm=True)
            if self.full_level or cfg in ('dc', 'plain'):
                self.run('schedule', PACKS['linux'], cfg, warm=True)
            else:
                self.skip('schedule', PACKS['linux'], cfg)
        for name in ('d10', 'd50', 'd250', 'big', 'ref'):
            modes = {'big': ('git-dc', 'dc', 'rs'), 'ref': ('git-dc', 'dc')}.get(name, ('git-dc', 'rs'))
            for cfg in modes:
                self.run('sensitivity', self.data / f'{name}.pack', cfg, warm=True)

    def summarize(self):
        with (self.results / 'cpu-extra.csv').open('w') as stream:
            fields = sorted(set().union(*(row.keys() for row in self.rows)))
            table = csv.DictWriter(stream, fields)
            table.writeheader()
            table.writerows(self.rows)
        groups = {}
        for row in self.rows:
            if row['status'] == 'pass' and row['group'] not in ('reference', 'correctness', 'corruption'):
                key = (row['group'], row['pack'], row['method'], row['threads'], row['cpt'] or '—')
                groups.setdefault(key, {})[row['rep']] = row
        lines = ['# CPU 補充實驗', '', '| 階段 | 測資 | 方法 | Threads | Chunks/thread | N | Wall s 中位數 | 峰值 RSS GiB 中位數 |',
                 '|---|---|---|---:|---:|---:|---:|---:|']
        for key, runs in groups.items():
            n = len(runs)
            wall = statistics.median(r['wall_s'] for r in runs.values())
            rss = statistics.median(r['rss_bytes'] for r in runs.values()) / (1 << 30)
            lines.append('| ' + ' | '.join(map(str, key)) + f' | {n} | {wall:.3f} | {rss:.3f} |')
        lines += ['', '## Strong scaling', '', '| 測資 | 方法 | Threads | 加速比 | 平行效率 |', '|---|---|---:|---:|---:|']
        for (stage, pack, mode, threads, chunks), runs in groups.items():
            baseline = groups.get((stage, pack, mode, 1, chunks))
            if stage == 'strong' and baseline:
                speedup = statistics.median(r['wall_s'] for r in baseline.values()) / statistics.median(r['wall_s'] for r in runs.values())
                lines.append(f'| {pack} | {mode} | {threads} | {speedup:.2f}× | {speedup / threads:.1%} |')
        workload_file = self.results / 'weak-workload.json'
        if workload_file.is_file():
            workload = json.loads(workload_file.read_text())
            lines += ['', '## Weak scaling', '', '| 測資 | 方法 | Threads | Pass 1 walk s | Delta 還原 GB/s/thread |',
                      '|---|---|---:|---:|---:|']
            for (stage, pack, mode, threads, _), runs in groups.items():
                if stage != 'weak':
                    continue
                walk = statistics.median(r['walk_s'] for r in runs.values())
                resolve = statistics.median(r['resolve_s'] for r in runs.values())
                restored = workload[pack]['reconstructed_delta_bytes']
                throughput = f'{restored / 1e9 / resolve / threads:.3f}' if resolve and restored else '—'
                lines.append(f'| {pack} | {mode} | {threads} | {walk:.3f} | {throughput} |')
        lines += ['', '## 未通過或未執行', '']
        lines += [f"- `{r['case']}`: {r.get('reason', r['status'])}" for r in self.rows
                  if r['status'] != 'pass' and r['case'] not in self.completed]
        (self.results / 'cpu-extra.md').write_text('\n'.join(lines) + '\n')

    def summarize_macos(self):
        source = self.results / 'macos.log'
        if not source.is_file():
            return
        sections = dict(compare=[], strong=[])
        current = None
        for line in source.read_text().splitlines(keepends=True):
            if line.startswith('#### '):
                current = sections.get(line.strip().removeprefix('#### '))
            elif current is not None:
                current.append(line)
        for name, lines in sections.items():
            raw = self.results / f'macos-{name}.log'
            raw.write_text(''.join(lines))
            rows = parse(raw)
            grouped = medians(rows)
            with (self.results / f'macos-{name}.csv').open('w') as stream:
                fields = ('tool', 'extra', 'T', 'repo', 'n', 'total', 'p1', 'walk', 'p2', 'load', 'all')
                table = csv.DictWriter(stream, fields, extrasaction='ignore')
                table.writeheader()
                table.writerows(grouped.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', type=Path)
    parser.add_argument('stage', choices=('prepare', 'correctness', 'scaling', 'ablation', 'summary', 'all'), default='all', nargs='?')
    parser.add_argument('--full-level', action='store_true', help='Include full-pack level cases on a machine with sufficient memory')
    args = parser.parse_args()
    results = args.results.resolve()
    if not results.is_dir():
        parser.error('results directory must already exist')
    heavy = WORK / 'cpu-runs' / results.name
    data, scratch = heavy / 'data', heavy / 'scratch'
    scratch.mkdir(parents=True, exist_ok=True)
    os.environ.update(GIT_CEILING_DIRECTORIES=str(ROOT), LC_ALL='C')
    suite = Suite(results, scratch, data, args.full_level)
    suite.summarize_macos()
    if args.stage == 'summary':
        suite.summarize()
        return
    if args.stage in ('all', 'prepare'):
        prepare(data, results)
    if args.stage == 'prepare':
        return
    try:
        for stage in ('correctness', 'scaling', 'ablation') if args.stage == 'all' else (args.stage,):
            getattr(suite, stage)()
    finally:
        suite.summarize()
        suite.summarize_macos()
    if any(row['status'] == 'fail' and row['case'] not in suite.completed for row in suite.rows):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
