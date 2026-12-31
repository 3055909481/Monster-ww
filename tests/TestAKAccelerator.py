"""国际服 AK 自动加速：开关、触发条件、启停顺序、失败降级。

全部在无 AK/无 win32 环境下用 mock 验证，不依赖真实加速器或网络。
"""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src import ak_accelerator as ak
from src import ak_accel_patch as patch_mod

REPO = Path(__file__).resolve().parents[1]


class TestAKAcceleratorConfig(unittest.TestCase):
    def test_switch_defaults_off_in_config_source(self):
        """开关必须默认关闭，保证不装 AK 的用户行为完全不变。"""
        source = (REPO / 'config.py').read_text(encoding='utf-8')
        self.assertIn("'Auto Accelerate Global Server with AK': False", source)

    def test_global_server_constant_exists(self):
        source = (REPO / 'config.py').read_text(encoding='utf-8')
        self.assertIn("SERVER_GLOBAL = '国际服'", source)


class TestAKAcceleratorStart(unittest.TestCase):
    def setUp(self):
        self.ctrl = ak.AKAccelerator(ak_exe=r'D:\AK\AK.exe',
                                     log_info=lambda m: None,
                                     log_warning=lambda m: None)
        self.ctrl._log_size = lambda: 0

    def test_missing_exe_skips_without_exception(self):
        with patch.object(ak.os.path, 'isfile', return_value=False):
            self.assertFalse(self.ctrl.start())
        self.assertFalse(self.ctrl._accel_started)

    def test_success_detected_by_gameid(self):
        self.ctrl._log_contains = lambda needle, since_pos=0: (
            10 if needle in ('加速成功', 'gameid:4642') else None)
        with patch.object(ak.os.path, 'isfile', return_value=True), \
                patch.object(ak.os, 'startfile', create=True) as sf:
            ok = self.ctrl.start()
        self.assertTrue(ok)
        self.assertTrue(self.ctrl._accel_started)
        sf.assert_called_once_with('ak://-oneaccel=4642')

    def test_other_game_success_is_not_treated_as_ours(self):
        """日志出现"加速成功"但 gameid 不是 4642 时不能被误判为成功。"""
        calls = {'n': 0}

        def fake_contains(needle, since_pos=0):
            if needle == '加速成功':
                calls['n'] += 1
                return 10
            return None  # gameid 不匹配

        self.ctrl._log_contains = fake_contains
        with patch.object(ak.os.path, 'isfile', return_value=True), \
                patch.object(ak.os, 'startfile', create=True), \
                patch.object(ak.time, 'time', side_effect=[0, 100]):
            ok = self.ctrl.start(timeout=1)
        self.assertFalse(ok)

    def test_timeout_degrades_to_warning_not_raise(self):
        self.ctrl._log_contains = lambda needle, since_pos=0: None
        with patch.object(ak.os.path, 'isfile', return_value=True), \
                patch.object(ak.os, 'startfile', create=True), \
                patch.object(ak.time, 'time', side_effect=[0, 100]):
            ok = self.ctrl.start(timeout=1)
        self.assertFalse(ok)
        self.assertFalse(self.ctrl._accel_started)

    def test_already_accelerating_in_log_skips_protocol(self):
        """AK 进程已在加速鸣潮国际服时直接确认开启，不重复触发协议或超时。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'ak_20261214.log'
            log_path.write_text(
                '20:00:00 加速进度：模式四 加速成功\n20:00:00 [加速信息]gameid:4642 gamename:鸣潮国际服\n',
                encoding='utf-8',
            )
            self.ctrl._ak_processes = lambda: [object()]
            self.ctrl._latest_log = lambda: str(log_path)
            with patch.object(ak.os.path, 'isfile', return_value=True), \
                    patch.object(ak.os, 'startfile', create=True) as sf:
                ok = self.ctrl.start(timeout=1)
            self.assertTrue(ok)
            self.assertTrue(self.ctrl._accel_started)
            sf.assert_not_called()

    def test_stopped_in_log_is_not_treated_as_already_accelerating(self):
        """停止加速标记出现在加速成功之后时，必须重新触发一键加速。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'ak_20261214.log'
            log_path.write_text(
                '20:00:00 加速成功 [加速信息]gameid:4642\n20:10:00 停止加速：source(0)\n20:10:01 退出消息窗口\n',
                encoding='utf-8',
            )
            self.ctrl._ak_processes = lambda: [object()]
            self.ctrl._latest_log = lambda: str(log_path)
            self.ctrl._log_contains = lambda needle, since_pos=0: (
                10 if needle in ('加速成功', 'gameid:4642') else None)
            with patch.object(ak.os.path, 'isfile', return_value=True), \
                    patch.object(ak.os, 'startfile', create=True) as sf:
                ok = self.ctrl.start(timeout=1)
            self.assertTrue(ok)
            sf.assert_called_once_with('ak://-oneaccel=4642')

    def test_no_process_is_not_treated_as_already_accelerating(self):
        """AK 进程未运行时，即使旧日志有加速成功也不能误判为正在加速。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'ak_20261214.log'
            log_path.write_text('20:00:00 加速成功 [加速信息]gameid:4642\n', encoding='utf-8')
            self.ctrl._ak_processes = lambda: []
            self.ctrl._latest_log = lambda: str(log_path)
            self.assertFalse(self.ctrl._is_already_accelerating())

    def test_mid_timeout_retries_oneaccel_protocol(self):
        """等待过半仍未见到加速成功时重试一次一键加速协议。"""
        calls = {'n': 0}

        def fake_contains(needle, since_pos=0):
            if calls['n'] >= 2 and needle in ('加速成功', 'gameid:4642'):
                return 10
            return None

        def fake_sleep(_):
            calls['n'] += 1

        self.ctrl._ak_processes = lambda: []
        self.ctrl._log_contains = fake_contains
        with patch.object(ak.os.path, 'isfile', return_value=True), \
                patch.object(ak.os, 'startfile', create=True) as sf, \
                patch.object(ak.time, 'time', side_effect=[0, 1, 13, 14]), \
                patch.object(ak.time, 'sleep', side_effect=fake_sleep):
            ok = self.ctrl.start(timeout=24)
        self.assertTrue(ok)
        self.assertEqual(sf.call_count, 2)

    def test_start_ensures_main_window_visible_on_success(self):
        self.ctrl._log_contains = lambda needle, since_pos=0: (
            10 if needle in ('加速成功', 'gameid:4642') else None)
        with patch.object(ak.os.path, 'isfile', return_value=True), \
                patch.object(ak.os, 'startfile', create=True), \
                patch.object(self.ctrl, '_ensure_main_window_visible', return_value=True) as ensure:
            ok = self.ctrl.start()
        self.assertTrue(ok)
        ensure.assert_called_once()

    def test_start_ensures_main_window_visible_when_already_accelerating(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'ak_20261214.log'
            log_path.write_text(
                '20:00:00 加速进度：模式四 加速成功\n20:00:00 [加速信息]gameid:4642 gamename:鸣潮国际服\n',
                encoding='utf-8',
            )
            self.ctrl._ak_processes = lambda: [object()]
            self.ctrl._latest_log = lambda: str(log_path)
            with patch.object(ak.os.path, 'isfile', return_value=True), \
                    patch.object(ak.os, 'startfile', create=True) as sf, \
                    patch.object(self.ctrl, '_ensure_main_window_visible', return_value=True) as ensure:
                ok = self.ctrl.start(timeout=1)
        self.assertTrue(ok)
        sf.assert_not_called()
        ensure.assert_called_once()

    def test_ensure_main_window_visible_restores_hidden_window(self):
        with patch.object(self.ctrl, '_find_ak_windows', side_effect=[[], [42]]), \
                patch.object(self.ctrl, '_show_ak_window', return_value=True) as show, \
                patch.object(self.ctrl, '_launch_ak_main_window') as launch:
            self.assertTrue(self.ctrl._ensure_main_window_visible())
        show.assert_called_once_with(42)
        launch.assert_not_called()

    def test_ensure_main_window_visible_launches_ak_exe_when_process_has_no_window(self):
        with patch.object(self.ctrl, '_find_ak_windows', side_effect=[[], [], [99]]), \
                patch.object(self.ctrl, '_ak_processes', return_value=[object()]), \
                patch.object(self.ctrl, '_launch_ak_main_window', return_value=True) as launch, \
                patch.object(ak.time, 'sleep', return_value=None):
            self.assertTrue(self.ctrl._ensure_main_window_visible(wait_timeout=1.0))
        launch.assert_called_once()


class TestAKAcceleratorStop(unittest.TestCase):
    def setUp(self):
        self.ctrl = ak.AKAccelerator(ak_exe=r'D:\AK\AK.exe',
                                     log_info=lambda m: None,
                                     log_warning=lambda m: None)

    def test_graceful_close_then_confirm_exit(self):
        """先 WM_CLOSE，确认窗口消失即完成，不触发强杀。"""
        self.ctrl._accel_started = True
        self.ctrl._find_ak_windows = lambda: [1]
        with patch.object(self.ctrl, '_close_ak_windows', return_value=True) as close, \
                patch.object(self.ctrl, '_wait_ak_exit', return_value=True) as wait, \
                patch.object(self.ctrl, '_force_kill_ak') as kill:
            self.ctrl.stop()
        close.assert_called_once()
        wait.assert_called_once()
        kill.assert_not_called()
        self.assertFalse(self.ctrl._accel_started)

    def test_timeout_falls_back_to_force_kill(self):
        self.ctrl._accel_started = True
        self.ctrl._find_ak_windows = lambda: [1]
        with patch.object(self.ctrl, '_close_ak_windows', return_value=True), \
                patch.object(self.ctrl, '_wait_ak_exit', return_value=False), \
                patch.object(self.ctrl, '_force_kill_ak') as kill:
            self.ctrl.stop()
        kill.assert_called_once()

    def test_no_accel_and_no_window_is_noop(self):
        self.ctrl._find_ak_windows = lambda: []
        with patch.object(self.ctrl, '_close_ak_windows') as close:
            self.ctrl.stop()
        close.assert_not_called()


class TestAKAccelPatch(unittest.TestCase):
    def test_should_accelerate_requires_switch_and_global_server(self):
        with patch('config.ak_accel_enabled', return_value=False), \
                patch('config.get_current_server', return_value='国际服'), \
                patch('src.schedule_runtime.scheduled_server', return_value=None):
            self.assertFalse(patch_mod._should_accelerate())
        with patch('config.ak_accel_enabled', return_value=True), \
                patch('config.get_current_server', return_value='国服'), \
                patch('src.schedule_runtime.scheduled_server', return_value=None):
            self.assertFalse(patch_mod._should_accelerate())
        with patch('config.ak_accel_enabled', return_value=True), \
                patch('config.get_current_server', return_value='国际服'), \
                patch('src.schedule_runtime.scheduled_server', return_value=None):
            self.assertTrue(patch_mod._should_accelerate())

    def test_scheduled_server_wins_over_stale_override(self):
        """定时任务的 --schedule-server 权威：残留 override=国际服但本次定时国服时不加速。"""
        with patch('config.ak_accel_enabled', return_value=True), \
                patch('config.get_current_server', return_value='国际服'), \
                patch('src.schedule_runtime.scheduled_server', return_value='国服'):
            self.assertFalse(patch_mod._should_accelerate())
        with patch('config.ak_accel_enabled', return_value=True), \
                patch('config.get_current_server', return_value='国服'), \
                patch('src.schedule_runtime.scheduled_server', return_value='国际服'):
            self.assertTrue(patch_mod._should_accelerate())

    def test_missing_config_degrades_to_no_accel(self):
        with patch.dict(sys.modules, {'config': None}):
            self.assertFalse(patch_mod._should_accelerate())

    def test_schedule_import_failure_falls_back_to_global(self):
        """schedule_runtime 导入异常时仍能按全局配置判断，不整体失效。"""
        with patch('config.ak_accel_enabled', return_value=True), \
                patch('config.get_current_server', return_value='国际服'), \
                patch('src.schedule_runtime.scheduled_server', side_effect=ImportError):
            self.assertTrue(patch_mod._should_accelerate())

    def test_trigger_tasks_do_not_start_accel(self):
        """trigger 任务不触发加速，避免常驻任务频繁启停 AK。"""
        original_prepare = patch_mod._original_prepare
        original_owned = patch_mod._accel_owned
        patch_mod._original_prepare = lambda self, is_trigger: None
        patch_mod._accel_owned = False
        try:
            fake_executor = types.SimpleNamespace(
                current_task=None, exit_event=types.SimpleNamespace(is_set=lambda: False))
            with patch.object(patch_mod, '_should_accelerate', return_value=True), \
                    patch('src.ak_accelerator.accelerator') as acc:
                patch_mod._patched_prepare_task_for_run(fake_executor, True)
            acc.return_value.start.assert_not_called()
            self.assertFalse(patch_mod._accel_owned)
        finally:
            patch_mod._original_prepare = original_prepare
            patch_mod._accel_owned = original_owned

    def test_global_onetime_task_starts_accel(self):
        original_prepare = patch_mod._original_prepare
        original_owned = patch_mod._accel_owned
        patch_mod._original_prepare = lambda self, is_trigger: None
        patch_mod._accel_owned = False
        try:
            fake_executor = types.SimpleNamespace(
                current_task=None, exit_event=types.SimpleNamespace(is_set=lambda: False))
            with patch.object(patch_mod, '_should_accelerate', return_value=True), \
                    patch('config.ak_exe_path', return_value=''), \
                    patch('src.ak_accelerator.accelerator') as acc:
                acc.return_value.start.return_value = True
                patch_mod._patched_prepare_task_for_run(fake_executor, False)
            acc.return_value.start.assert_called_once()
            self.assertTrue(patch_mod._accel_owned)
        finally:
            patch_mod._original_prepare = original_prepare
            patch_mod._accel_owned = original_owned

    def test_finish_stops_only_owned_accel(self):
        original_finish = patch_mod._original_finish
        original_owned = patch_mod._accel_owned
        patch_mod._original_finish = lambda self, task, is_trigger: None
        try:
            patch_mod._accel_owned = False
            with patch('src.ak_accelerator.accelerator') as acc:
                patch_mod._patched_finish_task(None, None, False)
            acc.return_value.stop.assert_not_called()

            patch_mod._accel_owned = True
            with patch('config.ak_exe_path', return_value=''), \
                    patch('src.ak_accelerator.accelerator') as acc:
                patch_mod._patched_finish_task(None, None, False)
            acc.return_value.stop.assert_called_once()
            self.assertFalse(patch_mod._accel_owned)
        finally:
            patch_mod._original_finish = original_finish
            patch_mod._accel_owned = original_owned


if __name__ == '__main__':
    unittest.main()
