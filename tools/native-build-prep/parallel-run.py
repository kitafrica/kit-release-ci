#!/usr/bin/env python3
"""CI transport only; committed native tools own worker and release authority."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tarfile

HERE = Path(__file__).resolve().parent
OUTPUT = Path('/srv/kit-native-parallel')


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), HERE / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


CI, RUN = module('ci-run'), module('run-native-build')


def require(value, message):
    if not value:
        raise ValueError(message)


def qualification():
    run, attempt = os.environ.get('GITHUB_RUN_ID', ''), os.environ.get('GITHUB_RUN_ATTEMPT', '')
    require(run.isdecimal() and attempt.isdecimal(), 'Exact workflow invocation is required')
    return run + ':' + attempt + ':' + RUN.sha256(CI.REPO / '.github/native-laravel-inputs.json')


def prepare():
    require(os.geteuid() == 0 and os.environ.get('GITHUB_ACTIONS') == 'true'
            and not Path('/opt/apps/kit-direct-releases').exists()
            and not Path('/home/frappe/frappe-bench').exists(), 'Use an isolated disposable CI VM')
    value = CI.inputs()
    portability = json.loads((CI.WORK / 'portability.json').read_text())
    require(portability['status'] == 'portable_runtime_verified'
            and all(portability[key] == value[key] for key in
                    ('final_sha', 'final_tree', 'current_sha', 'v8_sha', 'runtime_sha256')),
            'Exact source/runtime portability must pass first')
    source = CI.WORK / 'source'
    OUTPUT.mkdir(mode=0o700)
    for name in ('staging', 'logs'):
        (OUTPUT / name).mkdir(mode=0o700)
    release = ['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-release.py']
    builder = ['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-build.py']
    parallel = ['/usr/bin/python3', '-I', '-S', source / 'deploy/production/kit-v8-native-parallel.py']
    toolchain_path = RUN.execute([*release, 'inspect-toolchain', '--php-bin', RUN.BUNDLE + 'php8.4',
        '--composer-phar', CI.WORK / 'toolchain/composer.phar'], OUTPUT / 'logs/toolchain.json')
    toolchain = json.loads(toolchain_path.read_text())
    shared = {'source': {'root': str(source), **{key: portability[key] for key in
                          ('final_sha', 'final_tree', 'current_sha', 'v8_sha')}},
              'runtime': {'php_bin': RUN.BUNDLE + 'php8.4', 'fpm_bin': RUN.BUNDLE + 'php-fpm8.4',
                          'sha256': value['runtime_sha256']},
              'toolchain': {'composer_phar': str(CI.WORK / 'toolchain/composer.phar'),
                            'sha256': toolchain['toolchain_sha256']},
              'temporary_parent': str(OUTPUT / 'staging')}
    return value, shared, release, builder, parallel


def pack_worker(task, directory, destination):
    destination.mkdir(mode=0o700)
    archive_path = destination / ('worker-' + task + '.tar')
    with tarfile.open(archive_path, 'x', format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(directory.iterdir()):
            require(path.is_file() and not path.is_symlink(), 'Unexpected worker evidence entry')
            archive.add(path, arcname=path.name, recursive=False)
    RUN.write(destination / 'transport.json', {'format': 'kit-native-worker-transport-v1',
              'qualification': qualification(), 'task': task, 'archive': archive_path.name,
              'archive_sha256': RUN.sha256(archive_path)})


def import_worker(directory, target, task, names):
    value = json.loads((directory / 'transport.json').read_text())
    require(set(value) == {'format', 'qualification', 'task', 'archive', 'archive_sha256'}
            and value['format'] == 'kit-native-worker-transport-v1'
            and value['task'] == task and value['qualification'] == qualification()
            and value['archive'] == 'worker-' + task + '.tar', 'Wrong worker transport identity')
    archive_path = directory / value['archive']
    require(not archive_path.is_symlink() and RUN.sha256(archive_path) == value['archive_sha256'],
            'Worker transport bytes differ')
    target.mkdir(mode=0o700)
    with tarfile.open(archive_path, 'r:') as archive:
        members = archive.getmembers()
        require(len(members) == len(names) and {member.name for member in members} == set(names),
                'Worker archive contains missing, duplicate or foreign evidence')
        require(sum(member.size for member in members) <= 512 * 1024 * 1024, 'Worker evidence exceeds its bound')
        for member in members:
            require(member.isfile() and not member.issym() and not member.islnk()
                    and member.uid == member.gid == 0 and member.mode == 0o400
                    and 0 < member.size <= 128 * 1024 * 1024, 'Unsafe worker archive member')
            with archive.extractfile(member) as source, (target / member.name).open('xb') as output:
                shutil.copyfileobj(source, output)
            (target / member.name).chmod(0o400)
    target.chmod(0o500)


def worker(task):
    value, shared, _, _, parallel = prepare()
    spec = {**shared, 'format': 'kit-v8-native-build-only-spec-v1',
            'retained_proof': str(CI.WORK / 'retained/retained-native.json'),
            'retained_proof_sha256': value['retained_proof_sha256'],
            'evidence_dir': str(OUTPUT / 'evidence')}
    RUN.write(OUTPUT / 'worker.spec.json', spec)
    RUN.execute([*parallel, 'worker', '--spec', OUTPUT / 'worker.spec.json', '--task', task,
                 '--qualification', qualification()], OUTPUT / 'logs/worker.log')
    pack_worker(task, OUTPUT / 'evidence', OUTPUT / 'transfer')


def final(directory):
    value, shared, release, builder, parallel = prepare()
    source = CI.WORK / 'source'
    loader = importlib.util.spec_from_file_location('native_parallel', source / 'deploy/production/kit-v8-native-parallel.py')
    P = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(P)
    expected = {'native-worker-' + task + '-' + os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT']
                for task in P.TASKS}
    require({path.name for path in directory.iterdir()} == expected, 'Whole required worker artifact set differs')
    imported = OUTPUT / 'workers'
    imported.mkdir(mode=0o700)
    for task in P.TASKS:
        name = 'native-worker-' + task + '-' + os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT']
        import_worker(directory / name, imported / task, task,
                      (*P.logs_for(task), *P.G.RECORDS, 'native-gates.manifest.json', P.WORKER_PROOF))
    gate_proof = OUTPUT / 'gates/native-build-only-gates.proof.json'
    RUN.execute([*parallel, 'aggregate', '--directory', imported, '--output', gate_proof.parent,
                 '--source-root', source, '--runtime-sha256', value['runtime_sha256'],
                 '--retained-proof-sha256', value['retained_proof_sha256'], '--qualification', qualification()],
                OUTPUT / 'logs/aggregate.json')
    RUN.execute([*release, 'validate-build-only', '--proof', gate_proof, '--source-root', source,
                 '--runtime-sha256', value['runtime_sha256'],
                 '--retained-proof-sha256', value['retained_proof_sha256']], OUTPUT / 'logs/gates-validation.json')
    build_artifact(value, shared, builder, source, gate_proof)


def build_artifact(value, shared, builder, source, gate_proof):
    if gate_proof is None:
        check_export_source(source, value['final_sha'])
    frontend_path = RUN.execute([*builder, 'inspect-frontend', '--node-bin', '/usr/bin/node',
                                 '--npm-cli', '/usr/bin/npm'], OUTPUT / 'logs/frontend.json')
    frontend = json.loads(frontend_path.read_text())
    (OUTPUT / 'artifacts').mkdir(mode=0o700)
    artifact = OUTPUT / 'artifacts' / ('v8-' + value['final_sha'])
    spec = {**shared, 'format': 'kit-v8-native-production-build-spec-v1',
            'frontend': {'node_bin': '/usr/bin/node', 'npm_cli': '/usr/bin/npm', 'sha256': frontend['frontend_sha256']},
            'gates_proof': str(gate_proof), 'retained_proof_sha256': value['retained_proof_sha256'],
            'artifact_dir': str(artifact), 'evidence_dir': str(OUTPUT / 'production-evidence')}
    if gate_proof is None:
        del spec['gates_proof']
        spec['format'] = 'kit-v8-native-direct-build-spec-v1'
    RUN.write(OUTPUT / 'build.spec.json', spec)
    if gate_proof is None:
        RUN.execute([*builder, 'run-direct', '--spec', OUTPUT / 'build.spec.json'], OUTPUT / 'logs/build-run.json')
        receipt = OUTPUT / 'production-evidence/native-direct-build.receipt.json'
        record = json.loads(receipt.read_bytes())
        require(record['format'] == 'kit-v8-native-direct-build-v1' and record['status'] == 'direct_artifact_built'
                and record['tests_qualified'] is False and record['deployment_verified'] is False
                and record['gates_proof_sha256'] is None and record['source']['final_sha'] == value['final_sha']
                and record['source']['final_tree'] == value['final_tree'], 'Direct receipt does not match the candidate')
        archive_path = OUTPUT / ('native-direct-' + value['final_sha'] + '.tar.gz')
        with tarfile.open(archive_path, 'x:gz', format=tarfile.PAX_FORMAT) as archive:
            for name in ('artifacts', 'production-evidence'):
                archive.add(OUTPUT / name, arcname=name)
        RUN.write(OUTPUT / 'direct-transfer.json', {'format': 'kit-native-direct-transfer-v1',
                  'final_sha': value['final_sha'], 'final_tree': value['final_tree'], 'tests_qualified': False,
                  'deployment_verified': False, 'receipt_sha256': RUN.sha256(receipt),
                  'archive': archive_path.name, 'archive_sha256': RUN.sha256(archive_path)})
        return
    RUN.execute([*builder, 'plan', '--spec', OUTPUT / 'build.spec.json'], OUTPUT / 'logs/build-plan.json')
    RUN.execute([*builder, 'run', '--spec', OUTPUT / 'build.spec.json'], OUTPUT / 'logs/build-run.json')
    proof = OUTPUT / 'production-evidence/native-build.proof.json'
    RUN.execute([*builder, 'validate', '--proof', proof, '--artifact-dir', artifact, '--source-root', source,
                 '--runtime-sha256', value['runtime_sha256'], '--retained-proof-sha256', value['retained_proof_sha256'],
                 '--gates-proof-sha256', RUN.sha256(gate_proof)], OUTPUT / 'logs/build-validation.json')
    archive_path = OUTPUT / ('native-release-' + value['final_sha'] + '.tar.gz')
    with tarfile.open(archive_path, 'x:gz', format=tarfile.PAX_FORMAT) as archive:
        for name in ('artifacts', 'gates', 'production-evidence'):
            archive.add(OUTPUT / name, arcname=name, recursive=True)
    RUN.write(OUTPUT / 'transfer.json', {'format': 'kit-native-build-transfer-v1', 'final_sha': value['final_sha'],
              'runtime_sha256': value['runtime_sha256'], 'retained_proof_sha256': value['retained_proof_sha256'],
              'gates_proof_sha256': RUN.sha256(gate_proof), 'build_proof_sha256': RUN.sha256(proof),
              'archive': archive_path.name, 'archive_sha256': RUN.sha256(archive_path),
              'production_artifact_verified': True, 'deployment_verified': False})


def check_export_source(source, commit):
    builder_spec = importlib.util.spec_from_file_location('candidate_builder', source / 'deploy/production/kit-v8-native-build.py')
    candidate = importlib.util.module_from_spec(builder_spec)
    builder_spec.loader.exec_module(candidate)
    check_tracked_paths(source, commit, candidate)


def check_tracked_paths(source, commit, candidate):
    tracked = candidate.G.committed_files(source, commit)
    for relative, entry in tracked.items():
        if not candidate.excluded_source(relative):
            try:
                candidate.check_artifact_paths(source, {relative: entry})
            except ValueError as error:
                raise ValueError(f'Production source export rejected {relative!r}: {error}') from error


def collect(directory):
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    if not OUTPUT.exists():
        return
    for root, dirs, files in os.walk(OUTPUT):
        dirs[:] = [name for name in dirs if name not in ('staging', 'artifacts', 'workers')]
        for name in files:
            path = Path(root) / name
            if path.is_symlink():
                continue
            if path.suffix in ('.json', '.log', '.txt', '.tar') or name.endswith('.tar.gz'):
                target = directory / path.relative_to(OUTPUT)
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                target.chmod(0o644)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('worker', 'final', 'direct', 'collect'))
    parser.add_argument('--task')
    parser.add_argument('--directory', type=Path)
    args = parser.parse_args()
    if args.action == 'worker':
        worker(args.task)
    elif args.action == 'direct':
        value, shared, _, builder, _ = prepare()
        build_artifact(value, shared, builder, CI.WORK / 'source', None)
    elif args.action == 'final':
        final(args.directory)
    else:
        collect(args.directory)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError):
        raise SystemExit('Native parallel CI stopped: ' + str(__import__('sys').exc_info()[1]))
