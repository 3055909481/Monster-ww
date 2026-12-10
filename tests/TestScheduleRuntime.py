"""定时任务启动参数：计划配置/账号的读写与命令行编码。"""

import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import schedule_runtime
from src.schedule_runtime import (
    ACCOUNT_ARG, PLAN_ARG, SERVER_ARG, build_task_args, parse_task_args,
    scheduled_account, scheduled_plan, scheduled_plan_for, scheduled_server,
)


class TestScheduleRuntime(unittest.TestCase):
    def test_read_space_separated_args(self):
        argv = ['main.py', '-t', 'src.task.RoutineTask',
                PLAN_ARG, '国际服', ACCOUNT_ARG, 'user@example.com']
        with patch.object(sys, 'argv', argv):
            self.assertEqual(scheduled_plan(), '国际服')
            self.assertEqual(scheduled_account(), 'user@example.com')

    def test_read_equals_args(self):
        argv = ['main.py', '-t', '1', f'{PLAN_ARG}=默认', f'{ACCOUNT_ARG}=abc']
        with patch.object(sys, 'argv', argv):
            self.assertEqual(scheduled_plan(), '默认')
            self.assertEqual(scheduled_account(), 'abc')

    def test_missing_args_return_none(self):
        with patch.object(sys, 'argv', ['main.py', '-t', '1']):
            self.assertIsNone(scheduled_plan())
            self.assertIsNone(scheduled_account())

    def test_build_task_args_quotes_values(self):
        encoded = build_task_args('国际服 计划', 'user name@example.com')
        self.assertEqual(
            encoded,
            f'{PLAN_ARG} "国际服 计划" {ACCOUNT_ARG} "user name@example.com"')

    def test_build_task_args_skips_empty(self):
        self.assertEqual(build_task_args(None, None), '')
        self.assertEqual(build_task_args('默认', ''), f'{PLAN_ARG} "默认"')

    def test_roundtrip(self):
        encoded = build_task_args('默认', 'abc')
        argv = ['main.py', '-t', '1'] + encoded.split(' ')
        with patch.object(sys, 'argv', argv):
            self.assertEqual(scheduled_plan(), '默认')
            self.assertEqual(scheduled_account(), 'abc')

    def test_server_arg_read_and_encoding(self):
        argv = ['main.py', '-t', '1', SERVER_ARG, '国际服']
        with patch.object(sys, 'argv', argv):
            self.assertEqual(scheduled_server(), '国际服')
        encoded = build_task_args(None, None, '国际服')
        self.assertEqual(encoded, f'{SERVER_ARG} "国际服"')

    def test_build_task_args_with_all_three(self):
        encoded = build_task_args('默认', 'abc', '国服')
        self.assertEqual(
            encoded,
            f'{PLAN_ARG} "默认" {ACCOUNT_ARG} "abc" {SERVER_ARG} "国服"')

    def test_parse_task_args_from_actions_text(self):
        actions = ('main.py -t 1 ' + build_task_args('国服 声骸', 'a b@example.com', '国服'))
        self.assertEqual(parse_task_args(actions), {
            'plan': '国服 声骸', 'account': 'a b@example.com', 'server': '国服'})

    def test_parse_task_args_empty(self):
        self.assertEqual(parse_task_args(''), {})
        self.assertEqual(parse_task_args(None), {})


class TestLaunchPlanScope(unittest.TestCase):
    """启动参数只能作用于 -t 自动启动的任务，不能污染后续手动运行。"""

    def _fake_mon(self, tasks):
        module = types.ModuleType('Mon')
        module.og = SimpleNamespace(
            ok=SimpleNamespace(args={'task': 1}, get_onetime_task=None),
            executor=SimpleNamespace(onetime_tasks=tasks),
        )
        return module

    def test_launch_task_consumes_plan_once(self):
        task = SimpleNamespace(name='flow')
        mon = self._fake_mon([task])
        argv = ['main.py', '-t', '1', PLAN_ARG, '流程B']
        with patch.dict(sys.modules, {'Mon': mon}), \
                patch.object(sys, 'argv', argv), \
                patch.object(schedule_runtime, '_launch_plan_used', False):
            self.assertEqual(scheduled_plan_for(task, consume=True), '流程B')
            self.assertIsNone(scheduled_plan_for(task, consume=True))
            # 嵌套任务仍从原始启动参数读取，不受消费标记影响。
            self.assertEqual(scheduled_plan(), '流程B')

    def test_other_task_ignores_launch_plan(self):
        launched = SimpleNamespace(name='launched')
        manual = SimpleNamespace(name='manual')
        mon = self._fake_mon([launched])
        argv = ['main.py', '-t', '1', PLAN_ARG, '流程B']
        with patch.dict(sys.modules, {'Mon': mon}), \
                patch.object(sys, 'argv', argv), \
                patch.object(schedule_runtime, '_launch_plan_used', False):
            self.assertIsNone(scheduled_plan_for(manual, consume=True))
            self.assertEqual(scheduled_plan_for(launched, consume=True), '流程B')


class TestScheduleStaminaOverrides(unittest.TestCase):
    def setUp(self):
        schedule_runtime.reset_launch_consumption()

    def tearDown(self):
        schedule_runtime.reset_launch_consumption()

    def test_build_and_parse_roundtrip_with_stamina_flags(self):
        args = schedule_runtime.build_task_args(
            plan='国服清体力',
            account='user@x.com',
            server='国服',
            wait_stamina='on',
            use_backup_crystal='off',
        )
        self.assertIn('--schedule-wait-stamina "on"', args)
        self.assertIn('--schedule-backup-crystal "off"', args)
        parsed = schedule_runtime.parse_task_args(f'main.py -t 1 {args}')
        self.assertEqual(parsed, {
            'plan': '国服清体力',
            'account': 'user@x.com',
            'server': '国服',
            'wait_stamina': 'on',
            'use_backup_crystal': 'off',
        })

    def test_scheduled_stamina_overrides_and_finish_cleanup(self):
        task = SimpleNamespace(name='flow')
        mon = TestLaunchPlanScope()._fake_mon([task])
        argv = [
            'main.py', '-t', '1',
            schedule_runtime.WAIT_STAMINA_ARG, 'on',
            schedule_runtime.BACKUP_CRYSTAL_ARG, 'off',
        ]
        with patch.dict(sys.modules, {'Mon': mon}), patch.object(sys, 'argv', argv):
            self.assertIs(schedule_runtime.scheduled_wait_stamina(), True)
            self.assertIs(schedule_runtime.scheduled_use_backup_crystal(), False)
            self.assertEqual(
                schedule_runtime.scheduled_stamina_overrides(),
                {'等待体力恢复': True, '自动使用备用结晶': False},
            )
            schedule_runtime.mark_launch_task_finished(task)
            self.assertIsNone(schedule_runtime.scheduled_wait_stamina())
            self.assertIsNone(schedule_runtime.scheduled_use_backup_crystal())
            self.assertEqual(schedule_runtime.scheduled_stamina_overrides(), {})


if __name__ == '__main__':
    unittest.main()
