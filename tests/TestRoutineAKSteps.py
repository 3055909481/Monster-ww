"""日常一条龙的显式 AK 加速器启停步骤。

步骤注册表、服务器条件、启停调用与失败降级都在无 AK/无 win32 环境下验证；
流水线任务模块依赖 win32api，用源码守卫锁定它把步骤转发给纯 Python 的适配器。
"""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import ak_accelerator as ak
from src.daily_report import ENTRY_META
from src.task.routine.AKStep import (
    AK_SERVER_ANY, AK_SERVER_GLOBAL, AK_SERVER_KEY, AK_SERVER_OPTIONS,
    AK_START, AK_STOP, resolve_server, run_ak_step, server_matches,
)
from src.task.routine.FlowSteps import (
    ENTRIES_BY_ID as FLOW_ENTRIES_BY_ID, default_items as flow_default_items,
    normalize_items as normalize_flow_items,
)
from src.task.routine.RoutinePlans import ENTRIES_BY_ID

ROOT = Path(__file__).resolve().parents[1]
ROUTINE_SOURCE = (ROOT / 'src' / 'task' / 'RoutineTask.py').read_text(encoding='utf-8')
FLOW_SOURCE = (ROOT / 'src' / 'task' / 'CustomFlowTask.py').read_text(encoding='utf-8')


class TestRoutineAKRegistry(unittest.TestCase):
    def test_both_steps_are_available_with_server_condition(self):
        for entry_id in (AK_START, AK_STOP):
            with self.subTest(entry_id=entry_id):
                entry = ENTRIES_BY_ID[entry_id]
                self.assertEqual(entry.group, '工具')
                self.assertEqual(entry.default_config[AK_SERVER_KEY], AK_SERVER_GLOBAL)
                self.assertEqual(set(entry.config_type[AK_SERVER_KEY]['options']),
                                 set(AK_SERVER_OPTIONS))
                self.assertTrue(entry.description.endswith('。'))

    def test_default_plan_is_unchanged(self):
        """老计划不该凭空多出两个步骤，必须用户显式添加。"""
        from src.task.routine.RoutinePlans import default_items
        self.assertNotIn(AK_START, [item['id'] for item in default_items()])
        self.assertNotIn(AK_STOP, [item['id'] for item in default_items()])

    def test_daily_report_knows_the_labels(self):
        self.assertEqual(ENTRY_META[AK_START][0], '启动 AK 加速器')
        self.assertEqual(ENTRY_META[AK_STOP][0], '停止 AK 加速器')
        self.assertEqual(ENTRY_META[AK_START][1], 0)


class TestAKServerCondition(unittest.TestCase):
    def test_default_applies_to_global_only(self):
        self.assertTrue(server_matches({}, '国际服'))
        self.assertFalse(server_matches({}, '国服'))
        self.assertFalse(server_matches({}, ''))

    def test_any_server_always_runs(self):
        self.assertTrue(server_matches({AK_SERVER_KEY: AK_SERVER_ANY}, '国服'))
        self.assertTrue(server_matches({AK_SERVER_KEY: AK_SERVER_ANY}, ''))

    def test_explicit_cn_only_runs_on_cn(self):
        self.assertTrue(server_matches({AK_SERVER_KEY: '国服'}, '国服'))
        self.assertFalse(server_matches({AK_SERVER_KEY: '国服'}, '国际服'))

    def test_scheduled_server_wins(self):
        fake = types.ModuleType('src.schedule_runtime')
        fake.scheduled_server = lambda: '国际服'
        fake.scheduled_account = lambda: None
        fake.current_account = lambda: None
        with patch.dict(sys.modules, {'src.schedule_runtime': fake}):
            self.assertEqual(resolve_server(), '国际服')

    def test_flow_selected_server_wins(self):
        """任务流里 start_game 选的服务器比定时任务/账号绑定更权威。"""
        fake = types.ModuleType('src.schedule_runtime')
        fake.scheduled_server = lambda: '国服'
        fake.scheduled_account = lambda: None
        fake.current_account = lambda: None
        with patch.dict(sys.modules, {'src.schedule_runtime': fake}):
            self.assertEqual(resolve_server(preferred='国际服'), '国际服')


