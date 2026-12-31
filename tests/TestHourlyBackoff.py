"""整点退避：时间窗口计算、状态机与客户端进程匹配。"""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from src import hourly_backoff as hb


class TestBackoffWindow(unittest.TestCase):
    def test_default_window_bounds(self):
        cases = [
            ((7, 54, 59), False),
            ((7, 55, 0), True),
            ((7, 59, 59), True),
            ((8, 0, 0), True),
            ((8, 4, 59), True),
            ((8, 5, 0), False),
            ((8, 55, 0), True),
            ((0, 0, 0), True),
            ((0, 5, 0), False),
            ((12, 54, 0), False),
            ((23, 59, 59), True),
        ]
        for (hour, minute, second), expected in cases:
            now = datetime(2026, 12, 20, hour, minute, second)
            self.assertEqual(
                hb.in_backoff_window(now, 5, 5), expected,
                f'{hour:02d}:{minute:02d}:{second:02d}',
            )

    def test_zero_before_or_after(self):
        before_hour = datetime(2026, 12, 20, 7, 59, 0)
        after_hour = datetime(2026, 12, 20, 8, 2, 0)
        self.assertFalse(hb.in_backoff_window(before_hour, 0, 5))
        self.assertTrue(hb.in_backoff_window(before_hour, 5, 0))
        self.assertTrue(hb.in_backoff_window(after_hour, 0, 5))
        self.assertFalse(hb.in_backoff_window(after_hour, 5, 0))
        self.assertFalse(hb.in_backoff_window(before_hour, 0, 0))
        self.assertFalse(hb.in_backoff_window(after_hour, 0, 0))

    def test_custom_window(self):
        self.assertTrue(hb.in_backoff_window(datetime(2026, 12, 20, 7, 45, 0), 15, 10))
        self.assertFalse(hb.in_backoff_window(datetime(2026, 12, 20, 7, 44, 59), 15, 10))
        self.assertTrue(hb.in_backoff_window(datetime(2026, 12, 20, 8, 9, 59), 15, 10))
        self.assertFalse(hb.in_backoff_window(datetime(2026, 12, 20, 8, 10, 0), 15, 10))

    def test_minutes_clamped(self):
        self.assertEqual(hb._clamp_minutes(-5, 5), 0)
        self.assertEqual(hb._clamp_minutes(999, 5), 59)
        self.assertEqual(hb._clamp_minutes('bad', 7), 7)
        self.assertEqual(hb._clamp_minutes('12', 7), 12)


class TestSettings(unittest.TestCase):
    def test_reads_basic_options(self):
        config = {
            'Hourly Backoff Enabled': False,
            'Hourly Backoff Before Minutes': 12,
            'Hourly Backoff After Minutes': 8,
        }
        fake_og = SimpleNamespace(
            global_config=SimpleNamespace(get_config=lambda name: config)
        )
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}):
            self.assertEqual(hb.read_settings(), (False, 12, 8))

    def test_defaults_when_unavailable(self):
        with patch('builtins.__import__', side_effect=ImportError('no runtime')):
            self.assertEqual(hb.read_settings(), (False, 5, 5))


class _FakeLifecycle:
    """Stand-in for ``src.client_lifecycle`` with no Win32 calls."""

    def __init__(self, processes, windows=None, results=None):
        self._processes = processes
        self._windows = windows or []
        self._results = results or {}
        self.closed = []

    def list_client_processes(self):
        return list(self._processes)

    def find_client_windows(self):
        return list(self._windows)

    def graceful_close_client(self, hwnd, pid, timeout=20.0):
        self.closed.append((hwnd, pid, timeout))
        return self._results.get(pid, 'closed')


def _patch_lifecycle(fake):
    return patch.dict('sys.modules', {'src.client_lifecycle': fake})


class TestClientProcesses(unittest.TestCase):
    def test_matches_both_client_executables(self):
        fake = _FakeLifecycle([
            (1, 'Client-Win64-Shipping.exe', r'D:\WW\Client-Win64-Shipping.exe'),
            (2, 'Wuthering Waves.exe', r'D:\WW\Wuthering Waves.exe'),
            (3, 'launcher.exe', r'D:\WW\launcher.exe'),
            (4, 'python.exe', r'C:\Python\python.exe'),
        ])
        with _patch_lifecycle(fake):
            targets = hb.list_client_processes()
            self.assertEqual([item[0] for item in targets], [1, 2])
            self.assertEqual(hb.close_clients(), 2)
        # 关闭走 WM_CLOSE，不再有 proc.kill()。
        self.assertEqual([pid for _hwnd, pid, _t in fake.closed], [1, 2])

    def test_close_clients_never_force_kills(self):
        """优雅关闭只发 WM_CLOSE；超时即放弃，不调用任何终止接口。"""
        fake = _FakeLifecycle(
            [(7, 'Client-Win64-Shipping.exe', r'D:\WW\Client-Win64-Shipping.exe')],
            results={7: 'timeout'},
        )
        with _patch_lifecycle(fake):
            self.assertEqual(hb.close_clients(), 0)
        self.assertEqual(len(fake.closed), 1)


