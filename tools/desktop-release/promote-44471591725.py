"""One-release, feed-only promotion. Run on the POS feed host from the verified archive stage."""
import base64
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path, algorithm='sha256'):
    with path.open('rb') as stream:
        hashed = hashlib.file_digest(stream, algorithm)
    return hashed.hexdigest() if algorithm == 'sha256' else base64.b64encode(hashed.digest()).decode()


def fetch(url, target):
    subprocess.run(['curl', '-fsS', '--max-time', '360', '-o', str(target), url], check=True)


def swap(data):
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
        out.write(data)
        os.fchmod(out.fileno(), 0o444)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, descriptor)


version = '3.6.6'
source = '53fe4ffcbf2fcf2ca3ded8785df17c0adc1f67d8'
archive_hash = '07acd3dcd6563b2ceef5de1c54c2c226ba7ee87d27aada5ad1100e7d7b64e89f'
previous_hash = '1c0f4b6ad9cfeea9312780c69fa38c5fbcabc9c8b0b88caf6172a9529b7c323e'
root = Path('/opt/apps/kit/public/downloads/pos-desktop')
stage = Path('/opt/stack/stage/desktop366-53fe4ffc-44471591725')
descriptor = root / 'windows-release.json'
exe = 'Kit-POS-Setup-3.6.6.exe'
block = exe + '.blockmap'
manifest = 'windows-artifact-manifest.json'
runtime = 'windows-runtime-smoke.json'
startup = 'windows-startup-smoke.json'
pins = {exe: '1f7aaaa0859adb3f3e9b6e43e1089aedfc361a0706351b897ce671d4368dc14f',
        block: '9a28b8be23078657a1ea4e1d158f64a1558fc9dcd9e2c1c183b38c2028bf8b23',
        'latest.yml': 'c74da12122dade0344f03068b6ce5038f9c128bddd547c879b6e5c943e073f49',
        manifest: 'cba1770500e3018bfcc046905be1dd5e3d00a17530a10139a11b6652865dc675',
        runtime: '4b7a8eb7ce13e9c3c57f00d329cf875af4179b767eb357e5691cc78a991a9475',
        startup: 'e5f80dab6e497b1040ac41bf138f5e879f73b5ab288ed56b0a11cb820ca899e0'}
base = 'https://pos.kit.africa/downloads/pos-desktop/3.6.6/'
feed = 'https://pos.kit.africa/pos-desktop/updates/latest.yml'
archive = stage / 'package.zip'
require(digest(archive) == archive_hash, 'CI archive changed')
target = root / version
with tempfile.TemporaryDirectory(dir=root, prefix='.stage-366-') as scratch:
    work = Path(scratch)
    with zipfile.ZipFile(archive) as package:
        require(sorted(package.namelist()) == sorted(pins), 'unexpected archive inventory')
        for name, pin in pins.items():
            with package.open(name) as inp, (work / name).open('xb') as out:
                shutil.copyfileobj(inp, out)
            require(digest(work / name) == pin, name)
            (work / name).chmod(0o444)
    info, smoke, boot = [json.loads((work / name).read_bytes()) for name in (manifest, runtime, startup)]
    require(all(doc['sourceRevision'] == source and doc['version'] == version for doc in (info, smoke, boot)), 'source mismatch')
    require(smoke['integrityCheck'] == 'ok' and boot['rendererReady'] and boot['ipcVerified'], 'runtime evidence mismatch')
    remote = info['kitRemote']
    require(remote['version'] == '1.2.6' and remote['releaseVerified'] and remote['bundled'] and remote['pin'] == 'production', 'Kit Remote mismatch')
    files = {key: {'file': version + '/' + name, 'size': (work / name).stat().st_size, 'sha256': pins[name],
                   'sha512': digest(work / name, 'sha512')} for key, name in [('installer', exe), ('blockmap', block), ('update', 'latest.yml')]}
    with (stage / 'installer-check.tmp').open('wb') as unused:
        pass
    check = stage / 'installer-check.tmp'
    fetch('https://remote.kit.africa/downloads/1.2.6/Kit-Remote-Setup-1.2.6-x64.exe', check)
    require(digest(check) == remote['sha256'] and check.stat().st_size == remote['size'], 'Kit Remote public bytes differ')
    with open('/run/lock/kit-v8-production-release.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(digest(descriptor) == previous_hash, 'current feed is not the recorded 3.6.2 baseline')
        before = descriptor.read_bytes()
        old = json.loads(before)
        require(old['version'] == '3.6.2', 'unexpected previous version')
        if target.exists():
            require(not target.is_symlink() and set(p.name for p in target.iterdir()) == set(pins) and all(digest(target / n) == h for n, h in pins.items()), 'occupied version directory differs')
        else:
            work.chmod(0o755)
            work.rename(target)
            work.mkdir()
        for name in (exe, block):
            fetch(base + name, check)
            require(digest(check) == pins[name], 'public download differs: ' + name)
        check.unlink()
        prior = stage / 'windows-release.before.json'
        if not prior.exists():
            prior.write_bytes(before)
        require(digest(prior) == previous_hash, 'rollback copy differs')
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        record = {**old, 'sourceRevision': source, 'version': version, 'notes': 'Improves receipt printer discovery, print preview and PDF printing. Bundles QZ Tray 2.3.0+1 for Windows x64.', 'artifacts': files}
        record['verification'] = {'ciRepository': 'kitafrica/kit-pos-desktop', 'ciRunId': 44471591725, 'ciAttempt': 1,
            'ciArtifactId': 14504254779, 'ciSourceTree': 'dc4adadd22f5d81efd77e78a3a6c427731b9281a', 'githubReleaseId': 450959768,
            'githubReleaseTag': 'v3.6.6', 'archiveSha256': archive_hash, 'windowsArtifactManifestSha256': pins[manifest],
            'windowsRuntimeSmokeSha256': pins[runtime], 'windowsStartupSmokeSha256': pins[startup], 'previousDescriptorSha256': previous_hash,
            'previousVersion': old['version'], 'activeFeedSourceSha256': digest(Path('/opt/apps/kit-pos-desktop-feed-releases/cca8f45f8499c30ca616e221bd13f6dd471d53e0-base-fc7e6a3377ee40c77a37ca51a507e084c88d74a1/PosDesktopReleases.php')),
            'publisherSourceSha256': digest(Path(__file__)), 'packagedRuntimeSmokeVerified': True, 'packagedStartupSmokeVerified': True,
            'actualTillUpgradeVerified': False, 'signing': 'unsigned', 'kitRemoteVersion': remote['version'],
            'kitRemoteInstallerSha256': remote['sha256'], 'kitRemoteBundled': True, 'publishedAt': now}
        candidate = (json.dumps(record, indent=2) + '\n').encode()
        (stage / 'windows-release.candidate.json').write_bytes(candidate)
        swap(candidate)
        try:
            body = stage / 'feed.after.yml'
            fetch(feed, body)
            require(body.read_text().splitlines() == (target / 'latest.yml').read_text().replace(exe, base + exe).splitlines(), 'served manifest differs')
        except BaseException:
            swap(before)
            raise
        print('Activated validated desktop feed', version, digest(descriptor))
