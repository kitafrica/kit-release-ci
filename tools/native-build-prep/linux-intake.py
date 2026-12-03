#!/usr/bin/env python3
"""Verify/install build inputs on a disposable Linux Actions VM only."""
import argparse
import hashlib
import http.client
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOTS = ('usr/lib/kit-native-php84-8.4.23-20260922', 'etc/php/8.4', 'usr/lib/php/20240924')
CLEAN = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
         'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
         'GIT_TERMINAL_PROMPT': '0', 'PYTHONDONTWRITEBYTECODE': '1'}


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def pin(path, expected):
    require(re.fullmatch(r'[a-f0-9]{64}', expected), 'Invalid SHA-256 input')
    require(digest(path) == expected, 'Downloaded input differs from its local SHA-256 pin')


def command(argv, cwd='/'):
    result = subprocess.run([str(v) for v in argv], cwd=cwd, env=CLEAN,
                            capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        if str(argv[0]) == '/usr/bin/git':
            # Only local hash-verified bundle operations use this branch. Their
            # clean environment has no credentials or remote authorization URL.
            detail = '\n'.join(line for line in result.stderr.splitlines()
                               if line.startswith(('fatal:', 'error:', 'warning:')))
            raise ValueError('Build-host Git ' + str(argv[1]) + ' failed: ' + detail[:2000])
        raise ValueError('Build-host command failed: ' + str(argv[0]))
    return result.stdout


def relative(name):
    path = PurePosixPath(name)
    require(not path.is_absolute() and '..' not in path.parts and str(path) == name, 'Unsafe archive name')
    require(any(name.startswith(root + '/') for root in ROOTS), 'Archive leaves the reviewed runtime paths')
    return path


def verify_archive(path, runtime_pin):
    with tarfile.open(path, 'r:gz') as archive:
        members = archive.getmembers()
        require(0 < len(members) < 1000, 'Unexpected runtime archive size')
        names = [member.name for member in members]
        require(len(names) == len(set(names)), 'Duplicate archive member')
        meta = archive.getmember('metadata/runtime.json')
        require(meta.isfile() and meta.size < 2 * 1024 * 1024, 'Invalid runtime metadata')
        body = json.load(archive.extractfile(meta))
        require(body['format'] == 'kit-native-portable-runtime-v1'
                and body['runtime']['runtime_sha256'] == runtime_pin, 'Runtime metadata pin differs')
        rows = body['files']
        require(set(names) == set(rows) | {'metadata/runtime.json'}, 'Runtime archive inventory differs')
        for name, row in rows.items():
            relative(name)
            member = archive.getmember(name)
            require(member.uid == member.gid == 0, 'Archive member is not root-owned')
            if row['type'] == 'symlink':
                require(member.issym() and member.linkname == row['target'], 'Runtime link differs')
                target = posixpath.normpath(str(PurePosixPath(name).parent / member.linkname)).lstrip('/')
                relative(target)
                require(target in rows, 'Runtime link target is absent')
            else:
                require(row['type'] == 'file' and member.isfile() and not member.islnk()
                        and member.mode == row['mode'] and not member.mode & 0o022
                        and member.size == row['size'] and member.size < 128 * 1024 * 1024,
                        'Invalid runtime file metadata')
                require(hashlib.file_digest(archive.extractfile(member), 'sha256').hexdigest() == row['sha256'],
                        'Runtime member content differs')
        return body


def install_runtime(archive_path, body, work):
    # This is an explicit disposable-runner operation, never a production installer.
    backup = work / 'preexisting-runtime'
    backup.mkdir(mode=0o700)
    for index, root in enumerate(ROOTS):
        path = Path('/') / root
        require(not path.is_symlink(), 'Runtime root is a symlink')
        if path.exists():
            path.rename(backup / str(index))
        path.mkdir(parents=True, mode=0o755)
    with tarfile.open(archive_path, 'r:gz') as archive:
        for name, row in body['files'].items():
            path = Path('/') / name
            path.parent.mkdir(parents=True, exist_ok=True)
            require(all(not parent.is_symlink() for parent in path.parents), 'Runtime parent became a link')
            if row['type'] == 'symlink':
                path.symlink_to(row['target'])
            else:
                with archive.extractfile(name) as source, path.open('xb') as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
                path.chmod(row['mode'])
    bundle = Path('/') / ROOTS[0]
    for directory in (bundle / 'bin', bundle / 'lib', bundle):
        directory.chmod(0o555)


def download(args):
    url = os.environ.get(args.url_env, '')
    parsed = urllib.parse.urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname in (
        'release-assets.githubusercontent.com', 'objects.githubusercontent.com'),
        'Supply an expiring private GitHub release asset URL')
    require(not args.output.exists(), 'Download destination already exists')
    with tempfile.TemporaryDirectory(dir=args.output.parent) as scratch:
        partial = Path(scratch) / 'download'
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=60) as source, partial.open('wb') as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
                    size = source.headers.get('Content-Length')
                    if size is not None and target.tell() != int(size):
                        raise http.client.IncompleteRead(b'')
                break
            except urllib.error.HTTPError as error:
                reason = f'HTTP {error.code}'
                error.close()
                if error.code not in (408, 429, 500, 502, 503, 504):
                    raise ValueError(f'{args.output.name} download failed ({reason})') from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead) as error:
                reason = type(error).__name__
            if attempt == 3:
                raise ValueError(f'{args.output.name} download failed after four attempts ({reason})') from None
            time.sleep(2 ** attempt)
        pin(partial, args.sha256)
        os.link(partial, args.output)
    print(json.dumps({'downloaded': args.output.name, 'sha256': args.sha256}))


