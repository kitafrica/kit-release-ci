#!/usr/bin/env python3
"""Disposable CI diagnostics/preflight only; never a release or artifact receipt."""
import argparse
import base64
import hashlib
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


def write_test_install_environment(source):
    # Match the native gate's installed-app fixture using this disposable DB.
    # IsInstalled requires an environment file; never inherit or overwrite one.
    path = source / '.env'
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write('APP_ENV=testing\nDATABASE_URL=\nDB_CONNECTION=mysql\nDB_HOST=localhost\n'
                     'DB_PORT=3306\nDB_SOCKET=/run/mysqld/mysqld.sock\n'
                     'DB_DATABASE=kit_v8_diagnostic_test\nDB_USERNAME=root\nDB_PASSWORD=\n')
    path.chmod(0o600)


def validate_inventory(inventory, manifest, source, *, baseline=None):
    if inventory['source_sha'] != manifest['final_sha']:
        raise RuntimeError('Core file inventory must match the exact input source')
    files = inventory.get('files')
    if not isinstance(files, list) or not files or len(files) != len(set(files)):
        raise RuntimeError('Core file inventory is empty or duplicated')
    if baseline is not None:
        if set(inventory) != {'format', 'source_sha', 'source_tree', 'files', 'file_sha256'}:
            raise RuntimeError('Unsupported preflight inventory fields')
        if inventory['format'] != 'kit-native-core-preflight-v1' or inventory['source_tree'] != manifest['final_tree']:
            raise RuntimeError('Preflight must pin the exact input source tree')
        original = baseline['files']
        if len(original) != 62 or len(set(original)) != 62 or files[:62] != original or len(files) <= 62:
            raise RuntimeError('Preflight must preserve all 62 original files and include reviewed additions')
        if set(inventory['file_sha256']) != set(files):
            raise RuntimeError('Every preflight file must have exactly one reviewed blob pin')
    for name in files:
        path = source / name
        if (not isinstance(name, str) or not name.startswith('tests/') or '..' in Path(name).parts
                or Path(name).is_absolute() or not name.endswith('Test.php') or not path.is_file()
                or path.is_symlink() or any(parent.is_symlink() for parent in path.parents)):
            raise RuntimeError('Invalid core test inventory path')
        if baseline is not None and hashlib.sha256(path.read_bytes()).hexdigest() != inventory['file_sha256'][name]:
            raise RuntimeError('Preflight test bytes differ from the reviewed Git blob: ' + name)
    return files


def case_result(file, code, seconds, xml):
    row = {'file': file, 'exit_code': code, 'seconds': round(seconds, 2), 'status': 'failed'}
    if xml.is_file():
        try:
            tree = ET.parse(xml).getroot()
            cases = list(tree.iter('testcase'))
            identities = [(case.get('class'), case.get('name')) for case in cases]
            row.update(tests=len(cases), failures=len(list(tree.iter('failure'))),
                       errors=len(list(tree.iter('error'))), skipped=len(list(tree.iter('skipped'))))
            if code == 0 and cases and len(set(identities)) == len(identities) and not row['failures'] and not row['errors']:
                row['status'] = 'passed'
        except ET.ParseError:
            row['xml_incomplete'] = True
    else:
        row['xml_missing'] = True
    return row


def main():
    global OUTPUT, PRIVATE
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--worker', type=int)
    args = parser.parse_args()
    if args.preflight:
        OUTPUT = Path('/srv/kit-core-preflight')
        PRIVATE = WORK / 'preflight-private'
    if os.geteuid() != 0 or Path('/opt/apps/kit-direct-releases').exists() or Path('/home/frappe/frappe-bench').exists():
        raise RuntimeError('Diagnostics require a disposable root-owned CI runner')
    manifest = json.loads((REPO / '.github/native-laravel-inputs.json').read_text())
    baseline = json.loads((REPO / '.github/core-diagnostic-files.json').read_text())
    inventory = json.loads((REPO / '.github/core-preflight-files.json').read_text()) if args.preflight else baseline
    validate_inventory(inventory, manifest, SOURCE, baseline=baseline if args.preflight else None)
    observed = subprocess.check_output(['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=SOURCE, env=BASE, text=True).strip()
    if observed != inventory['source_sha']:
        raise RuntimeError('Wrong diagnostic source')
    if args.worker is not None:
        index = args.worker
        if not 0 <= index < len(inventory['files']):
            raise RuntimeError('Invalid core worker index')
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
    if args.preflight:
        # These existing suites require an explicit disposable-database opt-in.
        # The provider/host guards above and test-only database remain mandatory.
        env.update(KIT_DESKTOP_USERS_CONCURRENCY='1', KIT_DESKTOP_OPERATOR_CONCURRENCY='1')
    (PRIVATE / 'environment.json').write_text(json.dumps(env))
    (PRIVATE / 'environment.json').chmod(0o600)
    (PRIVATE / 'store-keyring.json').write_text(json.dumps({'active': 'diagnostic-test', 'keys': {
        'diagnostic-test': base64.b64encode(secrets.token_bytes(32)).decode()}}))
    (PRIVATE / 'store-keyring.json').chmod(0o600)
    for directory in ('storage/app', 'storage/logs', 'storage/framework/cache/data',
                      'storage/framework/sessions', 'storage/framework/views', 'bootstrap/cache'):
        (SOURCE / directory).mkdir(parents=True, exist_ok=True)
    write_test_install_environment(SOURCE)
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
    case_runtime = 600 if args.preflight else 300
    for index, file in enumerate(inventory['files']):
        started = time.monotonic()
        unit = ('kit-core-preflight-%03d.service' if args.preflight else 'kit-core-diagnostic-%03d.service') % index
        worker = [*(['--preflight'] if args.preflight else []), '--worker', str(index)]
        code = run(['/usr/bin/systemd-run', '--wait', '--pipe', '--unit=' + unit,
                    '-p', 'MemoryMax=2G', '-p', 'MemorySwapMax=0', '-p', 'CPUQuota=75%', '-p', 'TasksMax=192',
                    '-p', 'RuntimeMaxSec=' + str(case_runtime),
                    '-p', 'TimeoutStopSec=10', '-p', 'KillMode=control-group',
                    '/usr/bin/python3', '-I', '-S', Path(__file__), *worker],
                   'case-%03d.log' % index, timeout=case_runtime + 60, required=False)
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
        row = case_result(file, code, time.monotonic() - started, OUTPUT / ('case-%03d.xml' % index))
        results.append(row)
        (OUTPUT / 'diagnostic-results.json').write_text(json.dumps({'scope': 'focused_preflight' if args.preflight else 'diagnostics_only',
            'source_sha': observed, 'source_tree': manifest['final_tree'], 'production_artifact_verified': False,
            'deployment_verified': False, 'expected_files': len(inventory['files']), 'cases': results}, indent=2))
        print(json.dumps(row), flush=True)
    if args.preflight:
        failures = sum(row['status'] != 'passed' for row in results)
        print(json.dumps({'scope': 'focused_preflight', 'source_sha': observed,
            'expected_files': len(inventory['files']), 'completed_files': len(results), 'failed_files': failures,
            'production_artifact_verified': False, 'deployment_verified': False}), flush=True)
        if failures or len(results) != len(inventory['files']):
            raise SystemExit('Focused core preflight failed; do not start the production build')
        print('Focused core preflight passed; all full native production gates remain required.', flush=True)
        return
    # Diagnostic completion is not a test pass: the result explicitly lists failures.
    print('Diagnostic collection complete; no release proof or production artifact was created.', flush=True)


if __name__ == '__main__':
    main()
