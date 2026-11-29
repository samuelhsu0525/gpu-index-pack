"""Draw benchmark figures from independently collected platform result directories."""

import csv
from itertools import groupby
import json
import math
from pathlib import Path
import re
import statistics

import matplotlib.pyplot as plt

from parse_bench import parse


METHODS = {
    'git-dc': 'Git 2.56.1', 'git-chacon': 'Git Chacon', 'git-dscho': 'Git Schindelin',
    'git-ossl': 'Git OpenSSL (plain)', 'gix': 'gitoxide', 'dc': 'pidx CPU C',
    'rs': 'pidx CPU Rust', 'plain': 'pidx CPU plain', 'level': 'pidx CPU C (level)',
    'plain-level': 'pidx CPU plain (level)',
}
CPU_METHODS = {'dc': 'C', 'dc-rs': 'Rust', 'plain': 'plain'}
METHOD_COLORS = dict(zip(METHODS.values(), ('#777777', '#cc6677', '#aa4499', '#997700', '#228833',
                                          '#4477aa', '#ee7733', '#66ccee', '#332288', '#999933')))
METHOD_COLORS.update({'pidx GPU C': '#882255', 'pidx GPU Rust': '#117733', 'pidx GPU plain': '#44aa99',
                      'pidx CPU fallback C': '#556b9d', 'pidx CPU fallback Rust': '#b95610',
                      'pidx CPU fallback plain': '#4597ab', 'pidx GPU C (CPU sha1dc)': '#785b77'})
DATASETS = {'git': 'git/git', 'linux': 'Linux', 'llvm': 'LLVM'}
ABLATIONS = {
    'pass-1 chunks per thread': 'chunks', 'CPU pass 2: tasks vs levels': 'schedule',
    'delta depth': 'depth', 'large blobs': 'big', 'REF_DELTA': 'ref',
    'block-per-delta threshold (KB)': 'gpu_block', 'CPU hand-off for sha1dc (MB)': 'gpu_handoff',
    'where sha1dc runs': 'gpu_sha1dc', 'GPU memory budget / split': 'gpu_budget',
    'staging and ordering': 'gpu_staging',
}


def method_name(tool, options, mode):
    if tool in METHODS:
        return METHODS[tool]
    if not tool.startswith('pidx'):
        return tool
    sha = next((p.split('=', 1)[1] for p in options.split() if p.startswith('--sha1=')), 'dc')
    variant = CPU_METHODS.get(sha, sha)
    if '--gpu' in options.split():
        route = {'tree': 'CPU fallback', 'level': 'CPU fallback', 'gpu': 'GPU'}.get(mode, 'GPU requested')
        return f'pidx {route} {variant}' + (' (CPU sha1dc)' if '--cpudc' in options else '')
    level = mode == 'level' or (not mode and '--level' in options.split())
    return f'pidx CPU {variant}' + (' (level)' if level else '')


def fingerprints(directory):
    path = directory / 'inputs.json'
    if path.is_file():
        return {key: value.get('sha256', '') for key, value in json.loads(path.read_text()).items()}
    path = directory / 'packs.sha256'
    if path.is_file():
        return {Path(path).stem: digest for digest, path in (line.split(maxsplit=1) for line in path.read_text().splitlines())}
    return {}