class TestWatcherStateMachine(unittest.TestCase):
    def setUp(self):
        # These tests exercise the window state machine; active work is stubbed
        # here and the idle path is covered by its own test below.
        p = patch.object(hb, '_has_active_work', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def _watcher(self):
        return hb.HourlyBackoff()

    def test_enters_closes_and_restores_once(self):
        watcher = self._watcher()
        calls = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', side_effect=lambda: calls.append('close') or 2), \
                patch.object(hb, 'restore_client', side_effect=lambda: calls.append('restore')), \
                patch.object(hb, '_stop_running_task', side_effect=lambda: calls.append('stop')), \
                patch.object(watcher, '_enter_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_on')), \
                patch.object(watcher, '_leave_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_off')):
            watcher.tick(datetime(2026, 12, 20, 7, 54, 0))
            watcher.tick(datetime(2026, 12, 20, 7, 55, 0))
            watcher.tick(datetime(2026, 12, 20, 7, 58, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 6, 0))
        self.assertEqual(
            calls,
            ['suppress_on', 'stop', 'close', 'stop', 'close', 'restore', 'suppress_off'],
        )

    def test_no_restore_when_nothing_was_closed(self):
        watcher = self._watcher()
        restored = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=0), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(hb, '_stop_running_task'), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 20, 7, 55, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(restored, [])

    def test_disabled_setting_never_touches_clients(self):
        watcher = self._watcher()
        closed = []
        with patch.object(hb, 'read_settings', return_value=(False, 5, 5)), \
                patch.object(hb, 'close_clients', side_effect=lambda: closed.append(1) or 1), \
                patch.object(hb, 'restore_client'), \
                patch.object(hb, '_stop_running_task'), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 1, 0))
        self.assertEqual(closed, [])

    def test_idle_never_enters_window_or_touches_clients(self):
        watcher = self._watcher()
        calls = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, '_has_active_work', return_value=False), \
                patch.object(hb, 'close_clients', side_effect=lambda: calls.append('close') or 1), \
                patch.object(hb, 'restore_client', side_effect=lambda: calls.append('restore')), \
                patch.object(hb, '_stop_running_task', side_effect=lambda: calls.append('stop')), \
                patch.object(watcher, '_enter_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_on')), \
                patch.object(watcher, '_leave_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_off')):
            for minute in (54, 55, 58, 59):
                watcher.tick(datetime(2026, 12, 20, 7, minute, 0))
            for minute in (0, 1, 5, 6):
                watcher.tick(datetime(2026, 12, 20, 8, minute, 0))
        self.assertEqual(calls, [])
        self.assertFalse(watcher._in_window)
        self.assertFalse(watcher._closed_any)

    def test_stop_during_window_skips_restore_and_releases_suppress(self):
        watcher = self._watcher()
        restored = []
        left = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=1), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(hb, '_stop_running_task'), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress', side_effect=lambda: left.append(1)):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            watcher.stop()
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(restored, [])
        self.assertGreaterEqual(len(left), 1)

    def test_task_ending_mid_window_stops_closing_and_skips_restore(self):
        watcher = self._watcher()
        calls = []
        active_states = iter([True, False, False, False])
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, '_has_active_work', side_effect=lambda: next(active_states)), \
                patch.object(hb, 'close_clients', side_effect=lambda: calls.append('close') or 1), \
                patch.object(hb, 'restore_client', side_effect=lambda: calls.append('restore')), \
                patch.object(hb, '_stop_running_task', side_effect=lambda: calls.append('stop') or []), \
                patch.object(watcher, '_enter_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_on')), \
                patch.object(watcher, '_leave_auto_exit_suppress',
                             side_effect=lambda: calls.append('suppress_off')):
            watcher.tick(datetime(2026, 12, 20, 7, 55, 0))
            watcher.tick(datetime(2026, 12, 20, 7, 56, 0))
            watcher.tick(datetime(2026, 12, 20, 7, 57, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(calls, ['suppress_on', 'stop', 'close', 'suppress_off'])

    def test_clear_suspended_tasks_prevents_resume_after_window(self):
        watcher = self._watcher()
        fake_task = SimpleNamespace(name='DailyTask', exit_after_task=False)
        resumed = []
        restored = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, '_has_active_work', side_effect=[True, False, False]), \
                patch.object(hb, 'close_clients', return_value=1), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items)), \
                patch.object(hb, '_stop_running_task', return_value=[(fake_task, False)]), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            watcher.clear_suspended_tasks()
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(resumed, [])
        self.assertEqual(restored, [])

    def test_restore_exception_still_releases_suppress(self):
        watcher = self._watcher()
        left = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=1), \
                patch.object(hb, 'restore_client', side_effect=RuntimeError('boom')), \
                patch.object(hb, '_stop_running_task'), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress', side_effect=lambda: left.append(1)):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            with self.assertRaises(RuntimeError):
                watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(left, [1])

    def test_window_before_plus_after_capped_below_full_hour(self):
        # 30 + 30 would cover the full hour without clamping; capped to 30/29 so minute 29 is outside.
        self.assertTrue(hb.in_backoff_window(datetime(2026, 12, 20, 8, 28, 59), 30, 30))
        self.assertFalse(hb.in_backoff_window(datetime(2026, 12, 20, 8, 29, 0), 30, 30))

    def test_suspended_task_resumed_after_window_even_without_closed_client(self):
        watcher = self._watcher()
        fake_task = SimpleNamespace(name='DailyTask', exit_after_task=True)
        resumed = []
        restored = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=0), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items) or True), \
                patch.object(hb, '_stop_running_task', side_effect=[[(fake_task, True)], []]), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 0, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(resumed, [(fake_task, True)])
        self.assertEqual(restored, [])

    def test_task_launched_mid_window_is_captured_and_resumed(self):
        watcher = self._watcher()
        late_task = SimpleNamespace(name='RoutineTask', exit_after_task=True)
        resumed = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=1), \
                patch.object(hb, 'restore_client'), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items) or True), \
                patch.object(hb, '_stop_running_task', side_effect=[[], [(late_task, True)]]), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 20, 7, 55, 0))
            watcher.tick(datetime(2026, 12, 20, 8, 0, 5))
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(resumed, [(late_task, True)])

    def test_suspend_clears_exit_after_and_resume_restores_schedule_args(self):
        task = SimpleNamespace(name='RoutineTask', exit_after_task=True)
        stopped = []
        executor = SimpleNamespace(
            current_task=task,
            onetime_task_queue=[],
            stop_current_task=lambda: (stopped.append(task.exit_after_task), setattr(executor, 'current_task', None)),
        )
        started = []
        controller = SimpleNamespace(
            _active_task=None,
            _pending=(None, []),
            cancel_start=lambda: None,
            start=lambda t, exit_after=False: started.append((t, exit_after)),
        )
        fake_og = SimpleNamespace(
            executor=executor,
            app=SimpleNamespace(start_controller=controller),
            exit_event=None,
            ok=SimpleNamespace(args={}),
        )
        reset_calls = []
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}), \
                patch('src.schedule_runtime.reset_launch_consumption',
                      side_effect=lambda: reset_calls.append(1)):
            suspended = hb._suspend_active_tasks()
            self.assertEqual(suspended, [(task, True)])
            self.assertFalse(task.exit_after_task)
            self.assertEqual(stopped, [False])
            self.assertTrue(hb.resume_tasks(suspended))
        self.assertEqual(reset_calls, [1])
        self.assertEqual(started, [(task, True)])

    def test_stop_during_window_skips_resume_and_releases_suppress(self):
        watcher = self._watcher()
        fake_task = SimpleNamespace(name='DailyTask', exit_after_task=False)
        resumed = []
        left = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'close_clients', return_value=1), \
                patch.object(hb, 'restore_client'), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items)), \
                patch.object(hb, '_stop_running_task', return_value=[(fake_task, False)]), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress', side_effect=lambda: left.append(1)):
            watcher.tick(datetime(2026, 12, 20, 7, 59, 0))
            watcher.stop()
            watcher.tick(datetime(2026, 12, 20, 8, 5, 0))
        self.assertEqual(resumed, [])
        self.assertGreaterEqual(len(left), 1)

    def test_resume_tasks_waits_for_executor_idle_and_skips_if_stuck(self):
        task = SimpleNamespace(name='CustomFlowTask', exit_after_task=False)
        started = []
        stop_calls = []
        executor = SimpleNamespace(
            current_task=task,
            stop_current_task=lambda: (stop_calls.append(1), setattr(executor, 'current_task', None)),
        )
        controller = SimpleNamespace(start=lambda t, exit_after=False: started.append((t, exit_after)))
        og = SimpleNamespace(executor=executor, exit_event=None, app=SimpleNamespace(start_controller=controller))
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=og)}), \
                patch('src.schedule_runtime.reset_launch_consumption'):
            self.assertTrue(hb.resume_tasks([(task, True)]))
        self.assertEqual(stop_calls, [1])
        self.assertEqual(started, [(task, True)])

        stuck_started = []
        stuck_stops = []
        stuck_executor = SimpleNamespace(
            current_task=task,
            stop_current_task=lambda: stuck_stops.append(1),
        )
        stuck_controller = SimpleNamespace(start=lambda t, exit_after=False: stuck_started.append((t, exit_after)))
        stuck_og = SimpleNamespace(executor=stuck_executor, exit_event=None, app=SimpleNamespace(start_controller=stuck_controller))
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=stuck_og)}), \
                patch.object(hb, '_wait_for_executor_idle', return_value=False):
            self.assertFalse(hb.resume_tasks([(task, True)]))
        self.assertEqual(stuck_started, [])

    def test_tacet_clear_propagates_task_disabled(self):
        from Mon import TaskDisabledException
        from src.task.TacetTask import TacetTask
        t = object.__new__(TacetTask)
        t.combat_once = lambda **kw: (_ for _ in ()).throw(TaskDisabledException())
        with self.assertRaises(TaskDisabledException):
            t.clear_tacet_and_reach_reward()

    def test_domain_farm_propagates_task_disabled(self):
        from Mon import TaskDisabledException
        from src.task.DomainTask import DomainTask
        d = object.__new__(DomainTask)
        d.info = {}
        d.stamina_once = 40
        d.walk_until_f = lambda **kw: None
        d.pick_f = lambda **kw: None
        d.combat_once = lambda **kw: None
        d.sleep = lambda *a, **kw: None
        d.walk_to_treasure = lambda: (_ for _ in ()).throw(TaskDisabledException())
        with self.assertRaises(TaskDisabledException):
            d.farm_in_domain(must_use=40)

    def test_custom_flow_is_game_window_alive_and_skips_ensure_main(self):
        from src.task.CustomFlowTask import CustomFlowTask
        c = object.__new__(CustomFlowTask)
        c._executor = SimpleNamespace(device_manager=SimpleNamespace(hwnd_window=SimpleNamespace(exists=0, hwnd=0)))
        self.assertFalse(c._is_game_window_alive())
        c._executor = SimpleNamespace(device_manager=SimpleNamespace(hwnd_window=SimpleNamespace(exists=1, hwnd=12345)))
        self.assertTrue(c._is_game_window_alive())
        c._executor = None
        self.assertTrue(c._is_game_window_alive())