class TestAKStepRuntime(unittest.TestCase):
    def setUp(self):
        self.messages = []
        from src import ak_accel_patch
        self._owned = ak_accel_patch._accel_owned

    def tearDown(self):
        from src import ak_accel_patch
        ak_accel_patch._accel_owned = self._owned

    def _callbacks(self):
        return (lambda m: self.messages.append(('info', m)),
                lambda m: self.messages.append(('warning', m)))

    def test_start_uses_accelerator_with_configured_exe(self):
        info, warning = self._callbacks()
        ctrl = MagicMock()
        ctrl.start.return_value = True
        with patch('src.ak_accelerator.accelerator', return_value=ctrl):
            result = run_ak_step(AK_START, {}, server='国际服', log_info=info,
                                 log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        self.assertTrue(result)
        ctrl.start.assert_called_once()
        self.assertEqual(ctrl.start.call_args.kwargs['ak_exe'], r'D:\AK\AK.exe')
        ctrl.stop.assert_not_called()

    def test_stop_uses_accelerator(self):
        info, warning = self._callbacks()
        ctrl = MagicMock()
        with patch('src.ak_accelerator.accelerator', return_value=ctrl):
            result = run_ak_step(AK_STOP, {}, server='国际服', log_info=info,
                                 log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        self.assertTrue(result)
        ctrl.stop.assert_called_once()
        ctrl.start.assert_not_called()

    def test_start_hands_ownership_to_executor_cleanup(self):
        """只加启动步骤忘了加停止时，执行器结束时仍会兜底停止加速。"""
        from src import ak_accel_patch

        info, warning = self._callbacks()
        ctrl = MagicMock()
        ctrl.start.return_value = True
        ak_accel_patch._accel_owned = False
        with patch('src.ak_accelerator.accelerator', return_value=ctrl):
            run_ak_step(AK_START, {}, server='国际服', log_info=info,
                        log_warning=warning, ak_exe=r'D:\AK\AK.exe')
            self.assertTrue(ak_accel_patch._accel_owned)
            run_ak_step(AK_STOP, {}, server='国际服', log_info=info,
                        log_warning=warning, ak_exe=r'D:\AK\AK.exe')
            self.assertFalse(ak_accel_patch._accel_owned)

    def test_wrong_server_skips_without_touching_accelerator(self):
        info, warning = self._callbacks()
        with patch('src.ak_accelerator.accelerator') as acc:
            result = run_ak_step(AK_START, {}, server='国服', log_info=info,
                                 log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        self.assertIsNone(result)
        acc.assert_not_called()
        self.assertTrue(any('跳过' in message for _, message in self.messages))

    def test_any_server_start_on_cn(self):
        info, warning = self._callbacks()
        ctrl = MagicMock()
        ctrl.start.return_value = True
        with patch('src.ak_accelerator.accelerator', return_value=ctrl):
            run_ak_step(AK_START, {AK_SERVER_KEY: AK_SERVER_ANY}, server='国服',
                        log_info=info, log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        ctrl.start.assert_called_once()

    def test_accelerator_failure_is_logged_only(self):
        info, warning = self._callbacks()
        ctrl = MagicMock()
        ctrl.start.return_value = False
        with patch('src.ak_accelerator.accelerator', return_value=ctrl):
            result = run_ak_step(AK_START, {}, server='国际服', log_info=info,
                                 log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        self.assertFalse(result)
        # 失败细节由 AKAccelerator.start 自己记日志；步骤只负责继续流水线。
        self.assertTrue(any('启动 AK' in message for _, message in self.messages))

    def test_accelerator_exception_does_not_break_pipeline(self):
        info, warning = self._callbacks()
        with patch('src.ak_accelerator.accelerator', side_effect=RuntimeError('AK gone')):
            result = run_ak_step(AK_START, {}, server='国际服', log_info=info,
                                 log_warning=warning, ak_exe=r'D:\AK\AK.exe')
        self.assertFalse(result)
        self.assertTrue(any('AK gone' in message for _, message in self.messages))


class TestAKStartIdempotent(unittest.TestCase):
    def test_already_started_skips_duplicate_protocol(self):
        ctrl = ak.AKAccelerator(ak_exe=r'D:\AK\AK.exe')
        ctrl._accel_started = True
        with patch.object(ak.os.path, 'isfile', return_value=False) as isfile:
            self.assertTrue(ctrl.start())
        isfile.assert_not_called()


class TestRoutineWiring(unittest.TestCase):
    def test_pipeline_dispatches_both_steps(self):
        self.assertIn('from src.task.routine.AKStep import', ROUTINE_SOURCE)
        self.assertIn("elif entry_id in (AK_START, AK_STOP):", ROUTINE_SOURCE)
        self.assertIn('self._ak_control_step(entry_id, params)', ROUTINE_SOURCE)
        self.assertIn('run_ak_step(entry_id, params, server=server,', ROUTINE_SOURCE)


class TestCustomFlowAKRegistry(unittest.TestCase):
    def test_both_steps_are_available_in_flow_editor(self):
        for entry_id in (AK_START, AK_STOP):
            with self.subTest(entry_id=entry_id):
                entry = FLOW_ENTRIES_BY_ID[entry_id]
                self.assertEqual(entry.default_config[AK_SERVER_KEY], AK_SERVER_GLOBAL)
                self.assertEqual(set(entry.config_type[AK_SERVER_KEY]['options']),
                                 set(AK_SERVER_OPTIONS))
                self.assertTrue(entry.description.endswith('。'))
                self.assertEqual(set(entry.config_description), set(entry.default_config))

    def test_normalize_keeps_server_condition(self):
        items = normalize_flow_items([
            {'id': AK_START, 'params': {AK_SERVER_KEY: AK_SERVER_ANY}},
            {'id': AK_STOP, 'params': {'不存在': 'x'}},
        ])
        self.assertEqual(items[0]['params'][AK_SERVER_KEY], AK_SERVER_ANY)
        self.assertEqual(items[1]['params'][AK_SERVER_KEY], AK_SERVER_GLOBAL)

    def test_default_flow_is_unchanged(self):
        ids = [item['id'] for item in flow_default_items()]
        self.assertNotIn(AK_START, ids)
        self.assertNotIn(AK_STOP, ids)


class TestCustomFlowWiring(unittest.TestCase):
    def test_flow_dispatches_both_steps(self):
        self.assertIn('from src.task.routine.AKStep import', FLOW_SOURCE)
        self.assertIn("elif step_id in (AK_START, AK_STOP):", FLOW_SOURCE)
        self.assertIn('self._ak_flow_step(step_id, params)', FLOW_SOURCE)
        self.assertIn('resolve_server(folder, preferred=', FLOW_SOURCE)
        self.assertIn('run_ak_step(step_id, params, server=server,', FLOW_SOURCE)


if __name__ == '__main__':
    unittest.main()
