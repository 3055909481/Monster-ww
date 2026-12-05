"""资源校验失败弹窗检测、修复重启恢复与续跑的守卫测试。"""

import ast
import unittest
from pathlib import Path

from src.task.BaseWWTask import BaseWWTask
from src.task.CustomFlowTask import CustomFlowTask
from src.task.RoutineTask import RoutineTask


ROOT = Path(__file__).resolve().parents[1]


SOURCE_PATHS = {
    BaseWWTask.__name__: 'src/task/BaseWWTask.py',
    CustomFlowTask.__name__: 'src/task/CustomFlowTask.py',
    RoutineTask.__name__: 'src/task/RoutineTask.py',
}


def _source(cls):
    """从源文件读取类定义。

    编译构建会把运行时模块打成 pyd，inspect.getsource 在这些模块上会抛出
    OSError: source code not available。这里改为读取随仓库保留的源文件，
    并用 AST 截取类定义，守卫范围与 inspect.getsource 一致。
    """
    source = (ROOT / SOURCE_PATHS[cls.__name__]).read_text(encoding='utf-8')
    tree = ast.parse(source)
    node = next(n for n in tree.body
                if isinstance(n, ast.ClassDef) and n.name == cls.__name__)
    return ast.get_source_segment(source, node)


class TestResourceVerifyRecovery(unittest.TestCase):
    def test_dialog_text_covers_simplified_traditional_and_english(self):
        from src.task import BaseWWTask as module
        joined = ' '.join(pattern.pattern for pattern in module.RESOURCE_VERIFY_FAIL_TEXTS)
        self.assertIn('资源校验失败', joined)
        self.assertIn('資源校驗失敗', joined)
        self.assertIn('resource verification failed', joined)

    def test_ocr_hook_detects_dialog_and_saves_screenshot(self):
        source = _source(BaseWWTask)
        self.assertIn('def ocr(self, *args, **kwargs)', source)
        self.assertIn('self._check_resource_verify_failure(result, frame=frame)', source)
        self.assertIn('self._diag_screenshot(', source)
        self.assertIn("os.path.join(os.getcwd(), 'screenshots', 'diagnostics')", source)

    def test_confirm_does_not_manually_relaunch_game(self):
        methods = _source(BaseWWTask)
        self.assertIn('def _handle_resource_verify_failure', methods)
        self.assertIn('RESOURCE_VERIFY_CONFIRM_TEXTS', methods)
        self.assertIn('self._wait_resource_verify_restart()', methods)
        self.assertIn('self.recover_login_after_update(', methods)
        # 修复期间绝不能 start_device，否则与启动器修复进程叠成两份客户端
        handler = methods.split('def _handle_resource_verify_failure')[1]
        self.assertNotIn('start_device(', handler)

    def test_wait_for_repair_does_not_kill_or_start_game(self):
        methods = _source(BaseWWTask)
        waiter = methods.split('def _wait_resource_verify_restart')[1].split('def _handle_')[0]
        self.assertIn('self._game_client_process_names()', waiter)
        self.assertIn('self._game_window_connected()', waiter)
        self.assertNotIn('stop_hwnd(', waiter)
        self.assertNotIn('start_device(', waiter)

    def test_target_account_falls_back_to_schedule_runtime(self):
        source = _source(BaseWWTask)
        self.assertIn("for name in ('_flow_account_key', 'account_key')", source)
        self.assertIn('from src.schedule_runtime import current_account', source)

    def test_flow_records_target_account(self):
        flow = _source(CustomFlowTask)
        self.assertIn('self._flow_account_key = account_key', flow)

    def test_flow_retries_step_once_after_restart(self):
        flow = _source(CustomFlowTask)
        self.assertIn('def _run_step_with_restart_retry', flow)
        self.assertIn('self._run_step_with_restart_retry(step_id, params)', flow)
        self.assertIn('for attempt in range(2)', flow)
        self.assertIn('self._resource_verify_recovered', flow)

    def test_routine_retries_step_once_after_restart(self):
        routine = _source(RoutineTask)
        self.assertIn('def _run_entry_with_restart_retry', routine)
        self.assertIn('self._run_entry_with_restart_retry(entry_id, item[\'params\'])', routine)
        self.assertIn('for attempt in range(2)', routine)

    def test_runtime_diagnostics_patch_installed(self):
        main = (ROOT / 'main.py').read_text(encoding='utf-8')
        bootstrap = (ROOT / 'src' / 'bootstrap.py').read_text(encoding='utf-8')
        self.assertIn('from src.bootstrap import bootstrap', main)
        self.assertIn('"src.runtime_diagnostics_patch"', bootstrap)
        patch = (ROOT / 'src' / 'runtime_diagnostics_patch.py').read_text(encoding='utf-8')
        self.assertIn("'click', 'send_key'", patch)
        self.assertIn('window.bring_to_front()', patch)
        self.assertIn('_save_desktop_screenshot(', patch)
        self.assertIn('BaseCaptureMethod.get_frame', patch)


if __name__ == '__main__':
    unittest.main()
