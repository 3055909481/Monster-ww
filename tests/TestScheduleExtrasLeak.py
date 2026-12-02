"""计划任务额外参数不得跨任务残留（任务流/服务器串到上一个任务）。"""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src import schedule_patch as sp


class ManagerStub:
    def _generate_task_xml(self, *args, **kwargs):
        return '<Arguments>main.py -t src.task.CustomFlowTask.CustomFlowTask -e</Arguments>'


class TestScheduleExtrasLeak(unittest.TestCase):
    def setUp(self):
        sp._reset_extras()

    def tearDown(self):
        sp._reset_extras()

    def test_take_extras_clears_global_state(self):
        sp._LAST_EXTRAS.update({
            'plan': '国际服清体力', 'account': 'user@example.com', 'server': '国际服'})
        extras = sp._take_extras()
        self.assertEqual(extras['plan'], '国际服清体力')
        self.assertEqual(extras['server'], '国际服')
        self.assertEqual(sp._LAST_EXTRAS, {'plan': '', 'account': '', 'server': ''})

    def test_generate_consumes_manager_extras_once(self):
        fake_ws = types.ModuleType('Mon.util.windows_schedule')
        fake_ws.WindowsScheduleManager = ManagerStub
        fake_util = types.ModuleType('Mon.util')
        fake_util.windows_schedule = fake_ws
        with patch.dict(sys.modules, {
                'Mon.util': fake_util,
                'Mon.util.windows_schedule': fake_ws}):
            sp._patch_create_task()

        manager = ManagerStub()
        manager._next_plan = '国际服清体力'
        manager._next_server = '国际服'
        xml = manager._generate_task_xml()
        self.assertIn('--routine-plan "国际服清体力"', xml)
        self.assertIn('--schedule-server "国际服"', xml)
        self.assertEqual(manager._next_plan, '')
        self.assertEqual(manager._next_server, '')

        # 后续非 UI 触发的 XML 生成不能再继承上一次选择
        second = manager._generate_task_xml()
        self.assertNotIn('--routine-plan', second)
        self.assertNotIn('--schedule-server', second)

    def test_task_created_failure_still_clears_state(self):
        from Mon.ui.qt.tasks import ScheduleTaskTab as mod

        original = mod.ScheduleTaskTab.on_task_created

        def raising(self, *args, **kwargs):
            raise RuntimeError('create failed')

        mod.ScheduleTaskTab.on_task_created = raising
        sp._patch_task_created()
        try:
            tab = mod.ScheduleTaskTab.__new__(mod.ScheduleTaskTab)
            tab.schedule_manager = types.SimpleNamespace()
            tab.schedule_manager._next_plan = '国服清体力'
            sp._LAST_EXTRAS['plan'] = '国际服清体力'
            sp._LAST_EXTRAS['server'] = '国际服'
            with self.assertRaises(RuntimeError):
                tab.on_task_created('name', 1, None, 0, 21, 30, True)
            self.assertEqual(tab.schedule_manager._next_plan, '')
            self.assertEqual(sp._LAST_EXTRAS['plan'], '')
            self.assertEqual(sp._LAST_EXTRAS['server'], '')
        finally:
            mod.ScheduleTaskTab.on_task_created = original

    def test_dialog_init_and_generate_guards_present(self):
        source = Path('src/schedule_patch.py').read_text(encoding='utf-8')
        self.assertGreaterEqual(source.count('_reset_extras()'), 4)
        self.assertIn('_set_manager_extras(manager, _take_extras())', source)
        self.assertIn('_clear_manager_extras(self)', source)


if __name__ == '__main__':
    unittest.main()
