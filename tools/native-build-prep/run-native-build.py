#!/usr/bin/env python3
"""Run the committed native gates and fresh artifact builder on a prepared VM."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile

CLEAN = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
         'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
         'GIT_TERMINAL_PROMPT': '0', 'PYTHONDONTWRITEBYTECODE': '1'}
BUNDLE = '/usr/lib/kit-native-php84-8.4.23-20260922/bin/'


def execute(argv, destination):
    with destination.open('xb') as log:
        result = subprocess.run([str(value) for value in argv], env=CLEAN, cwd='/',
                                stdout=log, stderr=subprocess.STDOUT, timeout=4 * 60 * 60)
    if result.returncode:
        raise ValueError('Native stage failed; inspect the private log ' + destination.name)
    return destination


def write(path, body):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(body, stream, sort_keys=True, indent=2)
        stream.write('\n')
    path.chmod(0o400)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preparation', required=True, type=Path)
    parser.add_argument('--retained-evidence', required=True, type=Path)
    parser.add_argument('--retained-proof-sha256', required=True)
    parser.add_argument('--composer-phar', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0 or Path('/opt/apps/kit-direct-releases').exists() or Path('/home/frappe/frappe-bench').exists():
        raise ValueError('Use a separate root-owned Linux build VM')
    receipt = args.retained_evidence / 'retained-native.json'
    if sha256(receipt) != args.retained_proof_sha256:
        raise ValueError('Retained evidence differs from the independent production pin')
    portability = json.loads((args.preparation / 'portability.json').read_text())
    if portability['status'] != 'portable_runtime_verified':
        raise ValueError('Exact source/runtime portability must pass first')
    source = args.preparation / 'source'
    args.output.mkdir(mode=0o700)
    for name in ('staging', 'artifacts', 'logs'):
        (args.output / name).mkdir(mode=0o700)
    log = args.output / 'logs'
    release = ['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-release.py']
    builder = ['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-build.py']
    toolchain_path = execute([*release, 'inspect-toolchain', '--php-bin', BUNDLE + 'php8.4',
                             '--composer-phar', args.composer_phar], log / 'toolchain.json')
    frontend_path = execute([*builder, 'inspect-frontend', '--node-bin', '/usr/bin/node',
                            '--npm-cli', '/usr/bin/npm'], log / 'frontend.json')
    toolchain = json.loads(toolchain_path.read_text())
    frontend = json.loads(frontend_path.read_text())
    shared = {
        'source': {'root': str(source), **{key: portability[key] for key in
                   ('final_sha', 'final_tree', 'current_sha', 'v8_sha')}},
        'runtime': {'php_bin': BUNDLE + 'php8.4', 'fpm_bin': BUNDLE + 'php-fpm8.4',
                    'sha256': portability['runtime_sha256']},
        'toolchain': {'composer_phar': str(args.composer_phar), 'sha256': toolchain['toolchain_sha256']},
        'temporary_parent': str(args.output / 'staging'),
    }
    gates = {**shared, 'format': 'kit-v8-native-build-only-spec-v1',
             'retained_proof': str(receipt), 'retained_proof_sha256': args.retained_proof_sha256,
             'evidence_dir': str(args.output / 'gates')}
    gate_spec = args.output / 'gates.spec.json'
    write(gate_spec, gates)
    print('Running all committed native build-only gates.', flush=True)
    execute([*release, 'plan-build-only', '--spec', gate_spec], log / 'gates-plan.json')
    execute([*release, 'run-build-only', '--spec', gate_spec], log / 'gates-run.json')
    gate_proof = args.output / 'gates/native-build-only-gates.proof.json'
    execute([*release, 'validate-build-only', '--proof', gate_proof, '--source-root', source,
             '--runtime-sha256', portability['runtime_sha256'],
             '--retained-proof-sha256', args.retained_proof_sha256], log / 'gates-validation.json')
    artifact = args.output / 'artifacts' / ('v8-' + portability['final_sha'])
    build = {**shared, 'format': 'kit-v8-native-production-build-spec-v1',
             'frontend': {'node_bin': '/usr/bin/node', 'npm_cli': '/usr/bin/npm',
                          'sha256': frontend['frontend_sha256']},
             'gates_proof': str(gate_proof), 'retained_proof_sha256': args.retained_proof_sha256,
             'artifact_dir': str(artifact), 'evidence_dir': str(args.output / 'production-evidence')}
    build_spec = args.output / 'build.spec.json'
    write(build_spec, build)
    print('Building fresh locked production dependencies and frontend assets.', flush=True)
    execute([*builder, 'plan', '--spec', build_spec], log / 'build-plan.json')
    execute([*builder, 'run', '--spec', build_spec], log / 'build-run.json')
    proof = args.output / 'production-evidence/native-build.proof.json'
    execute([*builder, 'validate', '--proof', proof, '--artifact-dir', artifact,
             '--source-root', source, '--runtime-sha256', portability['runtime_sha256'],
             '--retained-proof-sha256', args.retained_proof_sha256,
             '--gates-proof-sha256', sha256(gate_proof)], log / 'build-validation.json')
    archive_path = args.output / ('native-release-' + portability['final_sha'] + '.tar.gz')
    with tarfile.open(archive_path, 'x:gz', format=tarfile.PAX_FORMAT) as archive:
        for name in ('artifacts', 'gates', 'production-evidence'):
            archive.add(args.output / name, arcname=name, recursive=True)
    summary = {'format': 'kit-native-build-transfer-v1', 'final_sha': portability['final_sha'],
               'runtime_sha256': portability['runtime_sha256'],
               'retained_proof_sha256': args.retained_proof_sha256,
               'gates_proof_sha256': sha256(gate_proof), 'build_proof_sha256': sha256(proof),
               'archive': archive_path.name, 'archive_sha256': sha256(archive_path),
               'production_artifact_verified': True, 'deployment_verified': False}
    write(args.output / 'transfer.json', summary)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        raise SystemExit('Native build stopped: ' + str(error))