def read_run(label, directory):
    hashes = fingerprints(directory)
    rows = []

    def add(group, repo, method, threads, total, **details):
        repo = re.sub(r'^weak(?=\d+$)', 'w', repo)
        rows.append(dict(platform=label, group=group, repo=repo, method=method, threads=int(threads),
                         total=float(total), sha256=hashes.get(repo, ''), **details))

    for kind, candidates in {
        'compare': ('compare.log', 'macos-compare.log', 'macos.log', 'macos-compare.csv'),
        'scaling': ('scaling.log', 'macos-strong.log', 'macos.log', 'macos-strong.csv'),
        'ablation': ('ablation.log',),
    }.items():
        path = next((directory / f for f in candidates if (directory / f).is_file()), None)
        if path is None:
            continue
        if path.suffix == '.csv':
            with path.open(newline='') as stream:
                records = list(csv.DictReader(stream))
        else:
            records = parse(path)
        legacy_repos = {}
        if kind == 'ablation':
            pairs = {}
            for row in records:
                if ABLATIONS.get(row.get('section')) in ('gpu_block', 'gpu_handoff') and 'input_repo' not in row:
                    key = (row['section'], row['repo'], row['tool'], row['T'], row['extra'])
                    pairs.setdefault(key, []).append(row)
            for pair in pairs.values():
                if len(pair) == 2 and all(row.get('total') for row in pair):
                    # The original ablation.sh always ran these two packs in Linux, LLVM order.
                    legacy_repos.update(zip(map(id, pair), ('linux', 'llvm')))
        for row in records:
            if not row.get('total'):
                continue
            section, tag = row.get('section', ''), row['repo']
            if kind == 'compare':
                if section not in ('', 'compare'):
                    continue
                group = kind
            elif kind == 'scaling':
                if section not in ('', 'strong', 'weak'):
                    continue
                group = section or ('weak' if tag.startswith('weak') else 'strong')
            else:
                group = ABLATIONS.get(section)
                if not group:
                    continue
            repo = row.get('input_repo', legacy_repos.get(id(row), tag))
            if group in ('gpu_block', 'gpu_handoff') and repo == tag:
                # A missing member of a legacy pair makes its identity ambiguous.
                continue
            if group in ('gpu_budget', 'gpu_staging', 'gpu_sha1dc'):
                repo = 'linux'
            method = method_name(row['tool'], row['extra'], row.get('mode'))
            add(group, repo, method, row['T'], row['total'], source=path.name,
                tag=tag, walk=row.get('walk') or row.get('p1'), resolve=row.get('p2'), rss=row.get('rss_bytes'),
                options=row['extra'], n=int(row.get('n') or 1))

    path = directory / 'cpu-extra.csv'
    if path.is_file():
        coverage = {(r['group'], r['repo'], r['method'], r['threads']) for r in rows}
        with path.open(newline='') as stream:
            for row in csv.DictReader(stream):
                group, repo = row['group'], row['pack']
                if row['status'] != 'pass' or group not in ('strong', 'weak', 'chunks', 'schedule', 'sensitivity'):
                    continue
                if group == 'sensitivity':
                    group = 'depth' if re.fullmatch(r'd\d+', repo) else repo
                method = method_name(row['method'], '', '')
                if (group, repo, method, int(row['threads'])) in coverage:
                    continue
                add(group, repo, method, row['threads'], row['wall_s'], source=path.name, tag=repo,
                    walk=row.get('walk_s'), resolve=row.get('resolve_s'), rss=row.get('rss_bytes'),
                    options=f"--cpt {row['cpt']}" if row.get('cpt') else '', n=1)

    workload_path = directory / 'weak-workload.json'
    workload = json.loads(workload_path.read_text()) if workload_path.is_file() else {}
    microbench = directory / 'sha1dc_test.log'
    if microbench.is_file():
        for size, rate in re.findall(r'^throughput (\d+) B .*?=\s*([\d.]+) GB/s', microbench.read_text(), re.M):
            add('gpu_sha1dc_throughput', size, 'GPU sha1dc', 0, rate, source=microbench.name,
                tag='', walk=None, resolve=None, rss=None, options='', n=1)
    for row in rows:
        for field in ('walk', 'resolve', 'rss'):
            row[field] = float(row[field]) if row[field] not in ('', None) else None
        row['delta_bytes'] = workload.get(row['repo'], {}).get('reconstructed_delta_bytes') if row['group'] == 'weak' else None
    return rows


def aggregate(rows):
    def key(row):
        return tuple(row[k] for k in ('platform', 'group', 'repo', 'method', 'threads', 'tag', 'options'))

    for _, samples in groupby(sorted(rows, key=key), key=key):
        samples = list(samples)
        row = dict(samples[0])
        for field in ('total', 'walk', 'resolve', 'rss'):
            values = [sample[field] for sample in samples if sample[field] is not None]
            row[field] = statistics.median(values) if values else None
        row['n'] = sum(sample['n'] for sample in samples)
        yield row


