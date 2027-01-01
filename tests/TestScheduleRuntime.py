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


class TestScheduleLauncherRelay(unittest.TestCase):
    def test_build_and_parse_via_launcher_roundtrip(self):
        args = schedule_runtime.build_task_args(
            plan='国服清体力',
            server='国服',
            via_launcher=True,
        )
        self.assertIn(schedule_runtime.VIA_LAUNCHER_ARG, args)
        parsed = schedule_runtime.parse_task_args(f'main.py -t 1 {args}')
        self.assertIs(parsed.get('via_launcher'), True)
        self.assertEqual(parsed.get('plan'), '国服清体力')
        self.assertEqual(parsed.get('server'), '国服')

        parsed_eq = schedule_runtime.parse_task_args(
            f'main.py -t 1 {schedule_runtime.VIA_LAUNCHER_ARG}=off'
        )
        self.assertIs(parsed_eq.get('via_launcher'), False)

    def test_resolve_launcher_executable_from_portable_layout(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / 'AppRuntime.exe'
            exe.write_bytes(b'')
            working = root / 'data' / 'apps' / 'AppRuntime' / 'working'
            working.mkdir(parents=True)
            with patch.dict(sys.modules, {'pyappify': None}):
                resolved = schedule_runtime.resolve_launcher_executable(str(working))
            self.assertEqual(resolved, str(exe.resolve()))

    def test_relay_writes_pending_spawns_launcher_and_consumes_once(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            argv = [
                'main.py', '-t', 'src.task.CustomFlowTask.CustomFlowTask', '-e',
                '--routine-plan', '国服清体力',
                schedule_runtime.VIA_LAUNCHER_ARG,
            ]
            with patch.object(sys, 'argv', list(argv)), \
                    patch.object(schedule_runtime, 'resolve_launcher_executable',
                                 return_value=r'D:\AppRuntime\AppRuntime.exe'), \
                    patch.object(schedule_runtime, '_has_other_portable_app_process',
                                 return_value=False), \
                    patch.object(schedule_runtime, '_spawn_launcher_detached') as mock_spawn:
                relayed = schedule_runtime.handle_schedule_launcher_relay(config_folder=tmp)
                self.assertTrue(relayed)
                self.assertNotIn(schedule_runtime.VIA_LAUNCHER_ARG, sys.argv)
                mock_spawn.assert_called_once_with(r'D:\AppRuntime\AppRuntime.exe')

            # Simulate launcher starting main.py without -t
            with patch.object(sys, 'argv', ['main.py']):
                relayed2 = schedule_runtime.handle_schedule_launcher_relay(config_folder=tmp)
                self.assertFalse(relayed2)
                self.assertEqual(
                    sys.argv,
                    ['main.py', '-t', 'src.task.CustomFlowTask.CustomFlowTask', '-e',
                     '--routine-plan', '国服清体力'],
                )

            # Second start must find no pending file left
            with patch.object(sys, 'argv', ['main.py']):
                self.assertEqual(
                    schedule_runtime.consume_pending_schedule_launch(config_folder=tmp), []
                )
                self.assertEqual(sys.argv, ['main.py'])

    def test_expired_pending_file_is_ignored_and_deleted(self):
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as tmp:
            path = schedule_runtime.write_pending_schedule_launch(
                ['-t', '1', '-e'], config_folder=tmp, ttl_seconds=60
            )
            self.assertTrue(path.is_file())
            with patch.object(sys, 'argv', ['main.py']):
                consumed = schedule_runtime.consume_pending_schedule_launch(
                    config_folder=tmp, now=time.time() + 120
                )
            self.assertEqual(consumed, [])
            self.assertFalse(path.is_file())

    def test_existing_task_arg_does_not_consume_pending_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = schedule_runtime.write_pending_schedule_launch(
                ['-t', '2', '-e'], config_folder=tmp, ttl_seconds=60
            )
            with patch.object(sys, 'argv', ['main.py', '-t', '1']):
                consumed = schedule_runtime.consume_pending_schedule_launch(config_folder=tmp)
            self.assertEqual(consumed, [])
            self.assertTrue(path.is_file())

    def test_relay_falls_back_when_missing_launcher_or_already_running(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            argv = ['main.py', '-t', '1', schedule_runtime.VIA_LAUNCHER_ARG]
            with patch.object(sys, 'argv', list(argv)), \
                    patch.object(schedule_runtime, 'resolve_launcher_executable',
                                 return_value=None), \
                    patch.object(schedule_runtime, '_spawn_launcher_detached') as mock_spawn:
                self.assertFalse(schedule_runtime.handle_schedule_launcher_relay(config_folder=tmp))
                self.assertNotIn(schedule_runtime.VIA_LAUNCHER_ARG, sys.argv)
                mock_spawn.assert_not_called()

            with patch.object(sys, 'argv', list(argv)), \
                    patch.object(schedule_runtime, 'resolve_launcher_executable',
                                 return_value=r'D:\AppRuntime\AppRuntime.exe'), \
                    patch.object(schedule_runtime, '_has_other_portable_app_process',
                                 return_value=True), \
                    patch.object(schedule_runtime, '_spawn_launcher_detached') as mock_spawn:
                self.assertFalse(schedule_runtime.handle_schedule_launcher_relay(config_folder=tmp))
                self.assertNotIn(schedule_runtime.VIA_LAUNCHER_ARG, sys.argv)
                mock_spawn.assert_not_called()

    def test_spawn_launcher_detached_passes_path_via_env_on_windows(self):
        special_exe = r'D:\Apps\R&D^%Path\AppRuntime.exe'
        with patch.object(schedule_runtime.os, 'name', 'nt'), \
                patch.object(schedule_runtime.subprocess, 'Popen') as mock_popen:
            schedule_runtime._spawn_launcher_detached(special_exe)
        mock_popen.assert_called_once()
        cmd = mock_popen.call_args.args[0]
        kwargs = mock_popen.call_args.kwargs
        self.assertIn('%_APPRUNTIME_LAUNCHER_EXE%', cmd)
        self.assertNotIn(special_exe, cmd)
        self.assertEqual(kwargs['env']['_APPRUNTIME_LAUNCHER_EXE'], special_exe)
        self.assertIn('/d /v:off /c', cmd)

    def test_relay_cleans_pending_file_when_spawn_fails(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            argv = ['main.py', '-t', 'src.task.CustomFlowTask.CustomFlowTask',
                    schedule_runtime.VIA_LAUNCHER_ARG]
            with patch.object(sys, 'argv', list(argv)), \
                    patch.object(schedule_runtime, 'resolve_launcher_executable',
                                 return_value=r'D:\AppRuntime\AppRuntime.exe'), \
                    patch.object(schedule_runtime, '_has_other_portable_app_process',
                                 return_value=False), \
                    patch.object(schedule_runtime, '_spawn_launcher_detached',
                                 side_effect=OSError('spawn failed')):
                with self.assertRaises(OSError):
                    schedule_runtime.handle_schedule_launcher_relay(config_folder=tmp)
            self.assertFalse(schedule_runtime._pending_launch_path(tmp).exists())


class TestScheduleRunningStatusNormalization(unittest.TestCase):
    def setUp(self):
        schedule_runtime.reset_launch_consumption()

    def tearDown(self):
        schedule_runtime.reset_launch_consumption()

    def test_launch_task_finished_flag_and_signature(self):
        launched = SimpleNamespace(name='flow')
        mon = types.ModuleType('Mon')
        mon.og = SimpleNamespace(
            ok=SimpleNamespace(args={'task': 1}, get_onetime_task=None),
            executor=SimpleNamespace(onetime_tasks=[launched]),
        )
        argv = ['main.py', '-t', '1', PLAN_ARG, '流程B']
        with patch.dict(sys.modules, {'Mon': mon}), patch.object(sys, 'argv', argv):
            self.assertFalse(schedule_runtime.is_launch_task_finished())
            self.assertEqual(schedule_runtime.launch_task_signature(), ('1', '流程B'))
            schedule_runtime.mark_launch_task_finished(launched)
            self.assertTrue(schedule_runtime.is_launch_task_finished())
            schedule_runtime.reset_launch_consumption()
            self.assertFalse(schedule_runtime.is_launch_task_finished())

    def test_normalize_status_when_app_idle_or_launch_done(self):
        import threading
        from src import schedule_patch

        def make_info(**kw):
            defaults = dict(
                name='自定义任务流', path='\\AppRuntime\\T0001', enabled=True,
                status='Running', task_index=1,
                task_identifier='src.task.CustomFlowTask.CustomFlowTask',
                actions='main.py -t src.task.CustomFlowTask.CustomFlowTask --routine-plan "日常"',
                xml_config='', read_only=False,
            )
            defaults.update(kw)
            return SimpleNamespace(**defaults)

        # Idle executor -> Running becomes Ready
        idle_mon = types.ModuleType('Mon')
        idle_mon.og = SimpleNamespace(
            executor=SimpleNamespace(current_task=None, trigger_tasks=[], onetime_tasks=[]),
            app=SimpleNamespace(start_controller=SimpleNamespace(
                starting=False, _pending=(threading.Lock(), set()))),
        )
        with patch.dict(sys.modules, {'Mon': idle_mon}):
            self.assertEqual(schedule_patch.normalize_schedule_task_status(make_info()).status, 'Ready')
            self.assertEqual(
                schedule_patch.normalize_schedule_task_status(make_info(enabled=False)).status, 'Disabled'
            )
            self.assertEqual(
                schedule_patch.normalize_schedule_task_status(make_info(read_only=True)).status, 'Running'
            )

        # Active task -> stays Running unless this launch task finished and matches
        active_task = SimpleNamespace(running=True, enabled=True)
        busy_mon = types.ModuleType('Mon')
        busy_mon.og = SimpleNamespace(
            executor=SimpleNamespace(current_task=active_task, trigger_tasks=[], onetime_tasks=[active_task]),
            app=SimpleNamespace(start_controller=SimpleNamespace(
                starting=False, _pending=(threading.Lock(), set()))),
        )
        with patch.dict(sys.modules, {'Mon': busy_mon}), \
                patch.object(sys, 'argv', ['main.py', '-t', 'CustomFlowTask', PLAN_ARG, '日常']):
            self.assertEqual(schedule_patch.normalize_schedule_task_status(make_info()).status, 'Running')
            with patch.object(schedule_runtime, 'is_launch_task_finished', return_value=True):
                self.assertEqual(schedule_patch.normalize_schedule_task_status(make_info()).status, 'Ready')
                self.assertEqual(
                    schedule_patch.normalize_schedule_task_status(
                        make_info(actions='main.py -t src.task.CustomFlowTask.CustomFlowTask --routine-plan "其他"')
                    ).status,
                    'Running',
                )

        # No executor (standalone unit test) -> conservative, stays Running
        no_exec_mon = types.ModuleType('Mon')
        no_exec_mon.og = SimpleNamespace(executor=None, app=None)
        with patch.dict(sys.modules, {'Mon': no_exec_mon}):
            self.assertEqual(schedule_patch.normalize_schedule_task_status(make_info()).status, 'Running')


if __name__ == '__main__':
    unittest.main()
