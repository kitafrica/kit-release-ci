#!/usr/bin/env python3
"""Verify a committed tooling capsule; never qualify an application release."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tarfile

HERE = Path(__file__).resolve().parent


def require(value, message):
    if not value:
        raise ValueError(message)


def main(target):
    value = json.loads((HERE / 'manifest.json').read_text())
    path = HERE / 'source.tar.gz'
    require(os.geteuid() == 0 and os.environ.get('GITHUB_ACTIONS') == 'true', 'Use a disposable root-owned tooling VM')
    require(value['format'] == 'kit-native-parallel-tooling-v1'
            and path.stat().st_size == value['bytes'] < 8 * 1024 * 1024
            and hashlib.sha256(path.read_bytes()).hexdigest() == value['archive_sha256'], 'Tooling archive differs')
    target.mkdir(mode=0o755)
    with tarfile.open(path, 'r:gz') as archive:
        require(archive.pax_headers.get('comment') == value['source_commit'], 'Tooling source commit differs')
        members = archive.getmembers()
        require(len(members) == len({member.name for member in members})
                and {member.name for member in members if member.isfile()} == set(value['files']),
                'Tooling archive inventory differs')
        for member in members:
            relative = PurePosixPath(member.name)
            require(not relative.is_absolute() and '..' not in relative.parts, 'Unsafe tooling path')
            if member.isdir():
                continue
            require(member.isfile() and not member.islnk() and not member.issym()
                    and member.mode in (0o644, 0o664, 0o755, 0o775), 'Unsafe tooling member')
            data = archive.extractfile(member).read()
            require(hashlib.sha256(data).hexdigest() == value['files'][member.name], 'Tooling blob differs')
            output = target / member.name
            output.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            with output.open('xb') as stream:
                stream.write(data)
            output.chmod(0o555 if member.mode & 0o111 else 0o444)
    print(json.dumps({'source_commit': value['source_commit'], 'files': len(value['files']),
                      'archive_sha256': value['archive_sha256'], 'scope': 'tooling_only'}))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
