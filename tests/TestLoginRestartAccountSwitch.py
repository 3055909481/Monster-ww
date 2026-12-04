"""守卫：更新重启后必须重新走「有账号框直接选 / 没框走切换账号」流程。

日志中的失败路径：登录步骤中途游戏更新重启，旧账号列表失效，流程把
「账号列表中未找到」直接当成登录失败，任务流继续往下跑，存在用记忆账号
执行任务的风险。这里锁住检测、重试和重新选号三条链路。
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Mon.task.exceptions import WaitFailedException

from src.task.BaseWWTask import (
    BaseWWTask, LOGIN_UPDATE_RESTART_RETRIES, LoginRestartedException,
)
from src.task.CustomFlowTask import CustomFlowTask
from src.task.RoutineTask import RoutineTask

BASE_SRC = Path('src/task/BaseWWTask.py').read_text(encoding='utf-8')
ROUTINE_SRC = Path('src/task/RoutineTask.py').read_text(encoding='utf-8')
FLOW_SRC = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
BASE_TREE = ast.parse(BASE_SRC)
ROUTINE_TREE = ast.parse(ROUTINE_SRC)
FLOW_TREE = ast.parse(FLOW_SRC)


def method_src(source, tree, name):
    node = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(source, node)


class TestLoginRestartWiring(unittest.TestCase):

    def test_base_detects_restart_and_waits_without_confirming_account(self):
        check = method_src(BASE_SRC, BASE_TREE, 'check_update_restart_during_login')
        self.assertIn('handle_game_update_restart(texts)', check)
        self.assertIn('_login_restart_detected = True', check)
        self.assertIn('_login_window_hwnd', check)  # OCR 漏识时的兜底信号
        recover = method_src(BASE_SRC, BASE_TREE, 'recover_login_after_update')
        self.assertIn('in_team_and_world()', recover)
        self.assertIn('_switch_to_login()', recover)
        self.assertIn('LOGIN_TEXTS', recover)
        self.assertIn('_account_after_restart_matches(account_key)', recover)
        self.assertIn('return True', recover)   # 特征码确认目标账号 -> 跳过切号
        self.assertIn('return False', recover)  # 回到登录页 -> 重新选号
        self.assertNotIn('select_combo_item', recover)
        self.assertNotIn('click(login', recover)

    def test_routine_selection_aborts_instead_of_reporting_login_failure(self):
        select = method_src(ROUTINE_SRC, ROUTINE_TREE, '_select_target_account')
        self.assertIn('check_update_restart_during_login()', select)
        self.assertIn('raise LoginRestartedException', select)
        self.assertIn('return LoginRestartedException', select)
        wrapper = method_src(ROUTINE_SRC, ROUTINE_TREE, '_login_target_account')
        self.assertIn('LOGIN_UPDATE_RESTART_RETRIES', wrapper)
        self.assertIn('recover_login_after_update(account_key)', wrapper)
        self.assertIn('_login_target_account_once(account_key)', wrapper)

    def test_flow_rechecks_restart_on_every_gate_and_visibility_step(self):
        for name in ('_game_state', '_wait_for_login_or_main',
                     '_handle_launcher_login_gate', '_ensure_account_list_visible',
                     '_account_list_contains'):
            with self.subTest(name=name):
                self.assertIn('check_update_restart_during_login',
                              method_src(FLOW_SRC, FLOW_TREE, name))
        login = method_src(FLOW_SRC, FLOW_TREE, '_login_target_account')
        self.assertIn('if not self._login_combo():', login)
        self.assertIn('_handle_launcher_login_gate()', login)
        self.assertIn('_ensure_account_list_visible(account_key)', login)
        self.assertIn('recover_login_after_update(account_key)', login)
        step = method_src(FLOW_SRC, FLOW_TREE, '_login_step')
        self.assertIn('self._login_target_account(account_key)', step)
        self.assertNotIn('_handle_launcher_login_gate', step)


class TestLoginRestartBehaviour(unittest.TestCase):

    def _base_task(self, **overrides):
        values = dict(
            ocr=Mock(return_value=[]),
            handle_game_update_restart=Mock(return_value=True),
            log_info=Mock(), log_warning=Mock(),
            tr=lambda text: text,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_check_marks_restart_when_update_dialog_seen(self):
        task = self._base_task()
        self.assertTrue(BaseWWTask.check_update_restart_during_login(task))
        self.assertTrue(task._login_restart_detected)
        task.handle_game_update_restart.return_value = False
        self.assertFalse(BaseWWTask.check_update_restart_during_login(task))
        task.handle_game_update_restart.assert_called()

    def test_window_handle_change_means_client_restarted(self):
        # 更新弹窗未被 OCR 抓到时，窗口句柄变化同样必须作废旧账号列表。
        task = self._base_task(
            hwnd=SimpleNamespace(hwnd=1001),
            _login_window_hwnd=900,
            handle_game_update_restart=Mock(return_value=False),
        )
        self.assertFalse(BaseWWTask.check_update_restart_during_login(task))
        self.assertTrue(task._login_restart_detected)
        self.assertEqual(task._login_window_hwnd, 1001)

    def test_recovery_leaves_world_and_waits_for_login_screen(self):
        task = self._base_task(
            logged_in=True,
            check_update_restart_during_login=Mock(return_value=False),
            _account_after_restart_matches=Mock(return_value=False),
            in_team_and_world=Mock(side_effect=[True, False]),
            ensure_main=Mock(),
            _switch_to_login=Mock(),
            find_boxes=Mock(return_value=[]),
            _login_combo=Mock(side_effect=[None, object()]),
            sleep=Mock(),
        )
        self.assertFalse(BaseWWTask.recover_login_after_update(task, 'maei@hotmail.com'))
        task._switch_to_login.assert_called_once_with()
        self.assertFalse(task.logged_in)
        self.assertFalse(task._login_restart_detected)

    def test_recovery_keeps_world_when_current_account_is_target(self):
        task = self._base_task(
            logged_in=False,
            check_update_restart_during_login=Mock(return_value=False),
            _account_after_restart_matches=Mock(return_value=True),
            in_team_and_world=Mock(return_value=True),
            ensure_main=Mock(),
            _switch_to_login=Mock(),
            sleep=Mock(),
        )
        self.assertTrue(BaseWWTask.recover_login_after_update(task, 'maei@hotmail.com'))
        task._switch_to_login.assert_not_called()
        task.ensure_main.assert_not_called()
        self.assertTrue(task.logged_in)
        self.assertFalse(task._update_restart_pending)

    def test_selection_raises_restart_before_touching_stale_combo(self):
        task = SimpleNamespace(
            check_update_restart_during_login=Mock(return_value=True),
            _login_combo=Mock(), tr=lambda text: text,
        )
        with self.assertRaises(LoginRestartedException):
            RoutineTask._select_target_account(task, 'maei@hotmail.com')
        task._login_combo.assert_not_called()

    def test_routine_retries_selection_after_restart(self):
        task = SimpleNamespace(
            _login_target_account_once=Mock(
                side_effect=[LoginRestartedException('restarted'), None]),
            recover_login_after_update=Mock(return_value=False),
            log_warning=Mock(), tr=lambda text: text,
        )
        RoutineTask._login_target_account(task, 'maei@hotmail.com')
        self.assertEqual(task._login_target_account_once.call_count, 2)
        task.recover_login_after_update.assert_called_once_with('maei@hotmail.com')

    def test_repeated_restart_becomes_explicit_timeout_not_silent_failure(self):
        task = SimpleNamespace(
            _login_target_account_once=Mock(
                side_effect=LoginRestartedException('restarted')),
            recover_login_after_update=Mock(return_value=False),
            log_warning=Mock(), tr=lambda text: text,
        )
        with self.assertRaises(WaitFailedException):
            RoutineTask._login_target_account(task, 'maei@hotmail.com')
        self.assertEqual(task.recover_login_after_update.call_count,
                         LOGIN_UPDATE_RESTART_RETRIES - 1)

    def test_flow_reruns_gate_and_account_visibility_after_restart(self):
        combo = object()
        task = SimpleNamespace(
            _login_restart_detected=False,
            _login_combo=Mock(return_value=combo),
            _ensure_account_list_visible=Mock(),
            recover_login_after_update=Mock(return_value=False),
            log_info=Mock(), log_warning=Mock(), tr=lambda text: text,
            wait_until=Mock(),
            _learn_feature_code=Mock(),
        )
        with patch.object(RoutineTask, '_login_target_account',
                          side_effect=[LoginRestartedException('restarted'), None]) as login:
            CustomFlowTask._login_target_account(task, 'maei@hotmail.com')
        self.assertEqual(login.call_count, 2)
        self.assertEqual(task._ensure_account_list_visible.call_count, 2)
        task.recover_login_after_update.assert_called_once_with('maei@hotmail.com')
        task._learn_feature_code.assert_called_once_with('maei@hotmail.com')

    def test_flow_opens_switch_account_when_no_combo(self):
        combo = object()

        def gate():
            task._login_combo.return_value = combo
            return True

        task = SimpleNamespace(
            _login_restart_detected=False,
            _login_combo=Mock(return_value=None),
            _handle_launcher_login_gate=Mock(side_effect=gate),
            _ensure_account_list_visible=Mock(),
            recover_login_after_update=Mock(return_value=False),
            log_info=Mock(), log_warning=Mock(), tr=lambda text: text,
            wait_until=Mock(side_effect=lambda predicate, **kwargs: predicate()),
            _learn_feature_code=Mock(),
        )
        with patch.object(RoutineTask, '_login_target_account', return_value=None):
            CustomFlowTask._login_target_account(task, 'maei@hotmail.com')
        task._handle_launcher_login_gate.assert_called_once_with()
        task._ensure_account_list_visible.assert_called_once_with('maei@hotmail.com')


    def test_flow_skips_login_when_restart_landed_on_target_account(self):
        task = SimpleNamespace(
            _login_restart_detected=True,
            recover_login_after_update=Mock(return_value=True),
            info_set=Mock(), log_info=Mock(), tr=lambda text: text,
            _login_combo=Mock(), wait_until=Mock(), _learn_feature_code=Mock(),
        )
        with patch.object(RoutineTask, '_login_target_account') as login:
            CustomFlowTask._login_target_account(task, 'maei@hotmail.com')
        login.assert_not_called()
        task.info_set.assert_called_once_with('当前账号', 'ma**@hotmail.com')

    def test_routine_skips_relogin_when_current_account_matches(self):
        task = SimpleNamespace(
            _login_target_account_once=Mock(
                side_effect=LoginRestartedException('restarted')),
            recover_login_after_update=Mock(return_value=True),
            log_warning=Mock(), tr=lambda text: text,
        )
        RoutineTask._login_target_account(task, 'maei@hotmail.com')
        task._login_target_account_once.assert_called_once()


class TestFlowAccountSafety(unittest.TestCase):
    """自定义工作流必须在正确账号上执行任务。"""

    def test_flow_delegates_routine_once_helper(self):
        task = SimpleNamespace()
        with patch.object(RoutineTask, '_login_target_account_once',
                          return_value='logged-in') as helper:
            result = CustomFlowTask._login_target_account_once(task, '1234567')
        self.assertEqual('logged-in', result)
        helper.assert_called_once_with(task, '1234567')

    def test_flow_refuses_task_when_feature_code_points_to_other_account(self):
        task = SimpleNamespace(
            _flow_account_key='1234567',
            current_account_by_feature=Mock(return_value='7654321'),
            tr=lambda text: text,
        )
        with self.assertRaises(WaitFailedException):
            CustomFlowTask._run_task_step(task, {'任务': '日常一条龙'})
        task.current_account_by_feature.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
