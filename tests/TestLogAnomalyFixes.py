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


class TestBanPopupDurationParsing(unittest.TestCase):
    def test_parses_colon_and_english_remaining_time(self):
        from datetime import datetime, timezone, timedelta
        from src.task.BaseWWTask import parse_ban_popup_text

        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        res_cn = parse_ban_popup_text('该账号已经被封禁，剩余时间：0天23小时34分钟', now=now)
        self.assertIsNotNone(res_cn)
        self.assertEqual(res_cn['remaining_seconds'], 23 * 3600 + 34 * 60)
        self.assertEqual(res_cn['remaining_text'], '0天23小时34分钟')
        self.assertTrue(res_cn['unban_at'])

        res_en = parse_ban_popup_text('Account has been banned, remaining time: 1d 2h 30m', now=now)
        self.assertIsNotNone(res_en)
        self.assertEqual(res_en['remaining_seconds'], 86400 + 2 * 3600 + 30 * 60)
        self.assertEqual(res_en['remaining_text'], '1天2小时30分钟')
        self.assertTrue(res_en['unban_at'])


class TestFKeyStartCleanup(unittest.TestCase):
    def test_watch_exception_cleans_up_thread_and_uninstalls_filter(self):
        from src.combat import FKeyStart as fks

        watcher = fks.FKeyWatcher()
        with patch.object(fks, 'uninstall_self_f_filter') as uninst, \
                patch.object(watcher, '_resolve_key_state', side_effect=RuntimeError('boom')):
            watcher._thread = __import__('threading').current_thread()
            watcher._watch()
            uninst.assert_called_once()
            self.assertIsNone(watcher._thread)


class TestServerDisconnectPopupHandling(unittest.TestCase):
    def _make_base_task(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task._executor = types.SimpleNamespace(debug=False)
        task.tr = lambda s: s
        task.log_info = MagicMock()
        task.log_warning = MagicMock()
        task.in_team_and_world = lambda: False
        task.handle_monthly_card = MagicMock()
        task.find_one = lambda *a, **k: None
        task.handle_game_update_restart = lambda texts=None: False
        task.handle_account_banned = MagicMock()
        task.box_of_screen = lambda *a, **k: (0, 0, 1280, 720)
        task.click = MagicMock()
        task.click_relative = MagicMock()
        task.sleep = MagicMock()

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

    def test_wait_login_clicks_confirm_on_disconnect_popup(self):
        task = self._make_base_task()
        confirm_btn = types.SimpleNamespace(name='确认')
        task.ocr = lambda **k: [
            types.SimpleNamespace(name='与服务器断开连接'),
            types.SimpleNamespace(name='点击确认返回登录界面'),
            confirm_btn,
            types.SimpleNamespace(name='点击连接'),
        ]
        with patch('src.task.BaseWWTask.og', types.SimpleNamespace(my_app=types.SimpleNamespace(logged_in=False))):
            res = task.wait_login()
        self.assertFalse(res)
        task.click.assert_called_once_with(confirm_btn, after_sleep=2)
        task.click_relative.assert_not_called()

    def test_reselect_on_disconnect_raises_login_restarted(self):
        from src.task.BaseWWTask import LoginRestartedException

        task = self._make_base_task()
        task._reselect_on_disconnect = True
        confirm_btn = types.SimpleNamespace(name='确认')
        task.ocr = lambda **k: [
            types.SimpleNamespace(name='与服务器断开连接'),
            types.SimpleNamespace(name='点击确认返回登录界面'),
            confirm_btn,
        ]
        with patch('src.task.BaseWWTask.og', types.SimpleNamespace(my_app=types.SimpleNamespace(logged_in=False))):
            with self.assertRaises(LoginRestartedException):
                task.wait_login()
        task.click.assert_called_once_with(confirm_btn, after_sleep=2)

    def test_routine_login_once_propagates_login_restarted(self):
        from src.task.BaseWWTask import LoginRestartedException

        task = RoutineTask.__new__(RoutineTask)
        task.tr = lambda s: s
        task.log_info = MagicMock()
        task.log_warning = MagicMock()
        task._login_combo = lambda: None
        task._select_target_account = MagicMock()
        task.find_boxes = lambda *a, **k: []
        task.box_of_screen = lambda *a, **k: (0, 0, 1280, 720)
        task.click_relative = MagicMock()
        task.sleep = MagicMock()
        task.ensure_main = MagicMock(side_effect=LoginRestartedException('disconnect'))
        task._executor = types.SimpleNamespace(
            get_task_by_class=lambda cls: None,
            config_folder='',
        )
        with patch('src.task.BaseWWTask.og', types.SimpleNamespace(my_app=types.SimpleNamespace(logged_in=False))), \
                patch.object(RoutineTask, 'ocr', return_value=[]):
            with self.assertRaises(LoginRestartedException):
                task._login_target_account_once('132****7523')
        task.ensure_main.assert_called_once()
        self.assertFalse(getattr(task, '_reselect_on_disconnect', False))

    def test_custom_flow_detects_disconnect_in_state_and_gate(self):
        task = CustomFlowTask.__new__(CustomFlowTask)
        task.tr = lambda s: s
        task.log_info = MagicMock()
        task.log_warning = MagicMock()
        task.check_update_restart_during_login = lambda texts=None: False
        task._login_combo = lambda: None
        task.in_team_and_world = lambda: False
        task._sidebar_box = lambda: (0.82, 0.12, 1.0, 0.88)
        task.box_of_screen = lambda *a, **k: (0, 0, 1280, 720)
        task.find_one = lambda *a, **k: None
        task.click = MagicMock()
        task.click_relative = MagicMock()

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
        confirm_btn = types.SimpleNamespace(name='确认')
        task.ocr = lambda **k: [
            types.SimpleNamespace(name='与服务器断开连接'),
            types.SimpleNamespace(name='点击确认返回登录界面'),
            confirm_btn,
        ]
        with patch('src.task.BaseWWTask.og', types.SimpleNamespace(my_app=types.SimpleNamespace(logged_in=False))):
            self.assertEqual(task._game_state(), 'login')
            self.assertTrue(task._handle_launcher_login_gate())
        task.click.assert_called_once_with(confirm_btn, after_sleep=2)

    def test_disconnect_fallback_waits_for_second_frame_before_blind_click(self):
        task = self._make_base_task()
        texts = [
            types.SimpleNamespace(name='与服务器断开连接'),
            types.SimpleNamespace(name='点击确认返回登录界面'),
        ]
        with patch('src.task.BaseWWTask.og', types.SimpleNamespace(my_app=types.SimpleNamespace(logged_in=False))):
            # First frame without confirm button: wait for next frame, no blind click
            self.assertFalse(task.handle_server_disconnect_popup(texts, raise_reselect=False))
            task.click_relative.assert_not_called()
            # Second consecutive frame without confirm button: use fallback click
            self.assertTrue(task.handle_server_disconnect_popup(texts, raise_reselect=False))
            task.click_relative.assert_called_once_with(0.66, 0.64, hcenter=True, vcenter=True, after_sleep=2)


if __name__ == '__main__':
    unittest.main()
