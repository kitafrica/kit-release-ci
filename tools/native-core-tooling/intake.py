#!/usr/bin/env python3
"""Verify a tiny tooling test capsule; this cannot issue a native release proof."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import urllib.parse
import urllib.request

REPO = Path(__file__).resolve().parents[2]
EXPECTED = {
    'deploy/production/kit-v8-native-gate-inner.sh',
    'deploy/production/kit-v8-native-records.py',
    'deploy/production/kit-v8-native-runtime.py',
    'deploy/production/kit-v8-native-release.py',
    'deploy/production/kit-v8-native-routing.py',
    'tests/Release/kit-v8-native-gate-inner-test.py',
    'tests/Release/kit-v8-native-records-test.py',
    'tests/Release/kit-v8-native-routing-test.py',
    'tests/Release/kit-v8-native-runtime-test.py',
}


def require(value, message):
    if not value:
        raise ValueError(message)


def main(directory):
    require(os.environ.get('GITHUB_ACTIONS') == 'true', 'Use the disposable Actions tooling worker')
    manifest = json.loads((REPO / '.github/core-tooling-input.json').read_text())
    require(manifest['format'] == 'kit-native-core-tooling-input-v1'
            and re.fullmatch(r'[a-f0-9]{40}', manifest['source_commit'])
            and re.fullmatch(r'[a-f0-9]{64}', manifest['archive_sha256'])
            and 0 < manifest['bytes'] < 2 * 1024 * 1024
            and set(manifest['files']) == EXPECTED, 'Unexpected tooling input manifest')
    url = os.environ.get('KIT_NATIVE_CORE_TOOLING_URL', '')
    parsed = urllib.parse.urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname == 'release-assets.githubusercontent.com',
            'Use the scoped, expiring private tooling asset URL')
    directory.mkdir(mode=0o700)
    archive_path = directory / 'tooling.tar.gz'
    try:
        with urllib.request.urlopen(url, timeout=60) as response, archive_path.open('xb') as target:
            shutil.copyfileobj(response, target, 1024 * 1024)
    except Exception:
        raise ValueError('Private tooling capsule download failed; URL omitted') from None
    with archive_path.open('rb') as stream:
        require(archive_path.stat().st_size == manifest['bytes']
                and hashlib.file_digest(stream, 'sha256').hexdigest() == manifest['archive_sha256'],
                'Tooling archive byte count or SHA-256 differs')
    source = directory / 'source'
    source.mkdir(mode=0o755)
    directories = {str(parent) for name in EXPECTED for parent in PurePosixPath(name).parents if str(parent) != '.'}
    with tarfile.open(archive_path, 'r:gz') as archive:
        require(archive.pax_headers.get('comment') == manifest['source_commit'], 'Git archive commit differs')
        members = archive.getmembers()
        names = [member.name for member in members]
        require(len(names) == len(set(names)), 'Duplicate tooling archive member')
        require({member.name for member in members if member.isfile()} == EXPECTED,
                'Tooling archive file inventory differs')
        for member in members:
            if member.isdir():
                require(member.name.rstrip('/') in directories, 'Unexpected tooling archive directory')
                continue
            require(member.isfile() and not member.islnk() and member.mode in (0o644, 0o664)
                    and member.size <= 1024 * 1024, 'Unsafe tooling archive member')
            require(member.name in EXPECTED, 'Tooling archive path is not reviewed')
            with archive.extractfile(member) as stream:
                body = stream.read()
            require(hashlib.sha256(body).hexdigest() == manifest['files'][member.name], 'Tooling source file differs')
            target = source / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as output:
                output.write(body)
            target.chmod(0o644)
    evidence = {'scope': 'tooling_tests_only', 'source_commit': manifest['source_commit'],
                'archive_sha256': manifest['archive_sha256'], 'files': manifest['files'],
                'production_artifact_verified': False, 'deployment_verified': False}
    (directory / 'input-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', required=True, type=Path)
    try:
        main(parser.parse_args().directory)
    except (ValueError, OSError, KeyError, tarfile.TarError) as error:
        raise SystemExit('Tooling intake refused: ' + str(error))