def grid(keys, title, draw, target, shared_legend=False):
    if not keys:
        return
    columns = min(3, len(keys))
    height = math.ceil(len(keys) / columns) * 3.2 + (0.8 if shared_legend else 0)
    fig, axes = plt.subplots(math.ceil(len(keys) / columns), columns, squeeze=False,
                             figsize=(columns * 4.0, height), layout='constrained')
    for ax, key in zip(axes.flat, keys):
        draw(ax, key)
    for ax in list(axes.flat)[len(keys):]:
        ax.set_visible(False)
    if shared_legend:
        handles = {}
        for ax in axes.flat:
            artists, labels = ax.get_legend_handles_labels()
            handles.update(zip(labels, artists))
        if handles:
            fig.legend(handles.values(), handles.keys(), loc='outside lower center', ncol=min(5, len(handles)))
    fig.suptitle(title)
    for extension in ('png', 'pdf'):
        fig.savefig(target.with_suffix(f'.{extension}'), dpi=180)
    plt.close(fig)


def lines(ax, rows, series, x, y, xlabel, ylabel):
    for i, label in enumerate(dict.fromkeys(series(r) for r in rows)):
        samples = sorted(((x(r), y(r)) for r in rows if series(r) == label and y(r) is not None), key=lambda pair: pair[0])
        if samples:
            xs, ys = zip(*samples)
            ax.plot(xs, ys, marker=('o', 's', '^', 'D')[i % 4], color=METHOD_COLORS.get(label), label=label)
    ax.set(xlabel=xlabel, ylabel=ylabel)
    if ax.lines:
        ax.legend(loc='best')


