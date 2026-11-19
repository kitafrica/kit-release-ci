import runpy
from pathlib import Path
import unittest


probe = runpy.run_path(str(Path(__file__).with_name('frappe-green-readiness.py')))


class PrivateProbeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.status = None
        self.headers = None
        self.base = {'REQUEST_METHOD': 'GET', 'PATH_INFO': '/api/method/ping', 'HTTP_HOST': 'multax.kit.africa',
                     'HTTP_X_FRAPPE_SITE_NAME': 'multax.kit.africa'}

    def start(self, status, headers, exc_info=None):
        self.status, self.headers = status, dict(headers)

    def app(self, environ, start):
        self.calls.append(environ['HTTP_HOST'])
        start('503 Service Unavailable', [('Content-Type', 'application/json')])
        return [b'maintenance']

    def test_preserves_application_status_and_marks_real_response(self):
        result = probe['guard_ping'](self.app)(self.base, self.start)
        self.assertEqual(result, [b'maintenance'])
        self.assertEqual(self.status, '503 Service Unavailable')
        self.assertEqual(self.headers['X-Kit-Private-Probe'], probe['SHA'])
        self.assertEqual(self.calls, ['multax.kit.africa'])

    def test_denied_requests_do_not_enter_frappe(self):
        guarded = probe['guard_ping'](self.app)
        for field, value in [('REQUEST_METHOD', 'POST'), ('PATH_INFO', '/api/resource/User'),
                             ('QUERY_STRING', 'cmd=other'), ('HTTP_COOKIE', 'a=b'), ('CONTENT_LENGTH', '1'),
                             ('HTTP_AUTHORIZATION', 'test'), ('HTTP_TRANSFER_ENCODING', 'chunked'),
                             ('HTTP_X_FRAPPE_COMMAND', 'other'), ('HTTP_X_FRAPPE_SITE_NAME', 'demo.kit.africa'),
                             ('HTTP_HOST', 'unknown.invalid')]:
            with self.subTest(field=field):
                self.assertEqual(guarded({**self.base, field:value}, self.start), [])
                self.assertEqual(self.status, '403 Forbidden')
                self.assertNotIn('X-Kit-Private-Probe', self.headers)
                self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
