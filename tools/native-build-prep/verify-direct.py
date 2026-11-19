"""Verify a direct build on an independently recovered, root-owned target checkout."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys


def require(value, message):
    if not value:
        raise ValueError(message)


def protected(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, 'Expected canonical input')
    for parent in (path, *path.parents):
        info = parent.lstat()
        require(info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022, 'Input not under root custody')


def pinned_json(path, expected):
    require(re.fullmatch('[0-9a-f]{64}', expected), 'Invalid SHA-256 pin')
    protected(path)
    require(stat.S_ISREG(path.stat().st_mode), 'Expected regular file')
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, 'Input bytes differ from independent pin')
    return json.loads(data)


def check_receipt(record, manifest):
    require(record['format'] == 'kit-v8-native-direct-build-v1' and record['status'] == 'direct_artifact_built'
            and record['tests_qualified'] is False and record['gates_proof_sha256'] is None
            and record['deployment_verified'] is False and record['candidate_readiness_required'] is True
            and record['production_reaudit_required'] is True, 'Not an unqualified direct receipt')
    require(manifest['format'] == 'kit-native-ci-inputs-v1'
            and all(record['source'][key] == manifest[key] for key in ('final_sha','final_tree','current_sha','v8_sha'))
            and all(record[key] == manifest[key] for key in ('runtime_sha256','retained_proof_sha256')),
            'Direct receipt not bound to original CI inputs')


def verify(args):
    require(sys.platform == 'linux' and os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
            and sys.dont_write_bytecode, 'Use root-owned python3 -I -S -B on the prepared target')
    manifest = pinned_json(args.manifest, args.manifest_sha256)
    receipt = pinned_json(args.evidence / 'native-direct-build.receipt.json', args.receipt_sha256)
    check_receipt(receipt, manifest)
    source = args.source
    protected(source)
    protected(args.artifact)
    require(args.artifact.name == 'v8-' + manifest['final_sha'], 'Artifact path differs from candidate')
    path = source / 'deploy/production/kit-v8-native-build.py'
    require(set(receipt['source']['code']) == {'kit-v8-native-gate-inner.sh', 'kit-v8-native-parallel.py',
            'kit-v8-native-records.py', 'kit-v8-native-release.py', 'kit-v8-native-runtime.py'},
            'Expected complete pinned native tool inventory')
    for name, digest in {**receipt['source']['code'], path.name:receipt['builder_sha256']}.items():
        require(Path(name).name == name, 'Invalid builder name')
        tool = path.parent / name
        protected(tool)
        require(hashlib.sha256(tool.read_bytes()).hexdigest() == digest, 'Recovered builder differs')
    loader = importlib.util.spec_from_file_location('pinned_native_build', path)
    builder = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(builder)
    gate = builder.G
    identity = builder.source_identity({'root':str(source), **{key:manifest[key] for key in
                                       ('final_sha','final_tree','current_sha','v8_sha')}})
    require(identity == receipt['source'], 'Recovered source identity differs')
    evidence = args.evidence
    evidence_manifest = pinned_json(evidence / 'native-build.manifest.json', receipt['manifest_sha256'])
    require(set(evidence_manifest) == set(builder.LOGS) | set(builder.RECORDS), 'Evidence inventory differs')
    require({entry.name for entry in evidence.iterdir()} == set(evidence_manifest) | {
        'native-build.manifest.json','native-direct-build.receipt.json','gates'}
        and not (evidence/'gates').is_symlink() and (evidence/'gates').is_dir()
        and not any((evidence/'gates').iterdir()), 'Direct evidence must not carry gates')
    for name,digest in evidence_manifest.items():
        require(gate.sha(gate.trusted(evidence/name, sealed=True)) == digest, 'Evidence bytes differ')
    def record(name):
        return gate.read_json(gate.trusted(evidence/name, sealed=True))
    runtime,toolchain,frontend = [record(name + '.identity.json') for name in ('runtime','toolchain','frontend')]
    gate.record_helper().runtime_record(runtime)
    gate.record_helper().toolchain_record(toolchain)
    builder.validate_frontend_record(frontend)
    require(record('source.identity.json') == identity and all(value[key] == receipt[key] for value,key in
            ((runtime,'runtime_sha256'),(toolchain,'toolchain_sha256'),(frontend,'frontend_sha256'))),
            'Evidence identities differ')
    builder.validate_units(record('build-units.json'), identity, receipt['runtime_sha256'], receipt['toolchain_sha256'])
    binding = {'source': identity, **{key:receipt[key] for key in ('builder_sha256','gates_proof_sha256','retained_proof_sha256')}}
    prep = record('native-dependencies-prepared.json')
    require(prep['format'] == 'kit-v8-native-build-preparation-v1' and prep['status'] == 'prepared'
            and prep['binding'] == binding and all(prep[key] == receipt[key] for key in
            ('runtime_sha256','toolchain_sha256','frontend_sha256'))
            and prep['manifests'] == {name:builder.hash_file(source/name) for name in builder.MANIFESTS}
            and prep['hosts_sha256'] == gate.sha(('\n'.join(builder.HOSTS)+'\n').encode())
            and prep['online_log_sha256'] == evidence_manifest['02-dependencies-online.log']
            and set(prep['caches']) == set(builder.build_caches(None)), 'Preparation differs from pinned inputs')
    for digest in prep['caches'].values():
        gate.oid(digest,64)
    inventory = record('artifact.inventory.json')
    require(gate.sha(gate.encoded(inventory)) == receipt['artifact_sha256'], 'Inventory hash differs')
    builder.validate_artifact(args.artifact, inventory, source, identity,
                              builder.artifact_metadata({**binding,'runtime':runtime,'frontend':frontend}))
    require(gate.runtime_helper().release_digest(args.artifact) == receipt['release_sha256'], 'Release digest differs')
    return {'format':'kit-target-direct-artifact-check-v1','source':manifest['final_sha'],
            'release_sha256':receipt['release_sha256'],'direct_artifact_verified':True,
            'tests_qualified':False,'deployment_verified':False,'candidate_readiness_required':True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('source','evidence','artifact','manifest'):
        parser.add_argument('--'+field, required=True, type=Path)
    for field in ('manifest-sha256','receipt-sha256'):
        parser.add_argument('--'+field, required=True)
    print(json.dumps(verify(parser.parse_args()),sort_keys=True))
