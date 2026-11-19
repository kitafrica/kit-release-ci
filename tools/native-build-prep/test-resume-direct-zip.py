import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('resume_zip', Path(__file__).with_name('resume-direct-zip.py'))
operator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator)


class RangeTests(unittest.TestCase):
    def download(self, args, **kwargs):
        start, end = map(int, args[args.index('--range')+1].split('-'))
        headers = Path(args[args.index('--dump-header')+1])
        headers.write_text(f'HTTP/2 {self.code}\r\nContent-Range: bytes {start}-{end}/{len(self.content)}\r\n\r\n')
        Path(args[args.index('--output')+1]).write_bytes(self.content[start:end+1])
        return subprocess.CompletedProcess(args, 0)

    def check_resume(self, code, digest_ok):
        self.code = code
        self.content = b'prefix--payload'
        expected = hashlib.sha256(self.content).hexdigest() if digest_ok else '0'*64
        with tempfile.TemporaryDirectory() as name, patch.object(operator.subprocess,'run',self.download):
            directory = Path(name).resolve()
            archive = directory / 'artifact.zip'
            archive.write_bytes(self.content[:6])
            if code == 206 and digest_ok:
                operator.resume(directory,len(self.content),expected,b'unused')
                self.assertEqual(archive.read_bytes(),self.content)
            else:
                with self.assertRaises(ValueError):
                    operator.resume(directory,len(self.content),expected,b'unused')
                self.assertEqual(archive.read_bytes(),self.content[:6])

    def test_verified_ranges_publish_atomically(self):
        self.check_resume(206, True)

    def test_ignored_range_preserves_prefix(self):
        self.check_resume(200, True)

    def test_wrong_digest_preserves_prefix(self):
        self.check_resume(206, False)


if __name__ == '__main__':
    unittest.main()
