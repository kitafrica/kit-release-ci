#!/usr/bin/env python3
"""Scoped CI orchestration; production authority remains in committed native tools."""
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
from types import SimpleNamespace
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
WORK = Path('/srv/kit-native-preparation')
OUTPUT = Path('/srv/kit-native-output')
NAMES = {'base': 'KIT_LARAVEL_NATIVE_BASE_URL', 'delta': 'KIT_LARAVEL_NATIVE_DELTA_URL',
         'runtime': 'KIT_LARAVEL_NATIVE_RUNTIME_URL', 'retained': 'KIT_LARAVEL_NATIVE_RETAINED_URL',
         'composer': 'KIT_LARAVEL_NATIVE_COMPOSER_URL'}
FILENAMES = {'base': 'source.bundle', 'delta': 'delta.bundle', 'runtime': 'runtime.tar.gz',
             'retained': 'retained.tar.gz', 'composer': 'composer.phar'}


def require(value, message):
    if not value:
        raise ValueError(message)


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), HERE / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def inputs():
    value = json.loads((REPO / '.github/native-laravel-inputs.json').read_text())
    require(value['format'] == 'kit-native-ci-inputs-v1' and set(value['inputs']) == set(NAMES),
            'All five independently pinned native inputs are required')
    require(value['final_sha'] == 'fc8dbcbcf0261684176b4acbea2c01837f5636fe', 'Wrong combined candidate')
    return value


def download(args):
    value, intake = inputs(), module('linux-intake')
    args.directory.mkdir(mode=0o700)
    for key, secret in NAMES.items():
        entry = value['inputs'][key]
        if key == 'delta' and getattr(args, 'committed_delta', False):
            source = REPO / '.github' / 'native-inputs' / entry['name']
            require(source.parent == REPO / '.github' / 'native-inputs' and source.is_file()
                    and not source.is_symlink(), 'Invalid committed source delta')
            intake.pin(source, entry['sha256'])
            shutil.copyfile(source, args.directory / FILENAMES[key])
        elif key in ('retained', 'composer') and getattr(args, 'committed_delta', False):
            target = args.directory / FILENAMES[key]
            if key == 'retained':
                data = base64.b64decode(os.environ['KIT_RETAINED_INPUT_BASE64'], validate=True)
            else:
                with urlopen('https://getcomposer.org/download/2.11.2/composer.phar', timeout=60) as response:
                    data = response.read(entry['bytes'] + 1)
            require(len(data) == entry['bytes'] and hashlib.sha256(data).hexdigest() == entry['sha256'],
                    'Pinned native input differs: ' + key)
            with target.open('xb') as out:
                out.write(data)
        elif key == 'base' and 'parts' in entry:
            parts = entry['parts']
            urls = json.loads(os.environ.get(secret, '[]'))
            require(isinstance(parts, list) and 1 <= len(parts) <= 64
                    and isinstance(urls, list) and len(urls) == len(parts), 'Native base part URLs or inventory are incomplete')
            require(sum(part['bytes'] for part in parts) == entry['bytes'], 'Native base part byte counts differ')
            require(len({part['asset_id'] for part in parts}) == len(parts), 'Duplicate native base part asset')
            target = args.directory / FILENAMES[key]
            with target.open('xb') as combined:
                for index, (part, url) in enumerate(zip(parts, urls), 1):
                    require(isinstance(url, str), 'Native base part URL is invalid')
                    path = args.directory / ('base-part-%02d' % index)
                    temporary_secret = 'KIT_LARAVEL_NATIVE_CURRENT_PART_URL'
                    os.environ[temporary_secret] = url
                    try:
                        intake.download(SimpleNamespace(url_env=temporary_secret, output=path, sha256=part['sha256']))
                    finally:
                        os.environ.pop(temporary_secret, None)
                    require(path.stat().st_size == part['bytes'], 'Native base part byte count differs')
                    with path.open('rb') as fragment:
                        shutil.copyfileobj(fragment, combined, 1024 * 1024)
                    path.unlink()
                    print('Verified native base part %d/%d.' % (index, len(parts)), flush=True)
            require(target.stat().st_size == entry['bytes'], 'Reassembled native base byte count differs')
            intake.pin(target, entry['sha256'])
            print('Reassembled native base matches the original whole-bundle SHA-256.', flush=True)
        else:
            intake.download(SimpleNamespace(url_env=secret, output=args.directory / FILENAMES[key], sha256=entry['sha256']))
    print('All five pinned private native inputs downloaded.', flush=True)


def refresh_delta(args):
    pin = inputs()['inputs']['delta']['sha256']
    path = args.directory / FILENAMES['delta']
    require(not path.is_symlink() and path.is_file(), 'Invalid prior source delta')
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() == pin:
            return
    temp = path.with_suffix('.new')
    module('linux-intake').download(SimpleNamespace(url_env=NAMES['delta'], output=temp, sha256=pin))
    temp.replace(path)


