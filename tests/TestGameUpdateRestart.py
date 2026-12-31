"""守卫：游戏启动阶段「更新完成，游戏即将重启」弹窗的处理。

两个调用点必须覆盖：
1. BaseWWTask.wait_login —— 常规 ensure_main 登录检测；
2. CustomFlowTask._wait_for_login_or_main / _game_state —— 自定义工作流
   启动游戏后登录，否则该等待会超时并报「登录游戏失败」。
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.task import BaseWWTask as base_module
from src.task.BaseWWTask import BaseWWTask

BASE_SRC = Path('src/task/BaseWWTask.py').read_text(encoding='utf-8')
FLOW_SRC = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
BASE_TREE = ast.parse(BASE_SRC)
FLOW_TREE = ast.parse(FLOW_SRC)


def _method(tree, name):
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name)


def _method_src(source, tree, name):
    return ast.get_source_segment(source, _method(tree, name))


class TestGameUpdateRestart(unittest.TestCase):

    def test_handler_detects_both_traditional_and_simplified(self):
        cls = next(n for n in BASE_TREE.body
                   if isinstance(n, ast.ClassDef) and n.name == 'BaseWWTask')
        assign = next(n for n in cls.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name)
                              and t.id == '_GAME_UPDATE_RESTART_TEXT'
                              for t in n.targets))
        # two regexes: simplified + traditional
        self.assertEqual(len(assign.value.elts), 2)
        src = ast.get_source_segment(BASE_SRC, assign)
        self.assertIn('游戏即将重启', src)
        self.assertIn('遊戲即將重啟', src)

    def test_handler_confirms_with_fallback_and_guards_repeat(self):
        method = _method(BASE_TREE, 'handle_game_update_restart')
        src = ast.get_source_segment(BASE_SRC, method)
        self.assertIn('_update_restart_pending', src)   # anti-repeat guard
        self.assertIn('self.click(confirm', src)         # click found button
        self.assertIn('self.click(0.62, 0.62', src)      # coordinate fallback
        self.assertIn('self._wait_game_restart_after_update()', src)  # wait first
        self.assertIn('start_device()', src)             # fallback only

    def test_wait_login_uses_handler(self):
        src = _method_src(BASE_SRC, BASE_TREE, 'wait_login')
        self.assertIn('handle_game_update_restart', src)
        # marker cleared once back in world so a future update is handled again
        self.assertIn('_update_restart_pending = False', src)

    def test_custom_flow_launch_wait_uses_handler(self):
        src = _method_src(FLOW_SRC, FLOW_TREE, '_wait_for_login_or_main')
        self.assertIn('check_update_restart_during_login(texts)', src)
        self.assertIn('return False', src)  # keep waiting after confirming

    def test_custom_flow_game_state_uses_handler(self):
        src = _method_src(FLOW_SRC, FLOW_TREE, '_game_state')
        self.assertIn('check_update_restart_during_login(texts)', src)
        self.assertIn('_wait_for_login_or_main()', src)  # wait for restart

    def test_handler_does_not_launch_when_game_restarts_itself(self):
        task = SimpleNamespace(
            _GAME_UPDATE_RESTART_TEXT=BaseWWTask._GAME_UPDATE_RESTART_TEXT,
            find_boxes=Mock(side_effect=[[object()], [object()]]),
            click=Mock(),
            log_info=Mock(),
            log_warning=Mock(),
            tr=lambda text: text,
            _wait_game_restart_after_update=Mock(return_value=True),
            start_device=Mock(),
        )
        self.assertTrue(BaseWWTask.handle_game_update_restart(task, texts=[]))
        task.start_device.assert_not_called()
        task._wait_game_restart_after_update.assert_called_once_with()

    def test_handler_launches_only_when_restart_wait_fails(self):
        task = SimpleNamespace(
            _GAME_UPDATE_RESTART_TEXT=BaseWWTask._GAME_UPDATE_RESTART_TEXT,
            find_boxes=Mock(side_effect=[[object()], [object()]]),
            click=Mock(),
            log_info=Mock(),
            log_warning=Mock(),
            tr=lambda text: text,
            _wait_game_restart_after_update=Mock(return_value=False),
            start_device=Mock(return_value=True),
        )
        self.assertTrue(BaseWWTask.handle_game_update_restart(task, texts=[]))
        task.start_device.assert_called_once_with()

    def test_restart_wait_skips_launch_while_process_is_alive(self):
        device = {'device': 'windows', 'real_hwnd': 100, 'connected': True}
        device_manager = Mock()
        device_manager.get_preferred_device.return_value = device
        task = SimpleNamespace(
            log_info=Mock(),
            log_warning=Mock(),
            sleep=Mock(),
            tr=lambda text: text,
            _game_window_connected=Mock(return_value=False),
            _game_client_process_running=Mock(return_value=True),
        )
        with patch.object(base_module, 'og', SimpleNamespace(device_manager=device_manager)):
            result = BaseWWTask._wait_game_restart_after_update(
                task, time_out=0.02, poll_interval=0.001)
        self.assertTrue(result)
        task._game_client_process_running.assert_called_once_with()

    def test_custom_flow_wait_resets_timeout_after_update_restart(self):
        from Mon.task.exceptions import WaitFailedException
        from src.task.CustomFlowTask import CustomFlowTask

        calls = []
        states = iter(['restart', 'world'])

        def fake_wait_until(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            calls.append(time_out)
            return bool(fn())

        def fake_check(texts=None):
            return next(states) == 'restart'

        task = SimpleNamespace(
            ocr=lambda: [],
            check_update_restart_during_login=fake_check,
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: True,
            wait_until=fake_wait_until,
            sleep=lambda s: None,
            log_info=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=True,
            _login_restart_detected=False,
        )
        CustomFlowTask._wait_for_login_or_main(task, time_out=180, max_update_restarts=2)
        self.assertEqual(calls, [180, 180])
        self.assertTrue(task.logged_in)
        self.assertFalse(task._update_restart_pending)

        # Exceeding max_update_restarts still raises WaitFailedException.
        overflow_calls = []

        def always_restart_wait(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            overflow_calls.append(time_out)
            return bool(fn())

        overflow_task = SimpleNamespace(
            ocr=lambda: [],
            check_update_restart_during_login=lambda texts=None: True,
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: False,
            wait_until=always_restart_wait,
            sleep=lambda s: None,
            log_info=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=False,
            _login_restart_detected=False,
        )
        with self.assertRaises(WaitFailedException):
            CustomFlowTask._wait_for_login_or_main(overflow_task, time_out=180, max_update_restarts=1)
        self.assertEqual(overflow_calls, [180, 180])

    def test_custom_flow_wait_extends_timeout_while_patching_then_succeeds(self):
        from Mon.task.exceptions import WaitFailedException
        from src.task.CustomFlowTask import CustomFlowTask

        calls = []
        world_states = iter([False, True])

        def fake_wait_until(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            calls.append(time_out)
            return bool(fn())

        task = SimpleNamespace(
            ocr=lambda: [SimpleNamespace(name='补丁合成进度69%')],
            check_update_restart_during_login=lambda texts=None: False,
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: next(world_states),
            wait_until=fake_wait_until,
            sleep=lambda s: None,
            log_info=Mock(),
            set_flow_detail=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=False,
            _login_restart_detected=False,
        )
        CustomFlowTask._wait_for_login_or_main(task, time_out=180, max_progress_extensions=2)
        self.assertEqual(calls, [180, 180])
        self.assertTrue(task.logged_in)
        task.set_flow_detail.assert_called_once()

        # Exceeding max_progress_extensions still raises WaitFailedException.
        overflow_calls = []

        def always_patching_wait(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            overflow_calls.append(time_out)
            return bool(fn())

        overflow_task = SimpleNamespace(
            ocr=lambda: [SimpleNamespace(name='补丁合成进度69%')],
            check_update_restart_during_login=lambda texts=None: False,
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: False,
            wait_until=always_patching_wait,
            sleep=lambda s: None,
            log_info=Mock(),
            set_flow_detail=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=False,
            _login_restart_detected=False,
        )
        with self.assertRaises(WaitFailedException):
            CustomFlowTask._wait_for_login_or_main(overflow_task, time_out=180, max_progress_extensions=1)
        self.assertEqual(overflow_calls, [180, 180])

    def test_custom_flow_wait_resets_progress_extensions_across_restart_for_shaders(self):
        from src.task.CustomFlowTask import CustomFlowTask

        ocr_frames = iter([
            [SimpleNamespace(name='补丁合成进度69%')],
            [],  # update restart popup confirmed
            [SimpleNamespace(name='正在编译着色器 4%')],
            [],
        ])
        restarts = iter([False, True, False, False])
        world = iter([False, False, True])
        calls = []

        def fake_wait_until(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            calls.append(time_out)
            return bool(fn())

        task = SimpleNamespace(
            ocr=lambda: next(ocr_frames),
            check_update_restart_during_login=lambda texts=None: next(restarts),
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: next(world),
            wait_until=fake_wait_until,
            sleep=lambda s: None,
            log_info=Mock(),
            set_flow_detail=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=False,
            _login_restart_detected=False,
        )
        # max_progress_extensions=1 verifies that after the restart the shader phase gets a fresh quota.
        CustomFlowTask._wait_for_login_or_main(task, time_out=180, max_update_restarts=2, max_progress_extensions=1)
        self.assertEqual(calls, [180, 180, 180, 180])
        self.assertTrue(task.logged_in)

    def test_recover_login_after_update_extends_timeout_for_shader_compilation(self):
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        ocr_frames = iter([
            [SimpleNamespace(name='正在编译着色器 4%')],
            [SimpleNamespace(name='点击连接')],
        ])
        task.ocr = lambda: next(ocr_frames)
        task.check_update_restart_during_login = lambda texts=None: False
        task.handle_server_disconnect_popup = lambda texts=None, raise_reselect=False: False
        task.in_team_and_world = lambda: False
        task._login_combo = lambda: None
        task.find_boxes = lambda texts, match=None: [
            b for b in (texts or []) if getattr(b, 'name', '') == '点击连接'
        ]
        task.sleep_unattended = Mock()
        task.sleep = Mock()
        task.log_info = Mock()
        task.tr = lambda text: text

        # Simulate: t=0 start (deadline=10), t=1 first OCR sees shaders, t=11 hits deadline and extends to 21,
        # t=12 second OCR sees login screen -> returns False (ready for login).
        clock = iter([0, 1, 11, 21, 12])
        with patch('src.task.BaseWWTask.og', SimpleNamespace(my_app=SimpleNamespace(logged_in=False))), \
                patch('src.task.BaseWWTask.time.monotonic', side_effect=lambda: next(clock)):
            result = task.recover_login_after_update(account_key='acct', time_out=10, max_progress_extensions=1)
        self.assertFalse(result)

    def test_custom_flow_wait_restart_signal_breaks_settle_time(self):
        from src.task.CustomFlowTask import CustomFlowTask

        ocr_frames = iter([
            [],  # frame 1 triggers update restart
            [],  # frame 2 after restart still loading
            [],  # frame 3 enters world
        ])
        restarts = iter([True, False, False])
        world = iter([False, True])
        wait_calls = []

        def settle_wait_until(fn, time_out=0, settle_time=0, raise_if_not_found=False):
            wait_calls.append((time_out, settle_time))
            # Poll multiple times like TaskExecutor.wait_condition with settle_time=2.
            for _ in range(5):
                if fn():
                    return True
            return False

        task = SimpleNamespace(
            ocr=lambda: next(ocr_frames),
            check_update_restart_during_login=lambda texts=None: next(restarts),
            find_boxes=lambda texts, match=None: [],
            _login_combo=lambda: None,
            in_team_and_world=lambda: next(world),
            wait_until=settle_wait_until,
            sleep=lambda s: None,
            log_info=Mock(),
            set_flow_detail=Mock(),
            tr=lambda text: text,
            logged_in=False,
            _update_restart_pending=False,
            _login_restart_detected=False,
        )
        CustomFlowTask._wait_for_login_or_main(task, time_out=180, max_update_restarts=2)
        self.assertEqual(len(wait_calls), 2)
        self.assertTrue(task.logged_in)


if __name__ == '__main__':
    unittest.main()
