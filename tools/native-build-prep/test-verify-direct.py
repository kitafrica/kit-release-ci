import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('direct', Path(__file__).with_name('verify-direct.py'))
direct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(direct)


class DirectReceiptTests(unittest.TestCase):
    def setUp(self):
        identity = dict(final_sha='a'*40, final_tree='b'*40, current_sha='c'*40, v8_sha='d'*40)
        pins = dict(runtime_sha256='1'*64, retained_proof_sha256='2'*64)
        self.manifest = dict(format='kit-native-ci-inputs-v1', **identity, **pins)
        self.receipt = dict(format='kit-v8-native-direct-build-v1', status='direct_artifact_built',
                            source=identity, tests_qualified=False, deployment_verified=False,
                            gates_proof_sha256=None, candidate_readiness_required=True,
                            production_reaudit_required=True, **pins)

    def test_direct_record_preserves_original_authority(self):
        direct.check_receipt(self.receipt, self.manifest)

    def test_rejects_changed_qualification_or_deployment_claim(self):
        for field, value in [('tests_qualified', True), ('tests_qualified', 0), ('deployment_verified', True),
                             ('gates_proof_sha256', 'e'*64), ('production_reaudit_required', False),
                             ('candidate_readiness_required', False), ('format', 'kit-v8-native-production-build-v1')]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                direct.check_receipt({**self.receipt, field: value}, self.manifest)

    def test_rejects_foreign_candidate_or_retained_pins(self):
        for field in ('final_sha', 'final_tree', 'current_sha', 'v8_sha', 'runtime_sha256', 'retained_proof_sha256'):
            changed = copy.deepcopy(self.manifest)
            changed[field] = 'f'*len(changed[field])
            with self.subTest(field=field), self.assertRaises(ValueError):
                direct.check_receipt(self.receipt, changed)

    def test_receipt_must_match_external_hash_before_parsing(self):
        with tempfile.TemporaryDirectory() as work, patch.object(direct, 'protected'):
            path = Path(work) / 'receipt.json'
            data = json.dumps(self.receipt).encode()
            digest = hashlib.sha256(data).hexdigest()
            path.write_bytes(data)
            self.assertEqual(direct.pinned_json(path, digest), self.receipt)
            path.write_bytes(data + b'\n')
            with self.assertRaisesRegex(ValueError, 'independent pin'):
                direct.pinned_json(path, digest)


if __name__ == '__main__':
    unittest.main()
