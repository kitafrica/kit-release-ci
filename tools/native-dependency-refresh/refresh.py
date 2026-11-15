#!/usr/bin/env python3
"""Propose only a security-patched lockfile; never issue a release receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path('/srv/kit-native-preparation')
SOURCE = ROOT / 'source'
BASE_SHA = 'eb266ba73dacfa2a6dc41851fbec1673badd3fe0'
PHP = '/usr/lib/kit-native-php84-8.4.23-20260922/bin/php8.4'
TARGETS = {'laravel/framework': '13.40.0', 'phpseclib/phpseclib': '3.0.58',
           'symfony/filesystem': '7.4.23', 'symfony/http-foundation': '7.4.23',
           'symfony/http-kernel': '7.4.23', 'symfony/routing': '7.4.23', 'symfony/yaml': '7.4.23',
           # This is Laravel 13.40's minimum requirement; the old lock has 0.3.21.
           'laravel/prompts': '0.3.25'}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, mode=0o755)
    state = ROOT / 'dependency-refresh'
    state.mkdir(mode=0o700)
    home = state / 'composer-home'
    home.mkdir(mode=0o700)
    (home / 'config.json').write_text(json.dumps({'config': {'allow-plugins': {'wikimedia/composer-merge-plugin': True}}}) + '\n')
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
           'COMPOSER_HOME': str(home), 'COMPOSER_CACHE_DIR': str(state / 'cache'),
           'COMPOSER_IPRESOLVE': '4', 'COMPOSER_MAX_PARALLEL_HTTP': '4', 'COMPOSER_NO_INTERACTION': '1',
           'COMPOSER_ALLOW_SUPERUSER': '1'}
    command = [PHP, str(ROOT / 'toolchain/composer.phar')]
    identity = subprocess.run(['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=SOURCE,
                              env=env, capture_output=True, text=True, check=True)
    assert identity.stdout.strip() == BASE_SHA, 'Proposal source is not the reviewed combined candidate'
    before = json.loads((SOURCE / 'composer.lock').read_text())
    old = {row['name']: row['version'] for row in before['packages'] + before.get('packages-dev', [])}
    assert old['wikimedia/composer-merge-plugin'].lstrip('v') == '2.1.0', 'Unreviewed merge plugin version'
    assert not (SOURCE / 'vendor').exists(), 'Only the pristine source may be used for this proposal'
    original_manifest = sha(SOURCE / 'composer.json')
    original_lock = sha(SOURCE / 'composer.lock')

    def run(arguments, log):
        with (args.output / log).open('wb') as output:
            result = subprocess.run([*command, *arguments], cwd=SOURCE, env=env,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=1200)
        if result.returncode:
            raise ValueError('Dependency proposal stopped; inspect ' + log)

    run(['--no-plugins', 'global', 'require', 'wikimedia/composer-merge-plugin:2.1.0', '--no-scripts',
         '--no-interaction', '--no-progress', '--prefer-dist'], '01-reviewed-merge-plugin.log')
    reviewed_plugin = next(row for row in before['packages']
                           if row['name'] == 'wikimedia/composer-merge-plugin')
    installed_plugin = next(row for row in json.loads((home / 'composer.lock').read_text())['packages']
                            if row['name'] == 'wikimedia/composer-merge-plugin')
    for key in ('version', 'source', 'dist'):
        assert installed_plugin[key] == reviewed_plugin[key], 'Merge plugin differs from its reviewed lock entry'
    run(['update', *[name + ':' + version for name, version in TARGETS.items()],
         '--with-all-dependencies', '--minimal-changes', '--no-install', '--no-scripts',
         '--no-interaction', '--no-progress'], '02-security-update.log')
    assert sha(SOURCE / 'composer.json') == original_manifest, 'Application manifest unexpectedly changed'
    run(['--no-plugins', '--no-scripts', 'validate', '--strict', '--no-check-publish',
         '--no-interaction'], '03-validation.log')
    run(['--no-plugins', '--no-scripts', 'audit', '--locked', '--format=json',
         '--no-interaction'], '04-audit.json')
    after = json.loads((SOURCE / 'composer.lock').read_text())
    new = {row['name']: row['version'] for row in after['packages'] + after.get('packages-dev', [])}
    for name, version in TARGETS.items():
        assert new[name].lstrip('v') == version, 'Solver did not keep the reviewed security target'
    changed = [{'name': name, 'before': old.get(name), 'after': new.get(name)}
               for name in sorted(set(old) | set(new)) if old.get(name) != new.get(name)]
    assert {row['name'] for row in changed} == set(TARGETS), 'Solver changed packages outside the reviewed scope'
    shutil.copyfile(SOURCE / 'composer.lock', args.output / 'composer.lock')
    intake = ROOT / 'dependency-inputs.json'
    if not intake.exists():
        intake = ROOT / 'portability.json'
    shutil.copyfile(intake, args.output / 'input-evidence.json')
    result = {'format': 'kit-native-dependency-proposal-v1', 'status': 'proposed_with_clean_audit',
              'base_source': BASE_SHA,
              'composer_json_sha256': original_manifest, 'old_lock_sha256': original_lock,
              'new_lock_sha256': sha(SOURCE / 'composer.lock'), 'changes': changed,
              'production_artifact_verified': False, 'deployment_verified': False}
    (args.output / 'proposal.json').write_text(json.dumps(result, indent=2) + '\n')
    for path in args.output.iterdir():
        path.chmod(0o644)
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, AssertionError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
