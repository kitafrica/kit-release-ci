import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('guarded_routes', Path(__file__).with_name('guarded-route-change.py'))
routes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(routes)


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.state = {'main': 'old', 'gateway': 'old', 'voice': 'kept'}
        self.original = self.state.copy()
        self.rows = [('main', 'old', 'new'), ('gateway', 'old', 'new'), ('voice', 'kept', 'kept')]
        self.events = []

    def run_change(self, failure=None):
        def event(name):
            self.events.append(name)
            if self.events.count(name) == 1 and name == failure:
                raise ValueError(name)
        def write(path, before, after):
            self.assertEqual(self.state[path], before)
            event(path)
            self.state[path] = after
        routes.transition(self.rows, self.state.__getitem__, write, lambda: event('syntax'), lambda: event('reload'))

    def test_success(self):
        self.run_change()
        self.assertEqual(self.events, ['main', 'gateway', 'syntax', 'reload'])
        self.assertEqual(self.state, {'main': 'new', 'gateway': 'new', 'voice': 'kept'})

    def test_preimage_drift_changes_nothing(self):
        self.state['voice'] = 'other'
        with self.assertRaises(RuntimeError):
            self.run_change()
        self.assertFalse(self.events)

    def test_partial_write_restores_first_file(self):
        with self.assertRaises(ValueError):
            self.run_change('gateway')
        self.assertEqual(self.state, self.original)
        self.assertNotIn('reload', self.events)

    def test_failed_syntax_never_reloads(self):
        with self.assertRaises(ValueError):
            self.run_change('syntax')
        self.assertEqual(self.state, self.original)
        self.assertNotIn('reload', self.events)

    def test_failed_reload_restores_and_reloads_preimages(self):
        with self.assertRaises(ValueError):
            self.run_change('reload')
        self.assertEqual(self.state, self.original)
        self.assertEqual(self.events.count('reload'), 2)

    def test_no_old_security_after_ddl(self):
        with self.assertRaises(RuntimeError):
            routes.check_edge(('fence', 'retained'), True, True, False)
        routes.check_edge(('fence', 'retained'), True, False, False)

    def test_no_candidate_without_schema_receipt(self):
        for started, verified in ((False, True), (True, False), (False, False)):
            with self.assertRaises(RuntimeError):
                routes.check_edge(('fence', 'candidate'), False, started, verified)
        routes.check_edge(('fence', 'candidate'), False, True, True)


if __name__ == '__main__':
    unittest.main()
