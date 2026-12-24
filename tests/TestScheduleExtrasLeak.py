"""计划任务额外参数不得跨任务残留（任务流/服务器串到上一个任务）。"""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src import schedule_patch as sp


class ManagerStub:
    def _generate_task_xml(self, *args, **kwargs):
        return (
            '<Task><Settings><StartWhenAvailable>true</StartWhenAvailable></Settings>'
            '<Actions><Exec><Arguments>main.py -t src.task.CustomFlowTask.CustomFlowTask -e</Arguments>'
            '</Exec></Actions></Task>'
        )


class TestScheduleExtrasLeak(unittest.TestCase):
    def setUp(self):
        sp._reset_extras()

    def tearDown(self):
        sp._reset_extras()

    def test_take_extras_clears_global_state(self):
        sp._LAST_EXTRAS.update({
            'plan': '国际服清体力',
            'account': 'user@example.com',
            'server': '国际服',
            'start_when_available': True,
        })
        extras = sp._take_extras()
        self.assertEqual(extras['plan'], '国际服清体力')
        self.assertEqual(extras['server'], '国际服')
        self.assertTrue(extras['start_when_available'])
        self.assertEqual(
            sp._LAST_EXTRAS,
            {
                'plan': '',
                'account': '',
                'server': '',
                'device': '',
                'start_when_available': False,
                'via_launcher': False,
                'wait_stamina': '',
                'use_backup_crystal': '',
            },
        )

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

    def test_parse_and_apply_start_when_available(self):
        self.assertTrue(sp.parse_start_when_available('<StartWhenAvailable>true</StartWhenAvailable>'))
        self.assertFalse(sp.parse_start_when_available('<StartWhenAvailable>false</StartWhenAvailable>'))
        self.assertFalse(sp.parse_start_when_available(''))
        self.assertTrue(sp.parse_start_when_available('', default=True))

        replaced = sp.apply_start_when_available(
            '<Settings><StartWhenAvailable>true</StartWhenAvailable></Settings>', False
        )
        self.assertIn('<StartWhenAvailable>false</StartWhenAvailable>', replaced)

        inserted = sp.apply_start_when_available('<Settings>\n  </Settings>', True)
        self.assertIn('<StartWhenAvailable>true</StartWhenAvailable>', inserted)

    def test_generate_sets_start_when_available_false_by_default_and_consumes_true(self):
        fake_ws = types.ModuleType('Mon.util.windows_schedule')
        fake_ws.WindowsScheduleManager = ManagerStub
        fake_util = types.ModuleType('Mon.util')
        fake_util.windows_schedule = fake_ws
        with patch.dict(sys.modules, {
                'Mon.util': fake_util,
                'Mon.util.windows_schedule': fake_ws}):
            sp._patch_create_task()

        manager = ManagerStub()
        # Even with no plan/account/server, default StartWhenAvailable must be false
        default_xml = manager._generate_task_xml()
        self.assertIn('<StartWhenAvailable>false</StartWhenAvailable>', default_xml)

        manager._next_start_when_available = True
        enabled_xml = manager._generate_task_xml()
        self.assertIn('<StartWhenAvailable>true</StartWhenAvailable>', enabled_xml)
        self.assertIsNone(manager._next_start_when_available)

        # Next generation must revert to false
        third_xml = manager._generate_task_xml()
        self.assertIn('<StartWhenAvailable>false</StartWhenAvailable>', third_xml)

    def test_generate_encodes_and_clears_stamina_overrides(self):
        fake_ws = types.ModuleType('Mon.util.windows_schedule')
        fake_ws.WindowsScheduleManager = ManagerStub
        fake_util = types.ModuleType('Mon.util')
        fake_util.windows_schedule = fake_ws
        with patch.dict(sys.modules, {
                'Mon.util': fake_util,
                'Mon.util.windows_schedule': fake_ws}):
            sp._patch_create_task()

        manager = ManagerStub()
        manager._next_plan = '国服清体力'
        manager._next_wait_stamina = '开启'
        manager._next_use_backup_crystal = '关闭'
        xml = manager._generate_task_xml()
        self.assertIn('--schedule-wait-stamina "on"', xml)
        self.assertIn('--schedule-backup-crystal "off"', xml)
        self.assertEqual(manager._next_wait_stamina, '')
        self.assertEqual(manager._next_use_backup_crystal, '')

        second = manager._generate_task_xml()
        self.assertNotIn('--schedule-wait-stamina', second)
        self.assertNotIn('--schedule-backup-crystal', second)

    def test_generate_encodes_and_clears_via_launcher(self):
        fake_ws = types.ModuleType('Mon.util.windows_schedule')
        fake_ws.WindowsScheduleManager = ManagerStub
        fake_util = types.ModuleType('Mon.util')
        fake_util.windows_schedule = fake_ws
        with patch.dict(sys.modules, {
                'Mon.util': fake_util,
                'Mon.util.windows_schedule': fake_ws}):
            sp._patch_create_task()

        manager = ManagerStub()
        manager._next_plan = '国服清体力'
        manager._next_via_launcher = True
        xml = manager._generate_task_xml()
        self.assertIn('--schedule-via-launcher', xml)
        self.assertFalse(manager._next_via_launcher)

        second = manager._generate_task_xml()
        self.assertNotIn('--schedule-via-launcher', second)


if __name__ == '__main__':
    unittest.main()
