import hashlib
import os
import re
import sys
from pathlib import Path


def identity(version, inventory):
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', version):
        raise ValueError('Missing or invalid hosted runner image version')
    return version + ':' + hashlib.sha256(inventory).hexdigest()


def verify(expected, actual):
    if actual != expected:
        raise ValueError(f'Runner baseline mismatch: intake={expected}, current={actual}')


def allocate(expected, actual, last):
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+:[0-9a-f]{64}', expected):
        raise ValueError('Missing or invalid intake identity')
    if last not in ('true', 'false'):
        raise ValueError('Missing allocation policy')
    if expected != actual:
        print(f'Not admitting runner: intake={expected}, current={actual}')
        if last == 'true':
            verify(expected, actual)
        return 'false'
    return 'true'


if __name__ == '__main__':
    current = identity(os.environ.get('ImageVersion', ''), Path('/var/lib/dpkg/status').read_bytes())
    if sys.argv[1:] == ['record']:
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('identity=' + current, file=output)
    elif sys.argv[1:] == ['check']:
        verify(os.environ['INTAKE_BASELINE'], current)
    elif sys.argv[1:] == ['allocate']:
        match = allocate(os.environ['INTAKE_BASELINE'], current, os.environ['LAST_ALLOCATION'])
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('match=' + match, file=output)
    else:
        raise SystemExit('Expected record, check or allocate')