class TestServerScope(unittest.TestCase):
    def setUp(self):
        p = patch.object(hb, '_has_active_work', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def test_read_server_scope_defaults_and_values(self):
        for raw, expected in (
            ('全部', '全部'),
            ('国服', '国服'),
            ('国际服', '国际服'),
            ('未知服', '全部'),
            (None, '全部'),
        ):
            cfg = {} if raw is None else {'Hourly Backoff Server': raw}
            fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name, c=cfg: c))
            with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}):
                self.assertEqual(hb.read_server_scope(), expected)

    def test_infer_process_server_avoids_prefix_collision(self):
        cfg = {
            'CN Client Path': r'D:\Games\Wuthering Waves\Wuthering Waves Game\Wuthering Waves.exe',
            'Global Client Path': r'D:\Games\Wuthering Waves GJ\Wuthering Waves\Wuthering Waves Game\Wuthering Waves.exe',
        }
        fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: cfg))
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}):
            self.assertEqual(
                hb.infer_process_server(
                    r'D:\Games\Wuthering Waves\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe'
                ),
                '国服',
            )
            self.assertEqual(
                hb.infer_process_server(
                    r'D:\Games\Wuthering Waves GJ\Wuthering Waves\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe'
                ),
                '国际服',
            )
            self.assertIsNone(hb.infer_process_server(r'E:\Other\Client-Win64-Shipping.exe'))

    def test_list_and_close_clients_respects_server_scope(self):
        cfg = {
            'CN Client Path': r'D:\Games\WW-CN\Wuthering Waves.exe',
            'Global Client Path': r'D:\Games\WW-GL\Wuthering Waves.exe',
        }
        fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: cfg))
        fake = _FakeLifecycle([
            (1, 'Client-Win64-Shipping.exe', r'D:\Games\WW-CN\Client\Client-Win64-Shipping.exe'),
            (2, 'Client-Win64-Shipping.exe', r'D:\Games\WW-GL\Client\Client-Win64-Shipping.exe'),
        ])
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}), \
                _patch_lifecycle(fake), \
                patch.object(hb, 'get_active_server', return_value='国际服'):
            self.assertEqual([p[0] for p in hb.list_client_processes('全部')], [1, 2])
            self.assertEqual([p[0] for p in hb.list_client_processes('国服')], [1])
            self.assertEqual([p[0] for p in hb.list_client_processes('国际服')], [2])
            self.assertEqual(hb.close_clients('国服'), 1)
        self.assertEqual([pid for _hwnd, pid, _t in fake.closed], [1])

    def test_list_clients_falls_back_to_active_server_when_unconfigured(self):
        fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: {}))
        fake = _FakeLifecycle([
            (10, 'Client-Win64-Shipping.exe', r'E:\Unknown\Client-Win64-Shipping.exe'),
        ])
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}), \
                _patch_lifecycle(fake):
            with patch.object(hb, 'get_active_server', return_value='国际服'):
                self.assertEqual(hb.list_client_processes('国服'), [])
                self.assertEqual([p[0] for p in hb.list_client_processes('国际服')], [10])

    def test_tick_skips_unrestricted_server_and_triggers_when_switched(self):
        watcher = hb.HourlyBackoff()
        task = SimpleNamespace(name='CustomFlowTask', exit_after_task=False)
        stopped = []
        closed_scopes = []
        resumed = []
        restored = []
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'read_server_scope', return_value='国服'), \
                patch.object(hb, 'get_active_server', return_value='国际服'), \
                patch.object(hb, '_stop_running_task', side_effect=lambda: stopped.append(1) or [(task, False)]), \
                patch.object(hb, 'close_clients', side_effect=lambda s=None: closed_scopes.append(s) or 0), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items)), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 22, 7, 55, 0))
            watcher.tick(datetime(2026, 12, 22, 8, 5, 0))
        self.assertEqual(stopped, [])
        self.assertEqual(closed_scopes, ['国服'])
        self.assertEqual(resumed, [])
        self.assertEqual(restored, [])

        # Switching to CN inside the window immediately triggers backoff and resumes after.
        active = {'server': '国际服'}
        with patch.object(hb, 'read_settings', return_value=(True, 5, 5)), \
                patch.object(hb, 'read_server_scope', return_value='国服'), \
                patch.object(hb, 'get_active_server', side_effect=lambda: active['server']), \
                patch.object(hb, '_stop_running_task', side_effect=lambda: stopped.append(1) or [(task, True)]), \
                patch.object(hb, 'close_clients', side_effect=lambda s=None: closed_scopes.append(s) or 1 if active['server'] == '国服' else 0), \
                patch.object(hb, 'resume_tasks', side_effect=lambda items: resumed.extend(items)), \
                patch.object(hb, 'restore_client', side_effect=lambda: restored.append(1)), \
                patch.object(watcher, '_enter_auto_exit_suppress'), \
                patch.object(watcher, '_leave_auto_exit_suppress'):
            watcher.tick(datetime(2026, 12, 22, 8, 56, 0))
            self.assertEqual(stopped, [])
            active['server'] = '国服'
            watcher.tick(datetime(2026, 12, 22, 8, 57, 0))
            self.assertEqual(stopped, [1])
            watcher.tick(datetime(2026, 12, 22, 9, 5, 0))
        self.assertEqual(resumed, [(task, True)])


class TestTriggerTaskBackoffFilter(unittest.TestCase):
    def test_has_active_work_ignores_trigger_task(self):
        trigger_task = SimpleNamespace(name='AutoPickTask', is_trigger=True)
        executor = SimpleNamespace(current_task=trigger_task, onetime_task_queue=[])
        fake_og = SimpleNamespace(executor=executor, app=None)
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)}), \
                patch.object(hb, '_is_trigger_task', side_effect=lambda t: getattr(t, 'is_trigger', False)):
            self.assertFalse(hb._has_active_work())
            executor.current_task = SimpleNamespace(name='DailyTask', is_trigger=False)
            self.assertTrue(hb._has_active_work())


if __name__ == '__main__':
    unittest.main()
