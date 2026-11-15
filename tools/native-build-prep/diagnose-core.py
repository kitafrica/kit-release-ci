#!/usr/bin/env python3
"""Disposable CI diagnostics only. Never emits a release or artifact receipt."""
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[2]
WORK = Path('/srv/kit-native-preparation')
SOURCE = WORK / 'source'
OUTPUT = Path('/srv/kit-core-diagnostics')
PRIVATE = WORK / 'diagnostic-private'
PHP = '/usr/lib/kit-native-php84-8.4.23-20260922/bin/php8.4'
COMPOSER = WORK / 'toolchain/composer.phar'
BASE = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
        'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_TERMINAL_PROMPT': '0', 'PYTHONDONTWRITEBYTECODE': '1'}


def run(argv, name, env=BASE, timeout=900, required=True):
    with (OUTPUT / name).open('xb') as log:
        try:
            result = subprocess.run([str(v) for v in argv], cwd=SOURCE, env=env,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            if required:
                raise RuntimeError('Diagnostic setup timed out: ' + name) from None
            log.write(b'\nDiagnostic command exceeded its host timeout.\n')
            return 124
    if required and result.returncode:
        raise RuntimeError('Diagnostic setup failed: ' + name)
    return result.returncode


def environment():
    return json.loads((PRIVATE / 'environment.json').read_text())


def main():
    if os.geteuid() != 0 or Path('/opt/apps/kit-direct-releases').exists() or Path('/home/frappe/frappe-bench').exists():
        raise RuntimeError('Diagnostics require a disposable root-owned CI runner')
    manifest = json.loads((REPO / '.github/native-laravel-inputs.json').read_text())
    inventory = json.loads((REPO / '.github/core-diagnostic-files.json').read_text())
    if inventory['source_sha'] != manifest['final_sha']:
        raise RuntimeError('Diagnostic file inventory must match the exact input source')
    observed = subprocess.check_output(['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=SOURCE, env=BASE, text=True).strip()
    if observed != inventory['source_sha']:
        raise RuntimeError('Wrong diagnostic source')
    if len(sys.argv) == 3 and sys.argv[1] == 'worker':
        index = int(sys.argv[2])
        file = inventory['files'][index]
        if not file.startswith('tests/') or '..' in Path(file).parts or not (SOURCE / file).is_file():
            raise RuntimeError('Invalid diagnostic test file')
        command = [PHP, '-d', 'memory_limit=-1', 'vendor/bin/phpunit', '--do-not-cache-result',
                   '--colors=never', '--log-junit', str(OUTPUT / ('case-%03d.xml' % index)),
                   '--log-events-text', str(OUTPUT / ('case-%03d.events.log' % index)), file]
        os.chdir(SOURCE)
        os.execve(PHP, command, environment())
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Diagnostics can run only in Actions')
    OUTPUT.mkdir(mode=0o755)
    PRIVATE.mkdir(mode=0o700)
    (PRIVATE / 'temporary').mkdir(mode=0o700)
    (PRIVATE / 'bin').mkdir(mode=0o700)
    (PRIVATE / 'bin/php').symlink_to(PHP)
    env = {**BASE, 'PATH': str(PRIVATE / 'bin') + ':' + BASE['PATH'],
           'APP_ENV': 'testing', 'APP_KEY': 'base64:' + base64.b64encode(secrets.token_bytes(32)).decode(),
           'DB_CONNECTION': 'mysql', 'DB_HOST': 'localhost', 'DB_PORT': '3306',
           'DB_SOCKET': '/run/mysqld/mysqld.sock', 'DB_DATABASE': 'kit_v8_diagnostic_test',
           'DATABASE_URL': '', 'DB_USERNAME': 'root', 'DB_PASSWORD': '', 'KIT_ALLOW_AUTOMATED_TEST_DATABASE': '1',
           'CACHE_DRIVER': 'array', 'CACHE_STORE': 'array', 'SESSION_DRIVER': 'array',
           'QUEUE_CONNECTION': 'sync', 'MAIL_MAILER': 'array', 'TELESCOPE_ENABLED': 'false', 'BCRYPT_ROUNDS': '4',
           'MOBILE_EFRIS_FDN_CLAIM_KEY': 'kit-diagnostic-test-only-fdn-key-v1', 'MOBILE_EFRIS_FDN_PREVIOUS_CLAIM_KEYS': '',
           'SALE_FINANCIAL_EVIDENCE_KEY_VERSION': 'diagnostic-test-v1',
           'SALE_FINANCIAL_EVIDENCE_AUDIT_KEY': 'base64:' + base64.b64encode(secrets.token_bytes(32)).decode(),
           'APP_CONFIG_CACHE': str(PRIVATE / 'config.php'), 'KIT_TEST_TMPDIR': str(PRIVATE / 'temporary'),
           'PASSPORT_PRIVATE_KEY': str(PRIVATE / 'passport-private.key'),
           'PASSPORT_PUBLIC_KEY': str(PRIVATE / 'passport-public.key'),
           'KIT_MOBILE_STORE_EXTERNAL_KEYRING_PATH': str(PRIVATE / 'store-keyring.json'),
           'HMS_DEMO_SEED_DATABASE': 'kit_v8_diagnostic_test', 'COMPOSER_ALLOW_SUPERUSER': '1',
           'COMPOSER_HOME': str(PRIVATE / 'composer-home'), 'COMPOSER_IPRESOLVE': '4'}
    (PRIVATE / 'environment.json').write_text(json.dumps(env))
    (PRIVATE / 'environment.json').chmod(0o600)
    (PRIVATE / 'store-keyring.json').write_text(json.dumps({'active': 'diagnostic-test', 'keys': {
        'diagnostic-test': base64.b64encode(secrets.token_bytes(32)).decode()}}))
    (PRIVATE / 'store-keyring.json').chmod(0o600)
    for directory in ('storage/app', 'storage/logs', 'storage/framework/cache/data',
                      'storage/framework/sessions', 'storage/framework/views', 'bootstrap/cache'):
        (SOURCE / directory).mkdir(parents=True, exist_ok=True)
    run(['/usr/bin/openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', env['PASSPORT_PRIVATE_KEY']], '01-key.log')
    run(['/usr/bin/openssl', 'pkey', '-in', env['PASSPORT_PRIVATE_KEY'], '-pubout', '-out', env['PASSPORT_PUBLIC_KEY']], '02-public-key.log')
    Path(env['PASSPORT_PRIVATE_KEY']).chmod(0o600)
    Path(env['PASSPORT_PUBLIC_KEY']).chmod(0o600)
    for name, arguments in [('03-validate.log', ['--no-plugins', '--no-scripts', 'validate', '--strict', '--no-check-publish']),
                            ('04-audit.log', ['--no-plugins', '--no-scripts', 'audit', '--locked', '--no-interaction']),
                            ('05-install.log', ['install', '--no-scripts', '--no-interaction', '--no-progress', '--prefer-dist']),
                            ('06-autoload.log', ['dump-autoload', '--no-scripts', '--optimize', '--no-interaction'])]:
        run([PHP, COMPOSER, *arguments], name, env)
    run(['/usr/bin/systemctl', 'start', 'mariadb.service'], '07-database-start.log')
    run(['/usr/bin/mariadb', '--no-defaults', '--protocol=socket', '--socket=/run/mysqld/mysqld.sock', '-uroot',
         '-e', 'CREATE DATABASE kit_v8_diagnostic_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci'], '08-database-create.log')
    run([PHP, 'artisan', 'package:discover', '--no-interaction'], '09-discovery.log', env)
    run([PHP, 'artisan', 'migrate:fresh', '--seed', '--force', '--no-interaction'], '10-migrations.log', env)
    run([PHP, 'artisan', 'db:seed', '--class=Database\\Seeders\\DummyBusinessSeeder', '--force', '--no-interaction'], '11-seed.log', env)
    # The native QA initializer requires its private namespace/socket guard.
    # This separate diagnostic job uses fresh standard seeds only and never
    # claims native-gate equivalence or overrides that initializer's guard.
    results = []
    for index, file in enumerate(inventory['files']):
        started = time.monotonic()
        unit = 'kit-core-diagnostic-%03d.service' % index
        code = run(['/usr/bin/systemd-run', '--wait', '--pipe', '--unit=' + unit,
                    '-p', 'MemoryMax=2G', '-p', 'MemorySwapMax=0', '-p', 'CPUQuota=75%', '-p', 'TasksMax=192',
                    '-p', 'RuntimeMaxSec=300', '-p', 'TimeoutStopSec=10', '-p', 'KillMode=control-group',
                    '/usr/bin/python3', '-I', '-S', Path(__file__), 'worker', str(index)],
                   'case-%03d.log' % index, timeout=360, required=False)
        row = {'file': file, 'exit_code': code, 'seconds': round(time.monotonic() - started, 2)}
        # Default systemd collection retains FAILED units. Do not --collect:
        # an OOM result must survive long enough to record its actual cause.
        run(['/usr/bin/systemctl', 'show', unit, '--property=Result,ExecMainCode,ExecMainStatus,MemoryPeak,CPUUsageNSec,MemoryMax,MemorySwapMax,TasksMax,RuntimeMaxUSec'],
            'case-%03d.unit.log' % index, required=False)
        run(['/usr/bin/journalctl', '--no-pager', '-u', unit, '-n', '30', '-o', 'short-iso'],
            'case-%03d.journal.log' % index, required=False)
        subprocess.run(['/usr/bin/systemctl', 'stop', unit], env=BASE, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, check=False)
        subprocess.run(['/usr/bin/systemctl', 'reset-failed', unit], env=BASE, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10, check=False)
        xml = OUTPUT / ('case-%03d.xml' % index)
        if xml.is_file():
            try:
                tree = ET.parse(xml).getroot()
                row['tests'] = len(tree.findall('.//testcase'))
                row['failures'] = len(tree.findall('.//failure'))
                row['errors'] = len(tree.findall('.//error'))
            except ET.ParseError:
                row['xml_incomplete'] = True
        results.append(row)
        (OUTPUT / 'diagnostic-results.json').write_text(json.dumps({'scope': 'diagnostics_only',
            'source_sha': observed, 'production_artifact_verified': False, 'deployment_verified': False, 'cases': results}, indent=2))
        print(json.dumps(row), flush=True)
    # Diagnostic completion is not a test pass: the result explicitly lists failures.
    print('Diagnostic collection complete; no release proof or production artifact was created.', flush=True)


if __name__ == '__main__':
    main()
