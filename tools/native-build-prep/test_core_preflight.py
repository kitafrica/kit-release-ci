#!/usr/bin/env python3
"""No services or application tests run in these preflight-controller fixtures."""
import copy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('core_preflight', Path(__file__).with_name('diagnose-core.py'))
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


class CorePreflightTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'tests/Unit').mkdir(parents=True)
        files = ['tests/Unit/Case%02dTest.php' % index for index in range(63)]
        for name in files:
            (self.root / name).write_bytes(b'<?php // tooling fixture\n')
        self.baseline = {'files': files[:62]}
        self.manifest = {'final_sha': 'a' * 40, 'final_tree': 'b' * 40}
        self.inventory = {'format': 'kit-native-core-preflight-v1', 'source_sha': 'a' * 40,
                          'source_tree': 'b' * 40, 'files': files,
                          'file_sha256': {name: hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                                          for name in files}}

    def validate(self):
        return preflight.validate_inventory(self.inventory, self.manifest, self.root, baseline=self.baseline)

    def test_all_original_files_and_additions_are_hash_bound(self):
        self.assertEqual(self.validate(), self.inventory['files'])

    def test_installed_app_fixture_is_confined_to_the_disposable_database(self):
        preflight.write_test_install_environment(self.root)
        values = dict(line.split('=', 1) for line in (self.root / '.env').read_text().splitlines())
        self.assertEqual(values['APP_ENV'], 'testing')
        self.assertEqual(values['DATABASE_URL'], '')
        self.assertEqual(values['DB_DATABASE'], 'kit_v8_diagnostic_test')
        self.assertEqual(values['DB_SOCKET'], '/run/mysqld/mysqld.sock')
        self.assertEqual(values['DB_PASSWORD'], '')
        self.assertNotIn('APP_KEY', values)

    def test_existing_install_environment_cannot_be_overwritten(self):
        path = self.root / '.env'
        path.write_text('existing fixture must survive')
        with self.assertRaises(FileExistsError):
            preflight.write_test_install_environment(self.root)
        self.assertEqual(path.read_text(), 'existing fixture must survive')

    def test_equal_count_cannot_replace_an_original_failure_file(self):
        self.inventory['files'][0], self.inventory['files'][-1] = self.inventory['files'][-1], self.inventory['files'][0]
        with self.assertRaisesRegex(RuntimeError, 'all 62 original'):
            self.validate()

    def test_duplicate_or_missing_additions_are_rejected(self):
        for files in [self.inventory['files'][:62], self.inventory['files'] + [self.inventory['files'][0]]]:
            with self.subTest(files=len(files)):
                saved = self.inventory
                self.inventory = {**saved, 'files': files}
                with self.assertRaises(RuntimeError):
                    self.validate()
                self.inventory = saved

    def test_wrong_source_or_tree_is_rejected(self):
        for field in ('source_sha', 'source_tree'):
            saved = copy.deepcopy(self.inventory)
            self.inventory[field] = 'c' * 40
            with self.assertRaises(RuntimeError):
                self.validate()
            self.inventory = saved

    def test_changed_or_missing_test_file_is_rejected(self):
        file = self.root / self.inventory['files'][-1]
        file.write_bytes(b'<?php // different committed bytes\n')
        with self.assertRaisesRegex(RuntimeError, 'reviewed Git blob'):
            self.validate()
        file.unlink()
        with self.assertRaisesRegex(RuntimeError, 'Invalid core test'):
            self.validate()

    def test_missing_hash_cannot_drop_a_case(self):
        self.inventory['file_sha256'].pop(self.inventory['files'][-1])
        with self.assertRaisesRegex(RuntimeError, 'exactly one reviewed blob pin'):
            self.validate()

    def result(self, body, code=0):
        file = self.root / 'case.xml'
        if body is not None:
            file.write_text(body)
        elif file.exists():
            file.unlink()
        return preflight.case_result('fixture', code, 1, file)

    def test_missing_malformed_empty_and_duplicate_xml_never_pass(self):
        case = '<testcase class="Fixture" name="test"/>'
        for body in (None, '<testsuites>', '<testsuites/>', '<testsuites>' + case * 2 + '</testsuites>'):
            with self.subTest(body=body):
                self.assertEqual(self.result(body)['status'], 'failed')

    def test_failure_error_and_failed_process_never_pass(self):
        for fault in ('failure', 'error'):
            self.assertEqual(self.result('<testsuites><testcase class="Fixture" name="test"><' + fault
                                         + '/></testcase></testsuites>')['status'], 'failed')
        self.assertEqual(self.result('<testsuites><testcase class="Fixture" name="test"/></testsuites>',
                                     code=1)['status'], 'failed')

    def test_successful_case_reports_tests_and_explicit_skip_count(self):
        row = self.result('<testsuites><testcase class="Fixture" name="one"/>'
                          '<testcase class="Fixture" name="two"><skipped/></testcase></testsuites>')
        self.assertEqual((row['status'], row['tests'], row['skipped']), ('passed', 2, 1))


if __name__ == '__main__':
    unittest.main(verbosity=2)
