import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('pos_handoff', Path(__file__).with_name('cutover-6fb04849.py'))
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)


class HandoffProbes(unittest.TestCase):
    def test_index_order_exception_preserves_full_index_definitions(self):
        left = '  KEY `mobile_external_identity_pending_index` (`user_id`,`pending_until`),'
        right = '  KEY `mobile_app_external_identities_user_id_foreign` (`user_id`),'
        live = '\n'.join(('columns', left, right, 'constraints'))
        fixture = '\n'.join(('columns', right, left, 'constraints'))
        self.assertTrue(handoff.matches_index_declaration_order(live, fixture))
        for changed in (live.replace('pending_until', 'unrelated'), live.replace('constraints',''), live.replace('KEY','UNIQUE KEY')):
            self.assertFalse(handoff.matches_index_declaration_order(changed, fixture))

    def test_internal_security_hold(self):
        with patch.object(handoff, 'HTTPConnection') as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value
            response.status = 503
            response.getheaders.return_value = [('Retry-After', '60')]
            response.read.return_value = b'{}'
            path = '/internal/server-scripts/gateway'
            self.assertEqual(handoff.http(path, True), (503, {'retry-after': '60'}, b'{}'))
            factory.assert_called_once_with('127.0.0.1', 8098, timeout=5)
            conn.request.assert_called_once_with('GET', path, headers={'Host': 'localhost'})
            conn.close.assert_called_once()

    def test_health_checks_identity_and_body(self):
        for release, body, expected in ((handoff.NEW, b'{"ok":true,"hub":false,"service":"kit-server"}', True),
                                        (handoff.OLD, b'{}', False), (handoff.NEW, b'{}', False)):
            response = b'HTTP/1.1 200 OK\r\nX-Kit-Release: ' + release.encode() + b'\r\n\r\n' + body
            with patch.object(handoff, 'call', return_value=response):
                self.assertEqual(handoff.health(handoff.NEW), expected)


if __name__ == '__main__':
    unittest.main()