def prepare(args):
    require(os.geteuid() == 0 and os.environ.get('GITHUB_ACTIONS') == 'true',
            'Use only a disposable GitHub Actions VM as root')
    require(not Path('/opt/apps/kit-direct-releases').exists()
            and not Path('/home/frappe/frappe-bench').exists(), 'Production application tree detected')
    require(Path('/proc/1/comm').read_text().strip() == 'systemd', 'A systemd VM is required')
    require(Path('/sys/fs/cgroup/cgroup.controllers').is_file(), 'cgroup v2 is required')
    for value in (args.final_sha, args.final_tree, args.current_sha, args.v8_sha):
        require(re.fullmatch(r'[a-f0-9]{40}', value), 'Invalid source identity input')
    pin(args.runtime_archive, args.runtime_archive_sha256)
    pin(args.source_bundle, args.source_bundle_sha256)
    require(bool(args.source_delta) == bool(args.source_delta_sha256), 'Delta bundle and independent pin must both be present')
    if args.source_delta:
        pin(args.source_delta, args.source_delta_sha256)
    body = verify_archive(args.runtime_archive, args.runtime_sha256)
    require(not args.work.exists(), 'Build-host work directory already exists')
    args.work.mkdir(parents=True, mode=0o700)
    install_runtime(args.runtime_archive, body, args.work)
    heads = command(['/usr/bin/git', 'bundle', 'list-heads', args.source_bundle]).splitlines()
    require(args.v8_sha + ' refs/remotes/origin/v8' in heads, 'Bundle has a different origin/v8')
    source = args.work / 'source'
    # This archive advertises a remote-tracking ref, not refs/heads/*. A plain
    # clone treats it as empty; explicitly fetch its pinned ref and complete pack.
    command(['/usr/bin/git', 'init', '--initial-branch=main', source])
    # Bundles transport committed blobs, never Windows working-tree exports.
    # Pin checkout conversion explicitly so shell/PHP bytes stay Linux-native.
    command(['/usr/bin/git', 'config', 'core.autocrlf', 'false'], source)
    command(['/usr/bin/git', 'config', 'core.eol', 'lf'], source)
    command(['/usr/bin/git', 'fetch', '--no-tags', args.source_bundle,
             'refs/remotes/origin/v8:refs/remotes/origin/v8'], source)
    if args.source_delta:
        command(['/usr/bin/git', 'bundle', 'verify', args.source_delta], source)
        command(['/usr/bin/git', 'fetch', '--no-tags', args.source_delta, 'HEAD'], source)
    command(['/usr/bin/git', 'checkout', '--detach', args.final_sha], source)
    command(['/usr/bin/git', 'update-ref', 'refs/remotes/origin/v8', args.v8_sha], source)
    require(command(['/usr/bin/git', 'rev-parse', 'HEAD^{tree}'], source).strip() == args.final_tree,
            'Source tree differs from the pinned candidate')
    for ancestor in (args.current_sha, args.v8_sha):
        command(['/usr/bin/git', 'merge-base', '--is-ancestor', ancestor, args.final_sha], source)
    require(not command(['/usr/bin/git', 'status', '--porcelain=v1', '--untracked-files=all'], source).strip(),
            'Imported source is not clean')
    php = '/' + ROOTS[0] + '/bin/php8.4'
    fpm = '/' + ROOTS[0] + '/bin/php-fpm8.4'
    raw = command(['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-runtime.py',
                   'fingerprint', '--php-bin', php, '--fpm-bin', fpm])
    observed = json.loads(raw)
    require(observed == body['runtime'], 'Linux runner runtime is not byte-identical to the target runtime')
    (args.work / 'runtime.identity.json').write_text(raw)
    evidence = {'format': 'kit-native-portability-v1', 'status': 'portable_runtime_verified',
                'final_sha': args.final_sha, 'final_tree': args.final_tree,
                'current_sha': args.current_sha, 'v8_sha': args.v8_sha,
                'runtime_sha256': args.runtime_sha256,
                'runtime_archive_sha256': args.runtime_archive_sha256,
                'source_bundle_sha256': args.source_bundle_sha256,
                'source_delta_sha256': args.source_delta_sha256,
                'production_artifact_verified': False, 'deployment_verified': False,
                'native_build_requires_sealed_retained_baseline': True}
    (args.work / 'portability.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence, indent=2))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    fetch = commands.add_parser('download')
    fetch.add_argument('--url-env', required=True)
    fetch.add_argument('--output', required=True, type=Path)
    fetch.add_argument('--sha256', required=True)
    install = commands.add_parser('prepare')
    for name in ('runtime-archive', 'source-bundle', 'work'):
        install.add_argument('--' + name, required=True, type=Path)
    install.add_argument('--source-delta', type=Path)
    install.add_argument('--source-delta-sha256')
    for name in ('runtime-archive-sha256', 'source-bundle-sha256', 'runtime-sha256',
                 'final-sha', 'final-tree', 'current-sha', 'v8-sha'):
        install.add_argument('--' + name, required=True)
    args = parser.parse_args()
    download(args) if args.command == 'download' else prepare(args)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit('Native input preparation refused: ' + str(error))
