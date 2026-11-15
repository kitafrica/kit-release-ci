import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('native_ci', Path(__file__).with_name('ci-run.py'))
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class MultipartInputTest(unittest.TestCase):
    def run_download(self, urls=None, whole_hash=None, duplicate=False):
        chunks = {'first': b'first immutable bytes', 'second': b'second immutable bytes'}
        combined = chunks['first'] + chunks['second']
        parts = [{'asset_id': index + 1, 'bytes': len(data), 'sha256': sha(data), 'name': name}
                 for index, (name, data) in enumerate(chunks.items())]
        if duplicate:
            parts[1]['asset_id'] = parts[0]['asset_id']
        manifest = {'inputs': {'base': {'parts': parts, 'bytes': len(combined), 'sha256': whole_hash or sha(combined)}}}
        environment = {ci.NAMES['base']: json.dumps(urls if urls is not None else list(chunks))}
        for name in ('delta', 'runtime', 'retained', 'composer'):
            chunks[name] = name.encode()
            manifest['inputs'][name] = {'sha256': sha(chunks[name])}
            environment[ci.NAMES[name]] = name

        class Intake:
            @staticmethod
            def pin(path, expected):
                if sha(path.read_bytes()) != expected:
                    raise ValueError('Input hash differs')

            @staticmethod
            def download(args):
                args.output.write_bytes(chunks[os.environ[args.url_env]])
                Intake.pin(args.output, args.sha256)

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, environment), \
                patch.object(ci, 'inputs', return_value=manifest), patch.object(ci, 'module', return_value=Intake):
            directory = Path(root) / 'inputs'
            ci.download(SimpleNamespace(directory=directory))
            self.assertEqual((directory / 'source.bundle').read_bytes(), combined)
            self.assertNotIn('KIT_LARAVEL_NATIVE_CURRENT_PART_URL', os.environ)
            self.assertFalse(list(directory.glob('base-part-*')))

    def test_ordered_parts_preserve_exact_bundle_bytes_and_remove_temporary_parts(self):
        self.run_download()

    def test_reordered_part_urls_are_rejected_by_independent_part_pins(self):
        with self.assertRaisesRegex(ValueError, 'hash differs'):
            self.run_download(urls=['second', 'first'])

    def test_whole_bundle_pin_is_checked_after_valid_parts(self):
        with self.assertRaisesRegex(ValueError, 'hash differs'):
            self.run_download(whole_hash='0' * 64)

    def test_missing_part_url_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            self.run_download(urls=['first'])

    def test_duplicate_asset_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            self.run_download(duplicate=True)


if __name__ == '__main__':
    unittest.main()
