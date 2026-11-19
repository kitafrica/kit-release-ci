"""Operator primitive: guarded Nginx route change under an inherited release lock."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


TARGETS = (
    '/etc/nginx/conf.d/09-kit-v8-green-pos.conf',
    '/etc/nginx/conf.d/09-kit-v8-server-scripts-internal.v8-e439689a.conf',
    '/usr/local/libexec/kit-ai-voice-artisan',
)
MODES = {
    'retained': ('retained-main.conf', 'retained-internal-gateway.conf', 'retained-voice-wrapper.sh'),
    'fence': ('migration-main.conf', 'hold-internal-gateway.conf', 'retained-voice-wrapper.sh'),
    'candidate': ('candidate-main.conf', 'candidate-internal-gateway.conf', 'candidate-voice-wrapper.sh'),
    'emergency': ('emergency-fence-main.conf', 'hold-internal-gateway.conf', 'retained-voice-wrapper.sh'),
}
EDGES = {('retained', 'fence'), ('fence', 'candidate'), ('candidate', 'emergency'),
         ('emergency', 'candidate'), ('fence', 'emergency')}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def protected(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, 'Noncanonical configuration path')
    for entry in (path, *path.parents):
        info = entry.lstat()
        require(info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022, 'Configuration custody differs')
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Expected a regular configuration file')


def replace(path, before, after):
    protected(path)
    info = path.lstat()
    require(path.read_bytes() == before, 'Route preimage changed')
    descriptor, name = tempfile.mkstemp(prefix='.kit-route-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(after)
            handle.flush()
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(handle.fileno())
        require(os.path.samestat(info, path.lstat()) and path.read_bytes() == before, 'Route preimage raced')
        os.replace(name, path)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def transition(changes, read, write, syntax, reload):
    require(all(read(path) == before for path, before, _ in changes), 'Active route set is not the expected preimage')
    written = []
    reload_attempted = False
    try:
        for path, before, after in changes:
            if before != after:
                write(path, before, after)
                written.append((path, before, after))
        require(all(read(path) == after for path, _, after in changes), 'Installed routes differ')
        syntax()
        reload_attempted = True
        reload()
    except BaseException:
        for path, before, after in reversed(written):
            write(path, after, before)
        require(all(read(path) == before for path, before, _ in changes), 'Route preimages not restored')
        syntax()
        if reload_attempted:
            reload()
        raise


def check_edge(edge, restore, ddl_started, schema_verified):
    if restore:
        require(edge == ('fence', 'retained') and not ddl_started,
                'Retained security routes cannot be restored after DDL starts')
        return
    require(edge in EDGES, 'Unsupported transition')
    if edge[1] == 'candidate':
        require(ddl_started and schema_verified, 'Promotion requires verified live schema')
    if edge[0] == 'retained':
        require(not ddl_started, 'Cannot enter a new migration fence after DDL starts')


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--before', choices=MODES, required=True)
    parser.add_argument('--after', choices=MODES, required=True)
    parser.add_argument('--restore-before-ddl', action='store_true')
    args = parser.parse_args()
    require(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and os.geteuid() == 0,
            'Use protected python3 -I -S -B as root')
    require(re.fullmatch('[a-f0-9]{40}', args.candidate) and re.fullmatch('[a-f0-9]{64}', args.manifest_sha256),
            'Invalid candidate or manifest pin')
    lock = Path('/run/lock/kit-v8-production-release.lock')
    require(os.path.samestat(os.fstat(9), lock.stat()), 'Expected inherited production release lock on fd 9')
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    control = Path('/root/kit-native-control-' + args.candidate)
    prep = control / 'release-preparation'
    manifest = prep / 'preparation-manifest.json'
    protected(manifest)
    data = manifest.read_bytes()
    require(digest(data) == args.manifest_sha256, 'Preparation manifest changed')
    record = json.loads(data)
    require(record['candidate_commit'] == args.candidate, 'Candidate mismatch')
    edge = (args.before, args.after)
    ddl_started = os.path.lexists(control / 'live-ddl-started')
    schema_verified = False
    if args.after == 'candidate':
        receipt = control / 'live-schema-verified.json'
        protected(receipt)
        schema = json.loads(receipt.read_bytes())
        schema_verified = (schema['candidate'] == args.candidate and schema['reviewed_migrations'] == 9
                           and schema['matches_rehearsal'] is True and schema['transactions_unchanged'] is True)
    check_edge(edge, args.restore_before_ddl, ddl_started, schema_verified)
    def source(name):
        path = prep / name
        protected(path)
        raw = path.read_bytes()
        require(digest(raw) == record['files'][name], 'Prepared route bytes changed')
        return raw
    changes = []
    for target, before, after in zip(TARGETS, MODES[args.before], MODES[args.after]):
        path = Path(target)
        protected(path)
        changes.append((path, source(before), source(after)))
    def checked(argv):
        subprocess.run(argv, check=True, timeout=30)
    transition(changes, Path.read_bytes, replace, lambda: checked(['/usr/sbin/nginx', '-t']),
               lambda: checked(['/usr/bin/systemctl', 'reload', 'nginx.service']))
    print(json.dumps({'before': args.before, 'after': args.after, 'reload_requested': True,
                      'traffic_verified': False}))


if __name__ == '__main__':
    main()
