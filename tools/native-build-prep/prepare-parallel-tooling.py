#!/usr/bin/env python3
"""Create a small tooling-only capsule from exact committed source blobs."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    args = parser.parse_args()
    def git(*values):
        return subprocess.check_output(['git', '-C', str(args.source), *values])
    if git('status', '--porcelain').strip():
        raise SystemExit('Commit the reviewed tooling source first')
    commit = git('rev-parse', 'HEAD').decode().strip()
    tracked = git('ls-files').decode().splitlines()
    files = [name for name in tracked if name.startswith('deploy/production/kit-v8-native-')
             or (name.startswith('tests/Release/kit-v8-native-') and name.endswith('-test.py'))
             or (name.startswith(('tests/Frontend/', 'tests/Performance/', 'tests/Visual/')) and name.endswith('.mjs'))
             or name in ('composer.json', 'composer.lock', 'package.json', 'package-lock.json')]
    target = ROOT / 'tools/native-parallel-tooling'
    target.mkdir(exist_ok=True)
    archive = target / 'source.tar.gz'
    subprocess.run(['git', '-C', str(args.source), '-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
                    'archive', '--format=tar.gz', '--output=' + str(archive), commit, *files], check=True)
    hashes = {}
    batch = subprocess.run(['git', '-C', str(args.source), 'cat-file', '--batch'],
                           input=''.join(commit + ':' + name + '\n' for name in files).encode(),
                           stdout=subprocess.PIPE, check=True)
    blobs = io.BytesIO(batch.stdout)
    with tarfile.open(archive, 'r:gz') as capsule:
        assert capsule.pax_headers['comment'] == commit
        assert {member.name for member in capsule if member.isfile()} == set(files)
        for name in files:
            header = blobs.readline().decode().split()
            assert len(header) == 3 and header[1] == 'blob'
            data = blobs.read(int(header[2]))
            assert blobs.read(1) == b'\n'
            assert capsule.extractfile(name).read() == data
            hashes[name] = hashlib.sha256(data).hexdigest()
    value = {'format': 'kit-native-parallel-tooling-v1', 'source_commit': commit,
             'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
             'bytes': archive.stat().st_size, 'files': hashes}
    (target / 'manifest.json').write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({key: value[key] for key in ('source_commit', 'archive_sha256', 'bytes')}))


if __name__ == '__main__':
    main()