def verify_inputs(args):
    entries = inputs()['inputs']
    require({item.name for item in args.directory.iterdir()} == set(FILENAMES.values()),
            'Sealed input inventory differs')
    for key, filename in FILENAMES.items():
        path, entry = args.directory / filename, entries[key]
        require(not path.is_symlink() and path.is_file() and path.stat().st_size == entry['bytes'],
                'Invalid sealed input: ' + filename)
        with path.open('rb') as source:
            require(hashlib.file_digest(source, 'sha256').hexdigest() == entry['sha256'],
                    'Sealed input digest differs: ' + filename)


def prepare(args):
    value, intake = inputs(), module('linux-intake')
    intake.prepare(SimpleNamespace(work=WORK, source_bundle=args.directory / FILENAMES['base'],
        source_bundle_sha256=value['inputs']['base']['sha256'], source_delta=args.directory / FILENAMES['delta'],
        source_delta_sha256=value['inputs']['delta']['sha256'], runtime_archive=args.directory / FILENAMES['runtime'],
        runtime_archive_sha256=value['inputs']['runtime']['sha256'],
        **{name: value[name] for name in ('runtime_sha256', 'final_sha', 'final_tree', 'current_sha', 'v8_sha')}))
    retained = WORK / 'retained'
    retained.mkdir(mode=0o700)
    intake.pin(args.directory / FILENAMES['retained'], value['inputs']['retained']['sha256'])
    expected = {'retained-native.json', 'retained-native-spec.json', 'retained-native-audit.json'}
    with tarfile.open(args.directory / FILENAMES['retained'], 'r:gz') as archive:
        members = archive.getmembers()
        require(len(members) == 3 and {member.name for member in members} == expected, 'Retained archive inventory differs')
        for member in members:
            require(member.isfile() and not member.islnk() and member.uid == member.gid == 0
                    and member.mode == 0o400 and member.size <= 8 * 1024 * 1024, 'Unsafe retained evidence member')
            path = retained / member.name
            with archive.extractfile(member) as source, path.open('xb') as target:
                shutil.copyfileobj(source, target)
            path.chmod(0o400)
    intake.pin(retained / 'retained-native.json', value['retained_proof_sha256'])
    retained.chmod(0o500)
    toolchain = WORK / 'toolchain'
    toolchain.mkdir(mode=0o700)
    intake.pin(args.directory / FILENAMES['composer'], value['inputs']['composer']['sha256'])
    shutil.copyfile(args.directory / FILENAMES['composer'], toolchain / 'composer.phar')
    (toolchain / 'composer.phar').chmod(0o400)
    print('Exact combined source, runtime and sealed retained evidence are prepared.', flush=True)


def frontend(args):
    require(os.geteuid() == 0 and os.environ.get('GITHUB_ACTIONS') == 'true'
            and not Path('/opt/apps/kit-direct-releases').exists(), 'Frontend install is CI-only')
    node, npm = args.node.resolve(strict=True), args.npm.resolve(strict=True)
    require(npm.name == 'npm-cli.js' and npm.parent.name == 'bin', 'Unexpected npm entrypoint')
    target = Path('/usr/lib/kit-native-frontend')
    target.mkdir(mode=0o755)
    shutil.copytree(npm.parent.parent, target / 'npm', symlinks=True)
    for path in (Path('/usr/bin/node'), Path('/usr/bin/npm')):
        if path.exists() or path.is_symlink():
            path.unlink()
    shutil.copyfile(node, '/usr/bin/node')
    Path('/usr/bin/node').chmod(0o755)
    Path('/usr/bin/npm').symlink_to(target / 'npm/bin/npm-cli.js')
    for directory, dirs, files in os.walk(target):
        os.chmod(directory, 0o755)
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
    print('Root-owned Node/npm selected for the native toolchain.', flush=True)


def build(args):
    value = inputs()
    command = ['/usr/bin/python3', '-I', '-S', str(HERE / 'run-native-build.py'), '--preparation', str(WORK),
        '--retained-evidence', str(WORK / 'retained'), '--retained-proof-sha256', value['retained_proof_sha256'],
        '--composer-phar', str(WORK / 'toolchain/composer.phar'), '--output', str(OUTPUT)]
    result = subprocess.run(command, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8',
                                         'LC_ALL': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}, check=False)
    raise SystemExit(result.returncode)


def collect(args):
    args.directory.mkdir(parents=True, exist_ok=True)
    if not OUTPUT.exists():
        return
    for directory, dirs, files in os.walk(OUTPUT):
        dirs[:] = [name for name in dirs if name not in ('artifacts', 'staging')]
        for name in files:
            path = Path(directory) / name
            if path.is_symlink():
                continue
            if path.name.startswith('native-release-') and path.name.endswith('.tar.gz'):
                selected = True
            else:
                selected = path.suffix in ('.json', '.log', '.txt') and path.stat().st_size <= 50 * 1024 * 1024
            if selected:
                target = args.directory / path.relative_to(OUTPUT)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.parent.chmod(0o755)
                shutil.copyfile(path, target)
                target.chmod(0o644)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('download', 'verify_inputs', 'refresh_delta', 'prepare', 'frontend', 'build', 'collect'))
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--committed-delta', action='store_true')
    parser.add_argument('--node', type=Path)
    parser.add_argument('--npm', type=Path)
    args = parser.parse_args()
    globals()[args.command](args)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit('Native CI preparation stopped: ' + str(error))
