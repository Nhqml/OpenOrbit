"""The panel's update branch (the 'update_branch' setting, updater.py): another GitHub branch than main can be checked
and installed, e.g. a pull request's branch to test it. No network, no real git: fakes and temp folders."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

if not os.environ.get('OO_SAVE_DIR'):            # direct run: never the real save
    _T = tempfile.mkdtemp(prefix='oo_ub_')
    os.environ['OO_SAVE_DIR'], os.environ['OO_LOG_DIR'] = os.path.join(_T, 'save'), os.path.join(_T, 'logs')
ROOT = Path(__file__).resolve().parents[1]
PANEL_DIR = ROOT / 'server' / 'panel'
sys.path.insert(0, str(ROOT / 'server'))
sys.path.insert(0, str(PANEL_DIR))
import config as C          # noqa: E402
import updater as G         # noqa: E402


def make_updater(**kw):
    root = tempfile.mkdtemp(prefix='oo_ub_root_')
    kw.setdefault('log', lambda s: None)
    kw.setdefault('go', None)
    return G.Updater(root, os.path.join(root, 'save'), **kw)


class ConfigBranch(unittest.TestCase):
    def test_default_is_main(self):
        self.assertEqual(C.DEFAULTS['update_branch'], 'main')
        self.assertEqual(C.clean('update_branch', None), 'main')
        self.assertEqual(C.clean('update_branch', ''), 'main')
        self.assertEqual(C.clean('update_branch', '   '), 'main')

    def test_valid_branch_names(self):
        for v in ('main', 'feature/x', 'pr-123', 'claude/optimistic-einstein-e72eek', 'v1.2.3', 'a', 'x/y/z'):
            self.assertEqual(C.clean('update_branch', v), v)

    def test_invalid_branch_names_are_refused(self):
        for v in ('../x', 'a..b', '-x', '/x', 'x/', 'x//y', 'a b', 'a:b', 'a?b', 'a*b', 'a[b', 'a\\b',
                  '.hidden', 'a/.b', 'x.lock', 'a/.lock', '@', 'a@{b}', '.', 'x~y', 'x^y'):
            with self.assertRaises(ValueError, msg=v):
                C.clean('update_branch', v)

    def test_stored_invalid_value_falls_back_to_the_default(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'panel.json')
        with open(p, 'w', encoding='utf8') as fh:
            json.dump({'update_branch': 'a b'}, fh)
        cfg = C.PanelConfig(p)
        self.assertEqual(cfg.get('update_branch'), 'main')
        cfg.update({'update_branch': 'feature/x'})
        self.assertEqual(cfg.get('update_branch'), 'feature/x')
        with self.assertRaises(ValueError):
            cfg.update({'update_branch': 'a b'})
        self.assertEqual(cfg.get('update_branch'), 'feature/x')       # nothing was written


class UpdaterBranch(unittest.TestCase):
    def test_default_branch_is_main(self):
        self.assertEqual(make_updater().branch(), 'main')
        self.assertEqual(make_updater(branch=None).branch(), 'main')

    def test_branch_as_a_name_or_a_callable(self):
        self.assertEqual(make_updater(branch='feature/x').branch(), 'feature/x')
        state = {'b': 'main'}
        u = make_updater(branch=lambda: state['b'])
        self.assertEqual(u.branch(), 'main')
        state['b'] = 'pr-1'                       # the panel setting changed while the panel runs
        self.assertEqual(u.branch(), 'pr-1')

    def test_latest_asks_github_for_the_selected_branch(self):
        seen = []

        class Resp:
            def read(self):
                return json.dumps({'sha': 'a' * 40, 'commit': {'committer': {'date': '2026-01-01T00:00:00Z'}, 'message': 'm'}}).encode()
            def close(self):
                pass

        def opener(req, timeout=None):
            seen.append(req.full_url)
            return Resp()

        u = make_updater(opener=opener, branch='feature/x')
        v = u.latest()
        self.assertEqual(v['version'], 'a' * 40)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].endswith('/repos/Nhqml/OpenOrbit/commits/feature%2Fx'), seen[0])   # the slash is quoted

    def test_state_shows_the_branch_and_its_tree_url(self):
        u = make_updater(branch='pr-1')
        st = u.state()
        self.assertEqual(st['branch'], 'pr-1')
        self.assertEqual(st['storage'], 'https://github.com/Nhqml/OpenOrbit/tree/pr-1')
        self.assertEqual(make_updater().state()['storage'], 'https://github.com/Nhqml/OpenOrbit/tree/main')

    def test_git_fetch_uses_the_selected_branch(self):
        u = make_updater(branch='feature/x')
        calls = []
        u._go_to = lambda *a, **k: calls.append(a) or ('h' * 40 if a[0] == 'rev-parse' else '')
        u._git_remote()
        self.assertIn(('fetch', '--quiet', 'origin', 'feature/x'), calls)

    def _git_check(self, branch, head, remote, current, dirty=''):
        u = make_updater(branch=branch)
        u.mode = lambda: 'git'
        u._git_remote = lambda: (head, remote)
        u._git_ok = lambda *a: True
        def go(*a, **k):
            if a[0] == 'log':
                return '2026-01-01T00:00:00Z\nmsg'
            if a[0] == 'status':
                return dirty
            if a[0] == 'rev-parse':
                return current
            return ''
        u._go_to = go
        return u.check()

    def test_git_check_compares_with_the_selected_branch(self):
        head, remote = 'a' * 40, 'b' * 40
        self.assertEqual(self._git_check('main', head, head, 'main')['state'], 'up_to_date')
        # the checkout is the selected branch and fast-forwards: an update exists
        self.assertEqual(self._git_check('feature/x', head, remote, 'feature/x')['state'], 'exists')
        # the checkout is another branch than the selected one: git must do it by hand
        self.assertEqual(self._git_check('feature/x', head, remote, 'main')['state'], 'local_changes')
        self.assertEqual(self._git_check('feature/x', head, remote, 'feature/x', dirty=' M panel.py')['state'], 'local_changes')

    def test_reset_forgets_the_old_branch_check_but_keeps_a_pending_install(self):
        u = make_updater(branch='pr-1')
        u.d.update(state='exists', last={'version': 'a' * 40}, error=None, last_check=time.time())
        u.reset()
        self.assertEqual((u.d['state'], u.d['last'], u.d['last_check']), ('unknown', None, None))
        u.d['state'] = 'installed'                 # waiting for the restart: not cancelled by a branch change
        u.reset()
        self.assertEqual(u.d['state'], 'installed')
        u.d.update(state='downloading', running=True)
        u.reset()
        self.assertEqual(u.d['state'], 'downloading')


class PanelWiring(unittest.TestCase):
    """panel.py: the Updater follows the setting and a change re-checks the new branch."""

    @classmethod
    def setUpClass(cls):
        import panel as PN
        cls.PN = PN

    def setUp(self):
        self.PN.CFG.update({'update_branch': 'main'})
        self.PN.UPD.reset()

    def test_updater_follows_the_setting(self):
        PN = self.PN
        self.assertEqual(PN.UPD.branch(), 'main')
        PN.CFG.update({'update_branch': 'pr-1'})
        self.assertEqual(PN.UPD.branch(), 'pr-1')
        st = PN.h_get('/api/update', {})
        self.assertEqual(st['branch'], 'pr-1')

    def test_settings_change_resets_the_check(self):
        PN = self.PN
        PN.UPD.d.update(state='exists', last={'version': 'a' * 40})
        PN.STATE['next_check'] = time.time() + 9999
        with mock.patch.object(PN, 'api_client', lambda: {}):
            PN.h_post('/api/panel_settings', {'values': {'update_branch': 'pr-1'}})
        self.assertEqual(PN.CFG.get('update_branch'), 'pr-1')
        self.assertEqual(PN.UPD.d['state'], 'unknown')               # the old branch's result is forgotten
        self.assertLessEqual(PN.STATE['next_check'], time.time())     # the ticker checks the new branch at once

    def test_same_branch_keeps_the_check(self):
        PN = self.PN
        PN.UPD.d.update(state='exists', last={'version': 'a' * 40})
        with mock.patch.object(PN, 'api_client', lambda: {}):
            PN.h_post('/api/panel_settings', {'values': {'update_branch': 'main'}})
        self.assertEqual(PN.UPD.d['state'], 'exists')

    def test_invalid_branch_is_a_400_error(self):
        PN = self.PN
        with mock.patch.object(PN, 'api_client', lambda: {}):
            with self.assertRaises(ValueError):
                PN.h_post('/api/panel_settings', {'values': {'update_branch': 'a b'}})
        self.assertEqual(PN.CFG.get('update_branch'), 'main')


if __name__ == '__main__':
    unittest.main()
