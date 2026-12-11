"""Tests for per-account endgame storage, fallback, and task/flow propagation."""

import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from Mon.util.config import Config
from PySide6.QtWidgets import QApplication

from src.endgame import accounts
from src.endgame.last_runs import load_last_runs, save_last_run
from src.endgame.roster import RosterBook, load_book, load_roster, save_book
from src.endgame.settings import AccountSettingsProxy, load_settings, save_settings
from src.gui.EndgameTab import EndgameTab
from src.task.CustomFlowTask import CustomFlowTask
from src.task.RoutineTask import RoutineTask
from src.task.TowerTask import TowerTask
from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore


class EndgameAccountsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved_folder = Config.config_folder
        Config.config_folder = self.temp.name

    def tearDown(self):
        Config.config_folder = self.saved_folder
        self.temp.cleanup()

    def test_slug_and_paths_isolate_accounts(self):
        self.assertEqual(accounts.account_slug(''), '')
        slug_cn = accounts.account_slug('131*7250')
        slug_global = accounts.account_slug('user@example.com')
        self.assertNotEqual(slug_cn, slug_global)
        self.assertEqual(accounts.roster_path(''), Path(self.temp.name) / 'endgame_roster.json')
        self.assertNotEqual(accounts.roster_path('131*7250'), accounts.roster_path(''))
        self.assertNotEqual(accounts.settings_path('131*7250'), accounts.settings_path('user@example.com'))
        self.assertNotEqual(accounts.last_runs_path('131*7250'), accounts.last_runs_path(''))

    def test_roster_settings_and_last_runs_isolated_per_account(self):
        book_a = RosterBook(chains={'Hsin': 2}, members={'Hsin', 'Lily', 'Suoming'})
        book_b = RosterBook(chains={'Aemeath': 6}, members={'Aemeath', 'Linnai', 'Mornye'})
        save_book(book_a, account='acc_a')
        save_book(book_b, account='acc_b')

        self.assertEqual(load_roster(account='acc_a').chain('Hsin'), 2)
        self.assertIsNone(load_roster(account='acc_a').chain('Aemeath'))
        self.assertEqual(load_roster(account='acc_b').chain('Aemeath'), 6)
        self.assertEqual(load_book(account='').members, set())

        proxy_a = AccountSettingsProxy(account='acc_a')
        proxy_a['matrix_stable'] = True
        proxy_b = AccountSettingsProxy(account='acc_b')
        self.assertFalse(proxy_b['matrix_stable'])
        self.assertTrue(load_settings(account='acc_a')['matrix_stable'])

        save_last_run('tower', [('left|4', 'team', '成功', '')], planned=1, account='acc_a', now=100.0)
        self.assertIn('tower', load_last_runs(account='acc_a'))
        self.assertEqual(load_last_runs(account='acc_b'), {})

    def test_effective_task_account_falls_back_to_global_when_unconfigured(self):
        stub = types.SimpleNamespace(endgame_account_key='acc_missing')
        self.assertEqual(accounts.resolve_task_account(stub), 'acc_missing')
        self.assertEqual(accounts.effective_task_account(stub), accounts.DEFAULT_ACCOUNT)

        save_settings({'matrix_stable': True}, account='acc_missing')
        self.assertEqual(accounts.effective_task_account(stub), 'acc_missing')

    def test_list_endgame_accounts_includes_multi_accounts(self):
        store = MultiAccountConfigStore(self.temp.name)
        store.save([
            {'account_key': '1317250', 'server': '国服', 'enabled': True, 'task': None, 'config': {}},
            {'account_key': 'global@test.com', 'server': '国际服', 'enabled': True, 'task': None, 'config': {}},
        ])
        listed = accounts.list_endgame_accounts()
        keys = [k for k, _ in listed]
        self.assertEqual(keys[0], '')
        self.assertIn('1317250', keys)
        self.assertIn('global@test.com', keys)

    def test_routine_and_custom_flow_propagate_account_key(self):
        seen = []
        tower_stub = types.SimpleNamespace(
            default_config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                            TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
            config={TowerTask.CONFIG_RETRY: 1, TowerTask.CONFIG_REHEARSAL: False,
                    TowerTask.CONFIG_FULL: False, TowerTask.CONFIG_ONLY: ''},
            endgame_account_key='',
            run=lambda: seen.append(tower_stub.endgame_account_key),
        )
        rt = RoutineTask.__new__(RoutineTask)
        rt._active_account_key = 'acc_cn'
        rt.log_info = mock.Mock()
        rt.ensure_main = mock.Mock()
        rt.tr = lambda s: s
        rt.get_task_by_class = lambda _cls: tower_stub
        rt._run_entry_impl('endgame_tower', {})
        self.assertEqual(seen, ['acc_cn'])
        self.assertEqual(tower_stub.endgame_account_key, '')

        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._flow_account_key = 'acc_global'
        flow.set_flow_detail = mock.Mock()
        flow.ensure_main = mock.Mock()
        flow.tr = lambda s: s
        flow._executor = types.SimpleNamespace(
            config_folder=self.temp.name,
            get_task_by_class=lambda _cls: tower_stub,
            get_all_tasks=lambda: [tower_stub],
        )
        flow.run_task_by_class = lambda _cls: seen.append(tower_stub.endgame_account_key)
        flow._run_task_step({'任务': '自动深塔'})
        self.assertEqual(seen, ['acc_cn', 'acc_global'])

    def test_endgame_tab_switches_account_rosters(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        store = MultiAccountConfigStore(self.temp.name)
        store.save([
            {'account_key': 'acc_one', 'server': '国服', 'enabled': True, 'task': None, 'config': {}},
        ])
        save_book(RosterBook(chains={'Hsin': 3}, members={'Hsin'}), account='acc_one')
        with mock.patch('src.gui.EndgameTab.build_catalog', return_value=[]):
            tab = EndgameTab()
            self.assertEqual(tab.current_account, '')
            self.assertNotIn('Hsin', tab.book.members)
            tab.switch_account('acc_one')
            self.assertEqual(tab.current_account, 'acc_one')
            self.assertIn('Hsin', tab.book.members)
            self.assertEqual(tab.book.chains.get('Hsin'), 3)


if __name__ == '__main__':
    unittest.main()
