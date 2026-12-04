"""诊断日志守卫：关键异常路径必须输出可检索的结构化日志。

复盘 v1.1.33~v1.1.36 的问题时，最耗时的是判断「失败发生在哪个阶段、目标账号
是谁、当前账号是谁、有没有截图」。这个测试锁住新增的诊断埋点，避免后续改动
把定位信息又删掉。
"""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def source(relative_path):
    return (ROOT / relative_path).read_text(encoding='utf-8')


class TestDiagnosticLoggingGuards(unittest.TestCase):

    def test_custom_flow_logs_login_decisions_and_failure_context(self):
        text = source('src/task/CustomFlowTask.py')
        for needle in (
            'def _flow_diag(',
            'flow diagnostic [%s]',
            'login-attempt',
            'login-combo',
            'login-success',
            'login-restarted',
            'account-list-combo',
            'login-step-start',
            'login-step-skip',
            'run-task-account-check',
            'step-failed',
            'account-step-cancelled',
            'screenshot=shot',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_routine_logs_account_selection_and_world_confirmation(self):
        text = source('src/task/RoutineTask.py')
        for needle in (
            'def _routine_diag(',
            'routine diagnostic [%s]',
            'select-combo',
            'select-combo-confirm',
            'select-ocr-candidates',
            'select-not-found',
            'login-click-fallback',
            'login-world-timeout',
            'login-world-confirmed',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_base_task_logs_update_restart_and_resource_recovery(self):
        text = source('src/task/BaseWWTask.py')
        for needle in (
            'def _base_diag(',
            'runtime diagnostic [%s]',
            'diagnostic screenshot saved',
            'update-restart-hwnd-change',
            'restart-account-check',
            'recovery-start',
            'recovery-world-mismatch',
            'recovery-timeout',
            'resource-verify-detected',
            'resource-wait-connected',
            'resource-verify-handler-start',
            'resource-verify-recovered',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_runtime_patch_logs_empty_frames_with_duration_and_screenshot(self):
        text = source('src/runtime_diagnostics_patch.py')
        for needle in (
            'diagnostic desktop screenshot saved',
            'first_empty',
            'consecutive empty frames for',
            'frames resumed after',
            'capture diagnostic screenshot:',
            'focus diagnostic screenshot:',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_game_launch_skip_logs_task_and_flow(self):
        text = source('src/flow_start_patch.py')
        self.assertIn('skipping framework start_device task=%s flow=%s', text)

    def test_auto_combat_failure_logs_exception_type_and_traceback(self):
        text = source('src/task/AutoCombatTask.py')
        self.assertIn("auto combat run failed: %s: %r", text)
        self.assertIn('auto combat error traceback:', text)


class TestDiagnosticScreenshotPath(unittest.TestCase):

    def test_diag_screenshot_returns_path_for_caller_logs(self):
        import numpy as np

        from src.task.BaseWWTask import BaseWWTask

        frame = np.zeros((4, 4, 3), dtype='uint8')
        task = SimpleNamespace(
            _diag_last_shot_time=0,
            executor=SimpleNamespace(frame=frame),
        )
        with patch('cv2.imwrite', return_value=True) as imwrite, \
                patch('os.makedirs') as makedirs:
            path = BaseWWTask._diag_screenshot(task, 'unit_tag')

        makedirs.assert_called_once()
        imwrite.assert_called_once()
        self.assertIsNotNone(path)
        self.assertIn('screenshots', path)
        self.assertIn('unit_tag_', path)
        self.assertTrue(path.endswith('.png'))


if __name__ == '__main__':
    unittest.main()
