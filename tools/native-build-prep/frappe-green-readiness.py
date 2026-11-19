import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import time


SHA = '70ca59a3e248da00a9dc62960600f6f42f2089db'
TREE_DIGEST = '0757f5e8b948907cc3fa798473aac226da22440dae723fc42c5af979639e1fe4'
SOURCE = Path('/home/frappe/releases/kit-pos') / SHA
BENCH = Path('/home/frappe/frappe-bench')
UNIT = 'kit-frappe-preview-' + SHA[:8]
SOCKET = Path('/run') / UNIT / 'web.sock'
SITES = {'multax.kit.africa': 200, 'demo.kit.africa': 200, 'ddamu.kit.africa': 503,
         'pma-validation.local': 503, 'erp.kit.africa': 200, 'tobi.kit.africa': 200,
         'jamissang.kit.africa': 200, 'jamissang.efris.kit.africa': 200}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def guard_ping(application):
    def guarded(environ, start_response):
        host = environ.get('HTTP_HOST')
        if (environ.get('REQUEST_METHOD') != 'GET' or environ.get('PATH_INFO') != '/api/method/ping'
                or host not in SITES or environ.get('HTTP_X_FRAPPE_SITE_NAME') != host
                or any(environ.get(key) for key in ('QUERY_STRING', 'HTTP_COOKIE', 'HTTP_AUTHORIZATION',
                                                     'HTTP_TRANSFER_ENCODING', 'HTTP_X_FRAPPE_COMMAND'))
                or environ.get('CONTENT_LENGTH') not in (None, '', '0')):
            start_response('403 Forbidden', [('Content-Length', '0')])
            return []

        def identify(status, headers, exc_info=None):
            return start_response(status, [*headers, ('X-Kit-Private-Probe', SHA)], exc_info)
        return application(environ, identify)
    return guarded


def post_worker_init(worker):
    import frappe
    import kit_pos
    from kit_pos.connector import bootstrap

    for module, target in ((kit_pos, SOURCE/'kit_pos/__init__.py'),
                           (bootstrap, SOURCE/'kit_pos/connector/bootstrap.py'),
                           (frappe, BENCH/'apps/frappe/frappe/__init__.py')):
        require(Path(module.__file__).resolve(strict=True) == target, 'Unexpected web worker import origin')
    worker.wsgi = guard_ping(worker.wsgi)


def verify_source(directory):
    require(directory.resolve(strict=True) == directory, 'Candidate is not canonical')
    rows = {}
    for parent, children, files in os.walk(directory):
        require(all(not (Path(parent)/name).is_symlink() for name in children), 'Unexpected package symlink')
        for name in files:
            path = Path(parent) / name
            mode = path.lstat().st_mode
            require(stat.S_ISREG(mode), 'Unexpected staged file type')
            data = path.read_bytes()
            oid = hashlib.sha1(b'blob ' + str(len(data)).encode() + bytes(1) + data).hexdigest()
            rows[path.relative_to(directory).as_posix()] = ['100755' if mode & 0o111 else '100644', oid]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(len(rows) == 2070 and digest == TREE_DIGEST, 'Staged tree differs from approved archive')


def probe(site, green=False, method='GET'):
    conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=10)
    try:
        if green:
            conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.sock.settimeout(10)
            conn.sock.connect(str(SOCKET))
        conn.request(method, '/api/method/ping', headers={'Host': site, 'X-Frappe-Site-Name': site})
        response = conn.getresponse()
        body = response.read(128 * 1024)
        require(response.status != 200 or json.loads(body).get('message') == 'pong', 'Unexpected ping payload')
        return response.status, response.getheader('X-Kit-Private-Probe')
    finally:
        conn.close()


def blue_pid():
    return int(subprocess.check_output(['supervisorctl', 'pid', 'frappe-bench-web:frappe-bench-frappe-web']))


def readiness():
    require(os.geteuid() == 0 and sys.flags.isolated, 'Use isolated root operator')
    original_pid = blue_pid()
    require(original_pid > 1 and (BENCH/'apps/kit_pos').resolve(strict=True) == BENCH/'apps/kit_pos',
            'Live topology has changed')
    mem = Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0]
    require(int(mem) > 1280*1024, 'Not enough headroom for a bounded private worker')
    state = subprocess.check_output(['systemctl', 'show', UNIT, '-p', 'LoadState', '--value'], text=True).strip()
    require(state == 'not-found' and not os.path.lexists(SOCKET.parent), 'Private probe unit already exists')
    verify_source(SOURCE)
    for site, expected in SITES.items():
        require(probe(site) == (expected, None), 'Live baseline changed: ' + site)
    base = ['/usr/bin/systemd-run', '--unit='+UNIT, '-p', 'User=frappe', '-p', 'Group=frappe',
            '-p', 'RuntimeDirectory='+UNIT, '-p', 'RuntimeDirectoryMode=0700', '-p', 'UMask=0077',
            '-p', 'PrivateTmp=yes', '-p', 'NoNewPrivileges=yes', '-p', 'ProtectSystem=strict',
            '-p', 'IPAddressDeny=any', '-p', 'IPAddressAllow=localhost', '-p', 'CPUQuota=70%',
            '-p', 'MemoryHigh=288M', '-p', 'MemoryMax=400M', '-p', 'MemorySwapMax=0',
            '-p', 'RuntimeMaxSec=240', '-p', 'TimeoutStopSec=40', '-p', 'WorkingDirectory='+str(BENCH/'sites'),
            '-p', 'ReadWritePaths='+str(BENCH/'logs'),
            '--setenv=PYTHONDONTWRITEBYTECODE=1', '--setenv=PYTHONPATH='+str(SOURCE)]
    for site in SITES:
        base += ['-p', 'ReadWritePaths=-'+str(BENCH/'sites'/site/'logs')]
    subprocess.run([*base, str(BENCH/'env/bin/gunicorn'), '-c', str(Path(__file__).resolve()),
                    '-b', 'unix:'+str(SOCKET), '-w', '1', '--preload', '-t', '120', '--graceful-timeout',
                    '30', 'frappe.app:application'], check=True)
    try:
        deadline = time.monotonic()+45
        while not SOCKET.exists() and time.monotonic() < deadline:
            if subprocess.run(['systemctl', 'is-active', '--quiet', UNIT]).returncode != 0:
                raise RuntimeError('Private worker exited before readiness')
            time.sleep(0.25)
        require(probe('multax.kit.africa', True, 'POST') == (403, None), 'Private request guard missing')
        result = {}
        for site, expected in SITES.items():
            status, identity = probe(site, True)
            require((status, identity) == (expected, SHA), 'Candidate response differs: '+site)
            result[site] = status
        require(blue_pid() == original_pid, 'Production web master changed during the check')
        print(json.dumps({'candidate': SHA, 'private_web': result, 'live_master_unchanged': True,
                          'write_guard_verified': True, 'traffic_switched': False}), flush=True)
    finally:
        subprocess.run(['systemctl', 'stop', UNIT], check=True)


if __name__ == '__main__':
    with open('/run/lock/kit-frappe-enterprise-release.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        readiness()
