import concurrent.futures
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fetch_piece(directory, start, end, total, config):
    target = directory / f'{start:012}-{end:012}.part'
    headers = target.with_suffix('.headers')
    temporary = target.with_suffix('.tmp')
    if target.exists():
        require(target.stat().st_size == end - start + 1, 'Incomplete saved range')
        return target
    for attempt in range(3):
        result = subprocess.run(['/usr/bin/curl', '--disable', '--proto', '=https', '--fail', '--silent',
                                 '--max-time', '180', '--range', f'{start}-{end}', '--max-filesize', str(end-start+1),
                                 '--dump-header', str(headers), '--output', str(temporary), '--config', '-'],
                                input=config, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            block = headers.read_bytes().lower().replace(b'\r\n', b'\n').strip().split(b'\n\n')[-1]
            lines = block.splitlines()
            require(lines and lines[0].split()[1] == b'206' and
                    f'content-range: bytes {start}-{end}/{total}'.encode() in lines,
                    'Remote response does not match the requested byte range')
            require(temporary.stat().st_size == end-start+1, 'Remote range length differs')
            temporary.rename(target)
            headers.unlink()
            return target
        time.sleep(attempt+1)
    raise ValueError(f'Range download did not complete at offset {start}')


def resume(directory, total, expected, config):
    require(directory == directory.resolve(strict=True) and directory.stat().st_uid == 0 and
            directory.stat().st_mode & 0o077 == 0, 'Expected private root-controlled transfer directory')
    require(re.fullmatch('[a-f0-9]{64}', expected) and 0 < total < 2**31, 'Invalid artifact identity')
    original = directory / 'artifact.zip'
    require(original.is_file() and not original.is_symlink(), 'Missing interrupted archive')
    start = original.stat().st_size
    require(0 < start < total, 'Expected an incomplete prefix')
    pieces = directory / f'ranges-{start}'
    pieces.mkdir(mode=0o700, exist_ok=True)
    require(not pieces.is_symlink(), 'Invalid range directory')
    stride = 8 * 1024**2
    ranges = [(offset, min(total-1, offset+stride-1)) for offset in range(start,total,stride)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch_piece, pieces, first, last, total, config) for first,last in ranges]
        ordered = [future.result() for future in futures]
    assembled = pieces / 'assembled.zip'
    with assembled.open('wb') as output:
        for path in [original, *ordered]:
            with path.open('rb') as stream:
                shutil.copyfileobj(stream, output, 1024**2)
        output.flush()
        os.fsync(output.fileno())
    with assembled.open('rb') as stream:
        require(assembled.stat().st_size == total and hashlib.file_digest(stream,'sha256').hexdigest() == expected,
                'Reassembled archive differs from GitHub artifact digest')
    assembled.chmod(0o400)
    os.replace(assembled,original)
    print(f'Archive verified: {total} bytes, reused {start} bytes',flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    directory = Path(sys.argv[1])
    require(os.geteuid() == 0 and sys.flags.isolated, 'Use isolated root operator')
    require(directory == directory.resolve(strict=True) and directory.stat().st_uid == 0 and
            directory.stat().st_mode & 0o077 == 0, 'Expected private staging directory')
    previous = sys.argv[4]
    require(re.fullmatch(r'kit-hotfix-intake-[a-f0-9]{8}',previous), 'Invalid original intake unit')
    state = subprocess.check_output(['systemctl','show',previous,'-p','ActiveState','--value'],text=True).strip()
    require(state == 'failed', 'Only resume a terminal failed intake')
    config = sys.stdin.buffer.read(12001)
    match = re.fullmatch(rb'url = "(https://[^"\\\x00-\x20]+)"\n?',config)
    require(len(config) <= 12000 and match is not None,'Expected a single scoped HTTPS download URL')
    parsed = urlsplit(match[1].decode('ascii'))
    require(not parsed.username and not parsed.password and parsed.port in (None,443) and parsed.hostname and
            parsed.hostname.endswith(('.blob.core.windows.net','.actions.githubusercontent.com','.githubusercontent.com')),
            'Unexpected artifact storage endpoint')
    with (directory / '.range-intake.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        resume(directory,int(sys.argv[2]),sys.argv[3],config)