def draw_results(runs, out, compare_threads=None):
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    labels = []
    for spec in runs:
        label, sep, directory = spec.partition('=')
        if not sep or not label.strip() or not directory or label in labels:
            raise ValueError(f'Expected a unique LABEL=DIRECTORY: {spec}')
        path = Path(directory).expanduser()
        loaded = read_run(label, path)
        if not loaded:
            raise ValueError(f'{label}: no completed benchmark measurements in {path}')
        labels.append(label)
        rows.extend(loaded)
    rows = list(aggregate(rows))
    if compare_threads is not None:
        rows = [r for r in rows if r['group'] != 'compare' or r['threads'] == compare_threads]
    else:
        # Legacy compare.log appends one-thread Git cost probes without other methods.
        primary = {(r['platform'], r['repo'], r['threads']) for r in rows if r['group'] == 'compare'
                   and r['method'] not in (METHODS['git-dc'], METHODS['git-ossl'])}
        primary_inputs = {(label, repo) for label, repo, _ in primary}
        rows = [r for r in rows if r['group'] != 'compare' or r['threads'] != 1
                or (r['platform'], r['repo']) not in primary_inputs or (r['platform'], r['repo'], 1) in primary]

    baseline = {(r['platform'], r['group'], r['repo'], r['threads']): r['total'] for r in rows
                if r['group'] == 'compare' and r['method'] == METHODS['git-dc']}
    one_thread = {(r['platform'], r['repo'], r['method']): r['total'] for r in rows if r['group'] == 'strong' and r['threads'] == 1}
    for row in rows:
        label, group, repo, method, threads = (row[k] for k in ('platform', 'group', 'repo', 'method', 'threads'))
        reference = (baseline.get((label, group, repo, threads)) if group == 'compare' else
                     one_thread.get((label, repo, method)) if group == 'strong' else None)
        row['speedup'] = reference / row['total'] if reference and row['total'] else None
        delta_bytes, resolve = row['delta_bytes'], row['resolve']
        row['delta_gbs_per_thread'] = delta_bytes / (1e9 * resolve * threads) if delta_bytes and resolve and threads else None
    if not rows:
        raise ValueError('No measurements match the filters')
    with (out / 'platform_data.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    compare = [r for r in rows if r['group'] == 'compare']
    for metric, subtitle in (('total', 'Median index time (s)'), ('speedup', 'Speedup vs local Git 2.56.1')):
        methods = list(dict.fromkeys(r['method'] for r in compare if r[metric] is not None))

        def bars(ax, repo):
            subset = [r for r in compare if r['repo'] == repo and r[metric] is not None]
            keys = [(label, t) for label in labels for t in sorted({r['threads'] for r in subset if r['platform'] == label})]
            width = 0.82 / max(1, len(methods))
            for i, method in enumerate(methods):
                values = {(r['platform'], r['threads']): r[metric] for r in subset if r['method'] == method}
                pts = [(j + (i - (len(methods)-1) / 2) * width, values[k]) for j, k in enumerate(keys) if k in values]
                if pts:
                    ax.bar(*zip(*pts), width=width, color=METHOD_COLORS.get(method), label=method)
            ax.set_xticks(range(len(keys)), [f'{name}\n{t}T' for name, t in keys], rotation=32, ha='right')
            hashes = {r['sha256'] for r in subset}
            identity = ''
            if len({r['platform'] for r in subset}) > 1:
                identity = ' · mixed packs' if len(hashes - {''}) > 1 else ' · pack identity incomplete' if '' in hashes else ' · same pack'
            ax.set(title=DATASETS.get(repo, repo) + identity, ylabel=subtitle)
            if metric == 'speedup':
                ax.axhline(1, color='#777777', linewidth=0.8)
        repos = sorted({r['repo'] for r in compare if r[metric] is not None})
        grid(repos, f'{subtitle} · pack checksums in platform_data.csv', bars, out / f'fig_platform_{metric}', shared_legend=True)

    for group, metric, subtitle in (
        ('strong', 'speedup', 'Strong scaling speedup vs 1 thread'), ('strong', 'total', 'Strong scaling time (s)'),
        ('weak', 'walk', 'Weak scaling pass 1 (s)'), ('weak', 'delta_gbs_per_thread', 'Weak scaling delta GB/s/thread'),
        ('chunks', 'walk', 'Pass 1 by chunks/thread (s)'), ('schedule', 'total', 'CPU scheduling time (s)'),
        ('schedule', 'rss', 'CPU scheduling peak RSS (GiB)'), ('depth', 'total', 'Delta depth sensitivity (s)'),
        ('big', 'total', 'Large blob indexing (s)'), ('ref', 'total', 'REF_DELTA indexing (s)'),
        *((k, 'total', k.replace('_', ' ') + ' (s)') for k in ('gpu_block', 'gpu_handoff', 'gpu_sha1dc', 'gpu_budget', 'gpu_staging')),
        ('gpu_sha1dc_throughput', 'total', 'GPU sha1dc throughput (GB/s)'),
    ):
        subset = [r for r in rows if r['group'] == group and r[metric] is not None]
        keys = [(label, repo) for label in labels for repo in sorted({r['repo'] for r in subset if r['platform'] == label})]
        if group in ('weak', 'depth', 'gpu_sha1dc_throughput'):
            keys = [(label, '') for label in labels if any(r['platform'] == label for r in subset)]

        def panel(ax, key):
            label, repo = key
            data = [r for r in subset if r['platform'] == label and (not repo or r['repo'] == repo)]
            xlabel, x = 'Threads', lambda r: r['threads']
            series = lambda r: r['method']
            if group == 'depth':
                xlabel, x = 'Delta depth', lambda r: int(r['repo'][1:])
            elif group == 'chunks':
                xlabel, x = 'Chunks/thread', lambda r: int(r['options'].split()[-1])
            elif group in ('gpu_block', 'gpu_handoff'):
                xlabel, x = ('Threshold (KiB)' if group == 'gpu_block' else 'Threshold (MiB)'), lambda r: int(re.search(r'\d+', r['tag'])[0])
                ax.set_xscale('log')
            elif group in ('gpu_budget', 'gpu_staging', 'gpu_sha1dc'):
                xlabel, x = 'Setting', lambda r: r['tag'] if r['tag'] != r['repo'] else r['options']
            elif group == 'gpu_sha1dc_throughput':
                xlabel, x = 'Buffer size (bytes)', lambda r: int(r['repo'])
                ax.set_xscale('log', base=2)
            if group in ('depth', 'chunks', 'schedule', 'big', 'ref', 'gpu_block', 'gpu_handoff', 'gpu_budget', 'gpu_staging', 'gpu_sha1dc'):
                series = lambda r: f"{r['method']} · {r['threads']}T"
            y = (lambda r: r[metric] / 2**30) if metric == 'rss' else (lambda r: r[metric])
            lines(ax, data, series, x, y, xlabel, subtitle)
            ax.set_title(f'{label} · {DATASETS.get(repo, repo)}' if repo else label)
        grid(keys, subtitle, panel, out / f'fig_platform_{group}_{metric}')
