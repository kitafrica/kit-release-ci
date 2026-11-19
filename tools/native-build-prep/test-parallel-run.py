#!/usr/bin/env python3
"""Private worker transport rejection tests; no secrets, network or build."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('parallel_ci', Path(__file__).with_name('parallel-run.py'))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


class TransportTests(unittest.TestCase):
    def intake(self, mutate=None, receipt_change=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            incoming = root / 'incoming'
            incoming.mkdir()
            archive = incoming / 'worker-core-00.tar'
            member = tarfile.TarInfo('receipt.json')
            data = b'{"fixture":true}\n'
            member.size, member.mode, member.uid, member.gid = len(data), 0o400, 0, 0
            rows = [(member, data)]
            if mutate:
                mutate(rows)
            with tarfile.open(archive, 'w') as output:
                for item, content in rows:
                    output.addfile(item, io.BytesIO(content))
            value = {'format': 'kit-native-worker-transport-v1', 'qualification': '1:1:' + 'a' * 64,
                     'task': 'core-00', 'archive': archive.name,
                     'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}
            if receipt_change:
                receipt_change(value)
            (incoming / 'transport.json').write_text(json.dumps(value))
            target = root / 'sealed'
            with patch.object(P, 'qualification', return_value='1:1:' + 'a' * 64):
                P.import_worker(incoming, target, 'core-00', ('receipt.json',))
            self.assertEqual((target / 'receipt.json').read_bytes(), data)
            # Windows needs write permission to remove read-only fixtures.
            (target / 'receipt.json').chmod(0o600)
            target.chmod(0o700)

    def test_valid_root_owned_archive_imports(self):
        self.intake()

    def test_foreign_identity_or_corrupted_bytes_fail(self):
        for key, value in (('task', 'core-01'), ('qualification', '2:1:' + 'a' * 64),
                           ('archive', '../worker-core-00.tar'), ('archive_sha256', 'b' * 64),
                           ('format', 'untrusted')):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.intake(receipt_change=lambda row, key=key, value=value: row.update({key: value}))

    def test_duplicate_or_missing_inventory_fails(self):
        for mutate in (lambda rows: rows.append(rows[0]), lambda rows: rows.clear(),
                       lambda rows: setattr(rows[0][0], 'name', '../receipt.json')):
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                self.intake(mutate=mutate)

    def test_link_writable_or_foreign_owner_fails(self):
        for key, value in (('mode', 0o644), ('uid', 33), ('gid', 33), ('type', tarfile.SYMTYPE),
                           ('type', tarfile.LNKTYPE)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.intake(mutate=lambda rows, key=key, value=value: setattr(rows[0][0], key, value))

    def test_missing_run_binding_fails(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            P.qualification()

    def test_direct_build_is_separate_and_never_publishes_a_qualified_artifact(self):
        workflow = (P.CI.REPO / '.github/workflows/native-direct-build.yml').read_text()
        self.assertNotIn('matrix:', workflow)
        self.assertNotIn('needs:', workflow)
        self.assertIn('parallel-run.py direct', workflow)
        self.assertIn('direct-result/direct-transfer.json', workflow)
        self.assertNotIn('contents: write', workflow)
        self.assertNotIn('production-artifact:', workflow)

    def test_already_pinned_delta_needs_no_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / P.CI.FILENAMES['delta']).write_bytes(b'fixture')
            entry = {'sha256': hashlib.sha256(b'fixture').hexdigest()}
            with patch.object(P.CI, 'inputs', return_value={'inputs': {'delta': entry}}), patch.object(P.CI, 'module') as load:
                P.CI.refresh_delta(P.CI.SimpleNamespace(directory=root))
                load.assert_not_called()

    def test_sealed_inputs_must_match_current_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = {}
            for key, filename in P.CI.FILENAMES.items():
                data = key.encode()
                (root / filename).write_bytes(data)
                entries[key] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            with patch.object(P.CI, 'inputs', return_value={'inputs': entries}):
                args = P.CI.SimpleNamespace(directory=root)
                P.CI.verify_inputs(args)
                extra = root / 'worker-receipt'
                extra.touch()
                with self.assertRaisesRegex(ValueError, 'inventory'):
                    P.CI.verify_inputs(args)
                extra.unlink()
                target = root / P.CI.FILENAMES['delta']
                target.write_bytes(b'wrong')
                with self.assertRaisesRegex(ValueError, 'digest'):
                    P.CI.verify_inputs(args)
                target.unlink()
                with self.assertRaisesRegex(ValueError, 'inventory'):
                    P.CI.verify_inputs(args)

    def test_final_job_requires_all_workers_and_one_private_input_intake(self):
        workflow = (P.CI.REPO / '.github/workflows/native-laravel-parallel.yml').read_text()
        self.assertIn('needs: [intake, workers]', workflow)
        self.assertEqual(workflow.count('uses: ./.github/workflows/native-allocate.yml'), 2)
        self.assertEqual(workflow.count('runner-baseline.py record'), 1)
        self.assertIn('needs: intake', workflow)
        self.assertIn('fail-fast: false', workflow)
        self.assertNotIn('continue-on-error', workflow)
        self.assertEqual(workflow.count('secrets.KIT_LARAVEL_NATIVE_BASE_URL'), 1)
        executor = (P.CI.REPO / '.github/workflows/native-execute.yml').read_text()
        action = (P.CI.REPO / '.github/actions/native-execute/action.yml').read_text()
        allocator = (P.CI.REPO / '.github/workflows/native-allocate.yml').read_text()
        self.assertIn("if: steps.baseline.outputs.match == 'true'", executor)
        self.assertIn('runner-baseline.py allocate', executor)
        self.assertIn('GITHUB_RUN_ID="$GITHUB_RUN_ID" GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT"', action)
        self.assertIn('merge-multiple: false', action)
        self.assertNotIn('continue-on-error', allocator + executor + action)
        for previous in range(1, 6):
            self.assertIn(f"needs: allocation-{previous}\n    if: needs.allocation-{previous}.outputs.match == 'false'", allocator)
        self.assertEqual(allocator.count('last: true'), 1)
        self.assertTrue(allocator.rstrip().endswith('last: true'))

    def test_allocation_retries_only_different_baselines_and_exhaustion_fails(self):
        baseline = P.CI.module('runner-baseline')
        expected = baseline.identity('1.2', b'packages')
        for phase in ('false', 'true'):
            self.assertEqual(baseline.allocate(expected, expected, phase), 'true')
        for actual in (baseline.identity('1.3', b'packages'), baseline.identity('1.2', b'other')):
            self.assertEqual(baseline.allocate(expected, actual, 'false'), 'false')
            with self.assertRaises(ValueError):
                baseline.allocate(expected, actual, 'true')
        for broken, phase in [('', 'false'), (expected, '')]:
            with self.assertRaises(ValueError):
                baseline.allocate(broken, expected, phase)

    def test_hosted_image_and_package_baseline(self):
        baseline = P.CI.module('runner-baseline')
        expected = baseline.identity('20261116.376.1', b'packages')
        baseline.verify(expected, baseline.identity('20261116.376.1', b'packages'))
        for version, packages in [('20261111.370.1', b'packages'), ('20261116.376.1', b'changed')]:
            with self.assertRaises(ValueError):
                baseline.verify(expected, baseline.identity(version, packages))
        with self.assertRaises(ValueError):
            baseline.identity('', b'packages')


if __name__ == '__main__':
    unittest.main()
