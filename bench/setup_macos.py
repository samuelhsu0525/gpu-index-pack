#!/usr/bin/env python3
"""Prepare the three CPU prerequisites on Apple silicon; all installs stay in WORK.

No sudo, Homebrew changes, shell-profile changes, GPU setup, or benchmark timings.
Run with ordinary network access: python3 bench/setup_macos.py
Individual/resumable stages: check, toolchain, baselines, pidx, datasets, verify.
"""
import argparse
import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = {
    'dc': ('https://github.com/git/git.git', 'refs/tags/v2.56.1'),
    'chacon': ('https://github.com/maschwenk/git.git', '5cd339ea00273845babdb5253920f8fa49245a1e'),
    'dscho': ('https://github.com/gitgitgadget/git.git', 'aac6a83a8ebd91f33cbe2074245b6d45cb264105'),
    'gitoxide': ('https://github.com/GitoxideLabs/gitoxide.git', '55b8042cb50039bb78609ed8c3ab4952b6336980'),
}
REPOS = {'git': 'git/git', 'linux': 'torvalds/linux', 'llvm': 'llvm/llvm-project'}
STAGES = ['check', 'toolchain', 'baselines', 'pidx', 'datasets', 'verify']


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(8 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('stage', nargs='?', default='all', choices=['all'] + STAGES)
    ap.add_argument('--work', type=Path, default=Path(os.environ.get('WORK', ROOT / 'work')))
    ap.add_argument('--jobs', type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument('--rust-toolchain', default='stable')
    args = ap.parse_args()
    if args.jobs < 1:
        ap.error('--jobs must be positive')
    work = args.work.resolve()
    for d in ['logs', 'src', 'inst', 'packs', 'out', 'tools']:
        (work / d).mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(CARGO_HOME=str(work / 'tools/cargo'), RUSTUP_HOME=str(work / 'tools/rustup'))
    env['PATH'] = str(work / 'tools/cargo/bin') + os.pathsep + env['PATH']
    env['CARGO_BUILD_JOBS'] = str(args.jobs)
    env['RUSTUP_TOOLCHAIN'] = args.rust_toolchain
    openssl = Path('/opt/homebrew/opt/openssl@3')
    omp = Path('/opt/homebrew/opt/libomp')
    report_path = work / 'setup_macos_status.json'
    report = json.loads(report_path.read_text()) if report_path.exists() else {'stages': {}}
    report.update(work=str(work), platform=platform.platform(), pins=PINS)
    session = time.strftime('%Y%m%dT%H%M%S')
    log = (work / 'logs' / f'setup-macos-{session}.log').open('a', buffering=1)

    def note(s):
        print(s, flush=True)
        log.write(s + '\n')

    def run(cmd, cwd=ROOT, capture=False, expected=0):
        cmd = list(map(str, cmd))
        note('$ ' + shlex.join(cmd))
        if capture:
            p = subprocess.run(cmd, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=log)
            log.write(p.stdout)
        else:
            p = subprocess.run(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        if p.returncode != expected:
            raise RuntimeError(f'exit {p.returncode}, expected {expected}: {shlex.join(cmd)}; see {log.name}')
        return p.stdout.strip() if capture else None

    def checkout(name):
        url, ref = PINS[name]
        d = work / 'src' / name
        if not d.exists():
            run(['git', 'init', d])
        if not (d / '.setup-source.json').exists():
            fetchref = ref + ':' + ref if ref.startswith('refs/tags/') else ref
            run(['git', '-C', d, 'fetch', '--depth=1', url, fetchref])
            # Dedicated setup checkout only; never resets a user's existing checkout.
            if (d / 'Makefile').exists() or (d / 'Cargo.toml').exists():
                raise RuntimeError(f'{d} has existing sources without a setup marker; choose another --work')
            run(['git', '-C', d, 'checkout', '--detach', 'FETCH_HEAD'])
            head = run(['git', '-C', d, 'rev-parse', 'HEAD'], capture=True)
            (d / '.setup-source.json').write_text(json.dumps({'ref': ref, 'sha': head}))
        source = json.loads((d / '.setup-source.json').read_text())
        if source['ref'] != ref or run(['git', '-C', d, 'rev-parse', 'HEAD'], capture=True) != source['sha']:
            raise RuntimeError(f'Source revision changed: {d}')
        report.setdefault('source_commits', {})[name] = source['sha']
        return d

    def make_flags():
        return ['CC=clang', 'CFLAGS=-O3 -mcpu=native',
                f'OMPFLAGS=-Xpreprocessor -fopenmp -I{omp}/include',
                f'OMPLIBS=-L{omp}/lib -lomp', f'CPPFLAGS=-I{openssl}/include',
                f'LDFLAGS=-L{openssl}/lib', 'RSLIBS=-ldl -lm -liconv']

    def check():
        if platform.system() != 'Darwin' or platform.machine() != 'arm64':
            raise RuntimeError('This setup targets macOS arm64.')
        for command in ['git', 'curl', 'clang', 'make', 'python3']:
            if not shutil.which(command, path=env['PATH']):
                raise RuntimeError(f'Missing command: {command}')
        for p in [openssl / 'include/openssl/sha.h', omp / 'include/omp.h']:
            if not p.exists():
                raise RuntimeError(f'Missing dependency: {p}; install Homebrew openssl@3 and libomp')
        report['free_bytes'] = shutil.disk_usage(work).free
        note(f'Free disk: {report["free_bytes"] / (1 << 30):.1f} GiB')
        for url in ['https://github.com', 'https://static.rust-lang.org', 'https://index.crates.io/config.json']:
            run(['curl', '--fail', '--location', '--head', '--connect-timeout', '10', '--max-time', '20', url])

    def toolchain():
        cargo = work / 'tools/cargo/bin/cargo'
        rustup = work / 'tools/cargo/bin/rustup'
        if not rustup.exists():
            installer = work / 'tools/rustup-init.sh'
            run(['curl', '--proto', '=https', '--tlsv1.2', '-fL', '--retry', '3',
                 '--connect-timeout', '15', 'https://sh.rustup.rs', '-o', installer])
            run(['sh', installer, '-y', '--no-modify-path', '--profile', 'minimal',
                 '--default-toolchain', args.rust_toolchain])
        else:
            run([rustup, 'toolchain', 'install', args.rust_toolchain, '--profile', 'minimal'])
        report['rustc'] = run(['rustc', '--version'], capture=True)
        report['cargo'] = run([cargo, '--version'], capture=True)
        exports = {'WORK': str(work), 'CARGO_HOME': env['CARGO_HOME'], 'RUSTUP_HOME': env['RUSTUP_HOME'],
                   'RUSTUP_TOOLCHAIN': args.rust_toolchain, 'GITREF': str(work / 'inst/dc/bin/git'),
                   'GIX': str(work / 'src/gitoxide/target/release/gix')}
        text = '\n'.join('export ' + k + '=' + shlex.quote(v) for k, v in exports.items())
        text += '\nexport PATH=' + shlex.quote(str(cargo.parent)) + ':"$PATH"\n'
        (work / 'macos-env.sh').write_text(text)

    def baselines():
        mk = ['CC=clang', 'CFLAGS=-O2', f'OPENSSLDIR={openssl}', 'NO_CURL=1', 'NO_EXPAT=1',
              'NO_TCLTK=1', 'NO_GETTEXT=1', 'NO_PERL=1', 'NO_PYTHON=1', 'NO_GITWEB=1',
              'NO_INSTALL_HARDLINKS=1', 'DC_SHA1_SUBMODULE=']
        for name in ['dc', 'chacon', 'dscho']:
            src = checkout(name)
            opts = ['DC_SHA1_RS=YesPlease'] if name == 'dscho' else []
            run(['make', f'-j{args.jobs}', *mk, *opts, f'prefix={work / "inst" / name}', 'all', 'install'], cwd=src)
            report.setdefault('versions', {})[name] = run([work / 'inst' / name / 'bin/git', '--version'], capture=True)
        if report['versions']['dc'] != 'git version 2.56.1':
            raise RuntimeError(f'Wrong reference Git version: {report["versions"]["dc"]}')
        src = checkout('gitoxide')
        run(['cargo', 'build', '--locked', '--release', '--no-default-features', '--features', 'max-pure'], cwd=src)
        report['versions']['gitoxide'] = run([src / 'target/release/gix', '--version'], capture=True)

    def pidx():
        # Prebuild with the lockfile so Make cannot silently resolve newer sha1dc dependencies.
        rsenv = env.get('RUSTFLAGS')
        env['RUSTFLAGS'] = '-C target-cpu=native'
        try:
            run(['cargo', 'build', '--release', '--locked'], cwd=ROOT / 'rsdc')
        finally:
            if rsenv is None:
                env.pop('RUSTFLAGS', None)
            else:
                env['RUSTFLAGS'] = rsenv
        run(['make', f'-j{args.jobs}', *make_flags(), 'default', 'rs'])

    def datasets():
        if shutil.disk_usage(work).free < (35 << 30):
            raise RuntimeError('Need at least 35 GiB free before downloading full repositories.')
        entries = {}
        g = work / 'inst/dc/bin/git'
        for name, repo in REPOS.items():
            dest = work / f'{name}.git'
            if not dest.exists():
                partial = work / f'{name}.git.incomplete'
                if partial.exists():
                    raise RuntimeError(f'Incomplete clone: {partial}; preserve or remove it before retrying')
                run(['git', 'clone', '--bare', f'https://github.com/{repo}.git', partial])
                partial.rename(dest)
            if run(['git', '-C', dest, 'rev-parse', '--is-shallow-repository'], capture=True) != 'false':
                raise RuntimeError(f'{dest} is shallow; full-history input required')
            origin = run(['git', '-C', dest, 'config', '--get', 'remote.origin.url'], capture=True)
            if origin != f'https://github.com/{repo}.git':
                raise RuntimeError(f'Unexpected dataset origin: {dest}: {origin}')
            packs = sorted((dest / 'objects/pack').glob('*.pack'))
            out = work / 'packs' / f'{name}.pack'
            if not out.exists():
                if len(packs) == 1:
                    out.symlink_to(packs[0])
                else:
                    # Never pick just the first pack of a multi-pack repository.
                    run([g, '-C', dest, 'pack-objects', '--all', '--revs', '--delta-base-offset',
                         f'--threads={args.jobs}', work / 'packs' / f'{name}-full'])
                    generated = list((work / 'packs').glob(f'{name}-full-*.pack'))
                    if len(generated) != 1:
                        raise RuntimeError(f'Expected one complete {name} pack: {generated}')
                    out.symlink_to(generated[0])
            entries[name] = {'origin': origin, 'head': run(['git', '-C', dest, 'rev-parse', 'HEAD'], capture=True),
                             'path': str(out.resolve()), 'bytes': out.stat().st_size, 'sha256': sha256(out),
                             'provenance': 'Fresh full-history clone; not the original paper pack snapshot'}
            (work / 'datasets_macos.json').write_text(json.dumps(entries, indent=2) + '\n')
        report['datasets'] = entries

    def verify():
        out = work / 'out/macos-verify'
        out.mkdir(parents=True, exist_ok=True)
        run([sys.executable, ROOT / 'bench/mkspecial.py', out])
        g = work / 'inst/dc/bin/git'
        checks = []
        for name in ['dup', 'stitch', *REPOS]:
            pack = out / f'{name}.pack' if name in ['dup', 'stitch'] else work / 'packs' / f'{name}.pack'
            if not pack.exists():
                raise RuntimeError(f'Missing input: {pack}; run datasets first')
            ref = out / f'{name}-dc.idx'
            ref.unlink(missing_ok=True)
            ref.with_suffix('.rev').unlink(missing_ok=True)
            run([g, 'index-pack', '--threads=2', '--rev-index', '-o', ref, pack])
            tools = [(v, [work / 'inst' / v / 'bin/git', 'index-pack', '--threads=2', '--rev-index'])
                     for v in ['chacon', 'dscho']]
            tools += [('pidx', [ROOT / 'build/pidx', '-t', '2', '--cpt', '1', '--sha1=dc']),
                      ('pidx-rs', [ROOT / 'build/pidx-rs', '-t', '2', '--cpt', '1', '--sha1=dc-rs'])]
            for label, cmd in tools:
                idx = out / f'{name}-{label}.idx'
                idx.unlink(missing_ok=True)
                idx.with_suffix('.rev').unlink(missing_ok=True)
                extra = ['--rev', idx.with_suffix('.rev')] if label.startswith('pidx') else []
                run([*cmd, '-o', idx, *extra, pack])
                for suffix in ['.idx', '.rev']:
                    if sha256(idx.with_suffix(suffix)) != sha256(ref.with_suffix(suffix)):
                        raise RuntimeError(f'{name} {label} differs from Git: {suffix}')
                checks.append(f'{name}: {label} idx/rev SAME')
            # gitoxide output has no .rev; check its generated .idx on ordinary real packs.
            if name in REPOS:
                gx = out / f'{name}-gix-{session}'
                gx.mkdir()
                run([work / 'src/gitoxide/target/release/gix', '--threads', '2',
                     'free', 'pack', 'index', 'create', '-p', pack, gx])
                idxs = list(gx.rglob('*.idx'))
                if len(idxs) != 1 or sha256(idxs[0]) != sha256(ref):
                    raise RuntimeError(f'{name}: gitoxide idx differs from Git')
                checks.append(f'{name}: gitoxide idx SAME')
        report['verification'] = checks
        bad = out / 'bad-trailer.pack'
        payload = bytearray((out / 'stitch.pack').read_bytes())
        payload[-1] ^= 1
        bad.write_bytes(payload)
        for label, opts in [('pidx', '--sha1=dc'), ('pidx-rs', '--sha1=dc-rs')]:
            idx = out / f'bad-{label}.idx'
            rev = idx.with_suffix('.rev')
            idx.unlink(missing_ok=True)
            rev.unlink(missing_ok=True)
            run([ROOT / 'build' / label, '-t', '2', opts, '-o', idx, '--rev', rev, bad], expected=128)
            if idx.exists() or rev.exists():
                raise RuntimeError(f'{label} left output after corrupt input')
            checks.append(f'bad trailer: {label} exit 128, no idx/rev')
        note('\n'.join(checks))

    try:
        for stage in STAGES if args.stage == 'all' else [args.stage]:
            report['stages'][stage] = {'status': 'running', 'log': log.name}
            report_path.write_text(json.dumps(report, indent=2) + '\n')
            note(f'=== {stage} ===')
            try:
                locals()[stage]()
            except Exception as e:
                report['stages'][stage].update(status='failed', error=str(e))
                raise
            report['stages'][stage]['status'] = 'passed'
        note(f'Completed {args.stage}. Status: {report_path}')
    except (Exception, KeyboardInterrupt) as e:
        note(f'STOPPED: {e}')
        return 1
    finally:
        report_path.write_text(json.dumps(report, indent=2) + '\n')
        log.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
