"""Targeted regression tests for runtime log anomaly fixes."""

import re
import types
import unittest
from unittest.mock import MagicMock, patch

from Mon.task.exceptions import WaitFailedException
from src.Labels import Labels
from src.task.BaseWWTask import BaseWWTask
from src.task.CustomFlowTask import CustomFlowTask
from src.task.RoutineTask import RoutineTask


class TestSkipDialogGuard(unittest.TestCase):
    def test_returns_false_when_feature_or_mat_is_none(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.find_one = MagicMock(return_value=None)
        task.get_feature_by_name = MagicMock(return_value=None)
        self.assertFalse(task.click_skip_dialog_confirm())

        task.get_feature_by_name = MagicMock(return_value=types.SimpleNamespace(mat=None))
        self.assertFalse(task.click_skip_dialog_confirm())


class TestResetLoginRestartState(unittest.TestCase):
    def test_clears_flags_and_syncs_hwnd(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task._login_restart_detected = True
        task._update_restart_observed = True
        task._login_window_hwnd = 100
        task._current_game_hwnd = lambda: 200
        task.reset_login_restart_state()
        self.assertFalse(task._login_restart_detected)
        self.assertFalse(task._update_restart_observed)
        self.assertEqual(task._login_window_hwnd, 200)


class TestRoutineDeadWindowFailFast(unittest.TestCase):
    def test_aborts_remaining_game_steps_and_skips_ensure_main_when_window_lost(self):
        task = RoutineTask.__new__(RoutineTask)
        task.results = []
        task.plan_name = '默认'
        task.config = {}
        hwnd_obj = types.SimpleNamespace(exists=True, hwnd=12345)
        fake_executor = types.SimpleNamespace(config_folder='')
        task.tr = lambda s: s
        task.info_set = MagicMock()
        task.log_info = MagicMock()
        task.log_warning = MagicMock()
        task.log_error = MagicMock()
        task.screenshot = MagicMock()
        task.set_flow_detail = MagicMock()
        task._step_label = lambda entry_id, params: entry_id
        task._report_identity = lambda plan_name: ('acc', 'server')
        task._record_daily_step = MagicMock()
        task.ensure_main = MagicMock()

        run_calls = []

        def fake_run_entry(entry_id, params):
            run_calls.append(entry_id)
            if entry_id == 'tacet':
                task.ensure_main.reset_mock()
                hwnd_obj.exists = False
                hwnd_obj.hwnd = 0
                raise RuntimeError('window closed')

        task._run_entry_with_restart_retry = fake_run_entry

        selected = [
            {'id': 'tacet', 'enabled': True, 'params': {}},
            {'id': 'claim_daily', 'enabled': True, 'params': {}},
            {'id': 'ak_stop', 'enabled': True, 'params': {}},
        ]

        fake_plans_store = MagicMock()
        fake_plans_store.load.return_value = {'默认': selected}
        fake_plans_store.settings_for.return_value = {}
        fake_weekly_store = MagicMock()
        fake_weekly_store.is_done.return_value = False

        with patch.object(RoutineTask, 'executor', new_callable=unittest.mock.PropertyMock, return_value=fake_executor), \
                patch.object(RoutineTask, 'hwnd', new_callable=unittest.mock.PropertyMock, return_value=hwnd_obj), \
                patch('src.task.RoutineTask.RoutinePlanStore', return_value=fake_plans_store), \
                patch('src.task.routine.StaminaBudget.WeeklyCompletionStore', return_value=fake_weekly_store):
            task.run_selected_plan('默认')

        self.assertEqual(run_calls, ['tacet', 'ak_stop'])
        task.ensure_main.assert_not_called()
        self.assertEqual(
            [(r[0], r[1]) for r in task.results],
            [('tacet', 'failed'), ('claim_daily', 'failed'), ('ak_stop', 'success')],
        )


class TestCustomFlowLoginStateAndNoSpin(unittest.TestCase):
    def _make_flow_task(self):
        task = CustomFlowTask.__new__(CustomFlowTask)
        task.tr = lambda s: s
        task.log_info = MagicMock()
        task.log_warning = MagicMock()
        task.info_set = MagicMock()
        task.set_flow_detail = MagicMock()
        task.check_update_restart_during_login = lambda texts=None: False
        task._login_combo = lambda: None
        task._at_login_screen = lambda: None
        task.in_team_and_world = lambda: False
        task._sidebar_box = lambda: (0.82, 0.12, 1.0, 0.88)
        task._apply_server = MagicMock()
        task.ensure_main = MagicMock()
        task._switch_to_login = MagicMock()
        task._login_target_account = MagicMock()
        task._wait_for_login_or_main = MagicMock()
        task.find_one = MagicMock(return_value=None)

        def fake_find_boxes(texts, boundary=None, match=None):
            patterns = match if isinstance(match, (list, tuple)) else [match]
            hits = []
            for b in texts:
                name = getattr(b, 'name', '') or ''
                for m in patterns:
                    if m is None:
                        continue
                    if isinstance(m, re.Pattern):
                        if m.search(name):
                            hits.append(b)
                            break
                    elif isinstance(m, str) and m in name:
                        hits.append(b)
                        break
            return hits

        task.find_boxes = fake_find_boxes
        return task

    def test_game_state_detects_launcher_connect_and_switch_account(self):
        task = self._make_flow_task()
        task.ocr = lambda: [types.SimpleNamespace(name='点击连接')]
        self.assertEqual(task._game_state(), 'login')

        task.ocr = lambda: [types.SimpleNamespace(name='确认登出账号?')]
        self.assertEqual(task._game_state(), 'login')

        task.ocr = lambda: [types.SimpleNamespace(name='登入')]
        self.assertEqual(task._game_state(), 'login')

        task.ocr = lambda: []
        task.find_one = lambda feat, **kw: object() if feat == Labels.switch_account else None
        self.assertEqual(task._game_state(), 'login')

    def test_from_game_unknown_recheck_login_skips_ensure_main(self):
        task = self._make_flow_task()
        states = iter(['unknown', 'login'])
        task._game_state = lambda: next(states)
        task._wait_for_login_or_main = MagicMock(side_effect=WaitFailedException('timeout'))

        task._login_step({'账号': '131*7250', '服务器': '跟随当前'}, from_game=True)

        task.ensure_main.assert_not_called()
        task._switch_to_login.assert_not_called()
        task._login_target_account.assert_called_once_with('131*7250')


if __name__ == '__main__':
    unittest.main()
