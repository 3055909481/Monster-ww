"""设备选择：默认 PC、顺序 PC→云鸣潮→安卓、仅手动切换。"""

import inspect
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.device_selection_patch as dsp


class FakeDeviceManager:
    """最小的 DeviceManager 替身，带真实 patch 需要的所有属性。"""

    def __init__(self, devices):
        self.device_dict = {d['imei']: d for d in devices}
        self.config = {'preferred': ''}
        self.started = []
        self.calls = []

    def start(self):
        self.started.append(True)


def pc(imei='pc'):
    return {'imei': imei, 'device': 'windows'}


def browser(imei='browser'):
    return {'imei': imei, 'device': 'browser'}


def adb(imei='adb'):
    return {'imei': imei, 'device': 'adb', 'connected': True}


class TestSortOrder(unittest.TestCase):

    def test_pc_cloud_android_order(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        result = dsp._sorted_devices(mgr)
        self.assertEqual(['pc', 'browser', 'adb'], [d['imei'] for d in result])

    def test_unknown_type_goes_last(self):
        mgr = FakeDeviceManager([adb(), {'imei': 'x', 'device': 'other'}, pc(), browser()])
        result = dsp._sorted_devices(mgr)
        self.assertEqual(['pc', 'browser', 'adb', 'x'], [d['imei'] for d in result])

    def test_framework_default_order_is_reversed(self):
        """守卫：框架原序确实是 adb 优先（不然 patch 就多余）。

        编译后的 CI 环境没有 .mon-tmp 源码，只有开发 checkout 才有；
        这种环境下跳过即可，patch 行为由其它测试覆盖。
        """
        source = Path('.mon-tmp/Mon/device/DeviceManager.py')
        if not source.exists():
            self.skipTest('framework source not present in compiled build')
        src = source.read_text(encoding='utf-8')
        body = src[src.index('    def get_devices(self):'):src.index('    def _replace_pc_devices')]
        self.assertLess(body.index("'adb'"), body.index("'windows'"))
        self.assertLess(body.index("'windows'"), body.index("'browser'"))


class TestDefaultSelection(unittest.TestCase):

    def setUp(self):
        # 让 patch 里的 _original_set_preferred 走一个记录型替身。
        # 第一参数是 DeviceManager 实例，所以用闭包外的 recorded 列表，
        # 不要误读成测试实例的 self.calls。
        recorded = self.calls = []
        dsp._original_set_preferred = lambda mgr, imei, index: recorded.append((imei, index))

    def test_auto_picks_pc_not_connected_adb(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        dsp._set_preferred_device(mgr)
        self.assertEqual(('pc', -1), self.calls[-1])

    def test_auto_ignores_saved_non_default_and_uses_global_default(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        mgr.config['preferred'] = 'adb'  # 上一次切换过的非默认设备不得残留
        with patch('config.get_default_device', return_value='pc'):
            dsp._set_preferred_device(mgr)
        self.assertEqual(('pc', -1), self.calls[-1])

        mgr.config['preferred'] = 'browser'
        with patch('config.get_default_device', return_value='pc'):
            dsp._set_preferred_device(mgr)
        self.assertEqual(('pc', -1), self.calls[-1])

        with patch('config.get_default_device', return_value='browser'):
            dsp._set_preferred_device(mgr)
        self.assertEqual(('browser', -1), self.calls[-1])

    def test_init_clears_persisted_preferred_device(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])

        def fake_init(self, *args, **kwargs):
            self.config = {'preferred': 'browser'}

        with patch.object(dsp, '_original_init', fake_init):
            dsp._init_device_manager(mgr)
        self.assertEqual('', mgr.config['preferred'])

    def test_explicit_imei_passed_through_untouched(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        dsp._set_preferred_device(mgr, 'browser')
        self.assertEqual(('browser', -1), self.calls[-1])

    def test_explicit_index_passed_through_untouched(self):
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        dsp._set_preferred_device(mgr, index=2)
        self.assertEqual((None, 2), self.calls[-1])

    def test_no_pc_leaves_unchanged(self):
        mgr = FakeDeviceManager([adb(), browser()])
        dsp._set_preferred_device(mgr)
        self.assertEqual([], self.calls)


class MultiAccountDailyTask:
    """假任务：类名必须真实，patch 按类名判断任务类型。"""

    def __init__(self, folder='cfg'):
        self.executor = MagicMock(config_folder=folder)


class TestTaskServerWindow(unittest.TestCase):
    """设备窗口跟随任务选择的客户端；任务没选才回退全局默认。"""

    def _store_module(self, accounts):
        store_cls = MagicMock()
        store_cls.return_value.load.return_value = accounts
        return MagicMock(MultiAccountConfigStore=store_cls)

    def test_multi_account_first_enabled_account_wins(self):
        accounts = [
            {'account_key': 'a', 'server': None, 'enabled': False},
            {'account_key': 'b', 'server': '国际服', 'enabled': True},
            {'account_key': 'c', 'server': '国服', 'enabled': True},
        ]
        with patch.dict('sys.modules', {
                'src.task.account.MultiAccountConfigStore': self._store_module(accounts)}):
            self.assertEqual('国际服', dsp._task_selected_server(MultiAccountDailyTask()))

    def test_task_unselected_returns_none(self):
        accounts = [{'account_key': 'a', 'server': None, 'enabled': True}]
        with patch.dict('sys.modules', {
                'src.task.account.MultiAccountConfigStore': self._store_module(accounts)}):
            self.assertIsNone(dsp._task_selected_server(MultiAccountDailyTask()))

    def test_window_marker_fallback(self):
        mgr = FakeDeviceManager([])
        mgr.windows_capture_config = {'exe': 'Client-Win64-Shipping.exe'}
        with patch('config.configured_client_path', return_value=None), \
                patch('src.client_lifecycle.find_client_windows', return_value=[
                    (1, '鸣潮', 11,
                     'D:/Games/国服/Client/Binaries/Win64/Client-Win64-Shipping.exe'),
                    (2, '鸣潮', 12,
                     'D:/Games/GJ/Client/Binaries/Win64/Client-Win64-Shipping.exe'),
                ]):
            self.assertEqual(2, dsp._window_hwnd_for_server(mgr, '国际服'))
            self.assertEqual(1, dsp._window_hwnd_for_server(mgr, '国服'))

    def test_window_ignores_non_client_exe(self):
        """窗口 basename 不在 windows_capture_config.exe 里时不得被选中。"""
        mgr = FakeDeviceManager([])
        mgr.windows_capture_config = {'exe': 'Client-Win64-Shipping.exe'}
        with patch('config.configured_client_path', return_value=None), \
                patch('src.client_lifecycle.find_client_windows', return_value=[
                    (1, '鸣潮', 11, 'D:/Games/国服/Client.exe'),
                    (2, '鸣潮', 12, 'D:/Games/GJ/Client.exe'),
                ]):
            self.assertIsNone(dsp._window_hwnd_for_server(mgr, '国际服'))

    def test_visible_window_followed_when_task_unspecified(self):
        # 任务没选客户端时跟随当前已打开、能识别的窗口，而不是全局默认。
        accounts = [{'account_key': 'a', 'server': None, 'enabled': True}]
        with patch.dict('sys.modules', {
                'src.task.account.MultiAccountConfigStore': self._store_module(accounts)}), \
                patch.object(dsp, '_visible_client_server', return_value='国际服'), \
                patch('config.server_override', return_value=None), \
                patch.dict('sys.modules', {'src.schedule_runtime': MagicMock(
                    scheduled_server=lambda: None)}), \
                patch('config.get_current_server', return_value='国服'):
            self.assertEqual('国际服', dsp._desired_server(MultiAccountDailyTask()))

    def test_no_visible_window_falls_back_to_default(self):
        accounts = [{'account_key': 'a', 'server': None, 'enabled': True}]
        with patch.dict('sys.modules', {
                'src.task.account.MultiAccountConfigStore': self._store_module(accounts)}), \
                patch.object(dsp, '_visible_client_server', return_value=None), \
                patch('config.server_override', return_value=None), \
                patch.dict('sys.modules', {'src.schedule_runtime': MagicMock(
                    scheduled_server=lambda: None)}), \
                patch('config.get_current_server', return_value='国服'):
            self.assertEqual('国服', dsp._desired_server(MultiAccountDailyTask()))

    def test_task_choice_beats_visible_window(self):
        accounts = [{'account_key': 'a', 'server': '国服', 'enabled': True}]
        with patch.dict('sys.modules', {
                'src.task.account.MultiAccountConfigStore': self._store_module(accounts)}), \
                patch.object(dsp, '_visible_client_server', return_value='国际服'), \
                patch('config.server_override', return_value=None), \
                patch.dict('sys.modules', {'src.schedule_runtime': MagicMock(
                    scheduled_server=lambda: None)}), \
                patch('config.get_current_server', return_value='国际服'):
            self.assertEqual('国服', dsp._desired_server(MultiAccountDailyTask()))

    def test_two_servers_open_returns_none(self):
        mgr = FakeDeviceManager([])
        with patch('config.configured_client_path', side_effect=lambda server: None), \
                patch('src.client_lifecycle.find_client_windows', return_value=[
                    (1, '鸣潮', 11,
                     'D:/Games/国服/Client/Binaries/Win64/Client-Win64-Shipping.exe'),
                    (2, '鸣潮', 12,
                     'D:/Games/GJ/Client/Binaries/Win64/Client-Win64-Shipping.exe'),
                ]):
            self.assertIsNone(dsp._visible_client_server())

    def test_update_preselects_task_window(self):
        mgr = FakeDeviceManager([])
        mgr.windows_capture_config = {'exe': 'Client-Win64-Shipping.exe'}
        recorded = []
        dsp._original_update_pc_device = lambda self: recorded.append('called')
        with patch.object(dsp, '_desired_server', return_value='国际服'), \
                patch.object(dsp, '_window_hwnd_for_server', return_value=99):
            dsp._update_pc_device(mgr)
        self.assertEqual(99, mgr.config['selected_hwnd'])
        self.assertEqual(['called'], recorded)


class TestExtraClientCleanup(unittest.TestCase):
    """多余客户端清理开关 + 目标客户端复用/重启判断。

    关闭一律走 ``src.client_lifecycle``：``PostMessage(WM_CLOSE)`` + 窗口轮询，
    绝不在默认路径上出现 ``TerminateProcess``。这里 patch 的是
    ``graceful_close_client`` / ``force_kill_client``，并断言强杀默认不发生。
    """

    CN_LAUNCHER = 'D:/Games/CN/Wuthering Waves Game/Wuthering Waves.exe'
    GLOBAL_LAUNCHER = 'D:/Games/GJ/Wuthering Waves Game/Wuthering Waves.exe'
    CN_EXE = 'D:/Games/CN/Wuthering Waves Game/Client/Binaries/Win64/Client-Win64-Shipping.exe'
    GLOBAL_EXE = 'D:/Games/GJ/Wuthering Waves Game/Client/Binaries/Win64/Client-Win64-Shipping.exe'

    def _windows(self):
        # find_client_windows() -> [(hwnd, title, pid, exe_full_path)]
        return [(1, '鸣潮', 11, self.CN_EXE),
                (2, '鸣潮', 12, self.GLOBAL_EXE)]

    def _switch(self, enabled):
        og = MagicMock()
        og.global_config.get_config.return_value = {
            dsp.CLOSE_EXTRA_CLIENTS_KEY: enabled}
        return og

    def _patch_close(self, stack, closed, result='closed', allow_force=False):
        """Register the graceful-close primitives on ``stack``.

        Records every close attempt so a test can assert that the default path
        never reaches ``force_kill_client``.
        """
        def _graceful(hwnd, pid, timeout=None):
            closed.append(('graceful', hwnd, pid, timeout))
            return result

        def _force(pid):
            closed.append(('force', pid))
            return True

        stack.enter_context(patch('src.client_lifecycle.graceful_close_client',
                                  side_effect=_graceful))
        stack.enter_context(patch('src.client_lifecycle.force_kill_client',
                                  side_effect=_force))
        stack.enter_context(patch.object(dsp, '_graceful_close_timeout', return_value=20.0))
        stack.enter_context(patch.object(dsp, '_allows_force_kill', return_value=allow_force))

    def test_switch_read_from_basic_options(self):
        with patch('Mon.og', self._switch(False)):
            self.assertFalse(dsp._wants_extra_client_cleanup())
        with patch('Mon.og', self._switch(True)):
            self.assertTrue(dsp._wants_extra_client_cleanup())

    def test_closes_other_server_clients(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch('Mon.og', self._switch(True)))
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=self._windows()))
            self._patch_close(stack, closed)
            dsp._close_extra_clients()
        # 只关国际服那一个（hwnd=2 / pid=12），目标国服客户端保持不动。
        self.assertEqual([('graceful', 2, 12, 20.0)], closed)

    def test_close_never_force_kills_by_default(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch('Mon.og', self._switch(True)))
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=self._windows()))
            self._patch_close(stack, closed, result='timeout')
            dsp._close_extra_clients()
        # 优雅关闭超时后默认只记日志：没有任何 force kill 记录。
        self.assertEqual([('graceful', 2, 12, 20.0)], closed)
        self.assertFalse(any(kind == 'force' for kind, *_ in closed))

    def test_force_kill_only_when_explicitly_enabled(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch('Mon.og', self._switch(True)))
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=self._windows()))
            self._patch_close(stack, closed, result='timeout', allow_force=True)
            dsp._close_extra_clients()
        self.assertEqual([('graceful', 2, 12, 20.0), ('force', 12)], closed)

    def test_no_configured_path_closes_nothing(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch('Mon.og', self._switch(True)))
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path', return_value=None))
            self._patch_close(stack, closed)
            dsp._close_extra_clients()
        self.assertEqual([], closed)

    def test_reuses_running_healthy_client(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch.object(dsp, '_running_client_exes',
                                             return_value=[(11, self.CN_EXE)]))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=self._windows()))
            stack.enter_context(patch.object(dsp, '_capture_healthy', return_value=True))
            self._patch_close(stack, closed)
            dsp._ensure_target_client(object())
        self.assertEqual([], closed)

    def test_restarts_client_without_window(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch.object(dsp, '_running_client_exes',
                                             return_value=[(11, self.CN_EXE)]))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=[]))
            self._patch_close(stack, closed)
            dsp._ensure_target_client(object())
        # 找不到窗口时优雅重启：hwnd 未知（0），pid=11。
        self.assertEqual([('graceful', 0, 11, 20.0)], closed)

    def test_restarts_client_with_broken_capture(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch.object(dsp, '_running_client_exes',
                                             return_value=[(11, self.CN_EXE)]))
            stack.enter_context(patch('src.client_lifecycle.find_client_windows',
                                      return_value=self._windows()))
            stack.enter_context(patch.object(dsp, '_capture_healthy', return_value=False))
            self._patch_close(stack, closed)
            dsp._ensure_target_client(object())
        self.assertEqual([('graceful', 1, 11, 20.0)], closed)

    def test_absent_client_left_to_framework(self):
        closed = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(dsp, '_desired_server', return_value='国服'))
            stack.enter_context(patch('config.configured_client_path',
                                      return_value=self.CN_LAUNCHER))
            stack.enter_context(patch.object(dsp, '_running_client_exes', return_value=[]))
            self._patch_close(stack, closed)
            dsp._ensure_target_client(object())
        self.assertEqual([], closed)

    def test_do_start_respects_switch_and_always_preflights(self):
        calls = []
        recorded = []
        dsp._original_do_start = lambda self, task=None, *a, **kw: recorded.append('original') or True
        og = self._switch(False)
        with patch('Mon.og', og), \
                patch.object(dsp, '_close_extra_clients', side_effect=lambda t: calls.append('cleanup')), \
                patch.object(dsp, '_ensure_target_client', side_effect=lambda t: calls.append('preflight')):
            self.assertTrue(dsp._do_start(MagicMock()))
        self.assertEqual(['preflight'], calls)
        self.assertEqual(['original'], recorded)

        calls.clear()
        og = self._switch(True)
        with patch('Mon.og', og), \
                patch.object(dsp, '_close_extra_clients', side_effect=lambda t: calls.append('cleanup')), \
                patch.object(dsp, '_ensure_target_client', side_effect=lambda t: calls.append('preflight')):
            dsp._do_start(MagicMock())
        self.assertEqual(['cleanup', 'preflight'], calls)
        self.assertEqual(['original', 'original'], recorded)


class TestInstall(unittest.TestCase):

    def test_patches_both_methods(self):
        # 用真实类（不是 MagicMock）验证描述符绑定：MagicMock 的属性访问不走
        # __get__，会掩盖 v1.0.77 的 "self 丢失" 崩溃。
        class DM:
            def get_devices(self):
                return []

            def set_preferred_device(self, imei=None, index=-1):
                return None

            def update_pc_device(self):
                return None

        dsp._INSTALLED = False
        dsp._PATCHED = None
        with patch.dict('sys.modules', {'Mon': MagicMock(),
                                        'Mon.device': MagicMock(),
                                        'Mon.device.DeviceManager': MagicMock(DeviceManager=DM)}):
            dsp.install()
        self.assertTrue(dsp._INSTALLED)
        self.assertIsInstance(DM.__dict__['get_devices'], dsp._BoundMethod)

        # 关键：实例调用（不显式传 self）必须正常工作且 self 正确绑定
        mgr = FakeDeviceManager([adb(), browser(), pc()])
        dm = DM()
        dm.device_dict = mgr.device_dict
        dm.config = mgr.config
        self.assertEqual(['pc', 'browser', 'adb'],
                         [d['imei'] for d in dm.get_devices()])

    def test_bound_method_binds_self_like_cython_builtin(self):
        """守卫：Cython 把函数编译成无 __get__ 的 builtin 时，实例调用不能丢 self。

        v1.0.77 崩溃根因就是裸函数被编译后 ``instance.get_devices()`` 不传
        self，报 "takes exactly 1 positional argument (0 given)"。
        """
        def bare_get(self):
            return list(self.device_dict)

        class FakeBuiltin:
            """模拟 Cython 编译产物：函数没有 __get__，不自动绑定。"""
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, *args, **kwargs):
                return self.fn(*args, **kwargs)

        bound = dsp._BoundMethod(FakeBuiltin(bare_get))

        class Host:
            get_devices = bound

        host = Host()
        host.device_dict = {'a': 1, 'b': 2}
        # 实例调用，self 必须由描述符闭包注入
        self.assertEqual(['a', 'b'], host.get_devices())

    def test_browser_enabled_in_config(self):
        src = Path('config.py').read_text(encoding='utf-8')
        self.assertIn("    'browser': {", src)
        self.assertIn("'url': 'https://mc.kurogames.com/cloud/#/'", src)


class TestCustomFlowPreSwitchFromBrowser(unittest.TestCase):
    """强停云鸣潮后窗口仍锁在 browser 时，PC 自定义任务流不得误拉起云鸣潮。"""

    def _make_flow_task(self, folder, steps, flow_name='默认流程'):
        import json
        Path(folder, 'CustomFlows.json').write_text(
            json.dumps({flow_name: steps}, ensure_ascii=False), encoding='utf-8'
        )

        class CustomFlowTask:
            pass

        task = CustomFlowTask()
        task.executor = MagicMock(config_folder=folder)
        task.config = {'Custom Flow': flow_name}
        return task

    def test_task_desired_device_variants(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            for raw, expected in (
                ('PC 客户端', 'pc'),
                ('PC鸣潮', 'pc'),
                ('云鸣潮', 'browser'),
                ('跟随默认', None),
            ):
                task = self._make_flow_task(folder, [
                    {'id': 'start_game', 'enabled': True, 'params': {'服务器': '国服', '运行设备': raw}},
                ])
                with patch('src.schedule_runtime.scheduled_device', return_value=None):
                    self.assertEqual(dsp._task_desired_device(task), expected, raw)

            # Scheduled override wins over flow step
            task = self._make_flow_task(folder, [
                {'id': 'start_game', 'enabled': True, 'params': {'服务器': '国服', '运行设备': 'PC 客户端'}},
            ])
            with patch('src.schedule_runtime.scheduled_device', return_value='browser'):
                self.assertEqual(dsp._task_desired_device(task), 'browser')

    def test_before_start_hook_switches_browser_to_pc(self):
        import tempfile
        from types import SimpleNamespace
        # Pre-import config/numpy before patch.dict('sys.modules', ...), otherwise
        # patch.dict deletes newly-loaded C-extension modules on exit.
        import config  # noqa: F401
        with tempfile.TemporaryDirectory() as folder:
            task = self._make_flow_task(folder, [
                {'id': 'start_game', 'enabled': True, 'params': {'服务器': '国服', '运行设备': 'PC 客户端'}},
            ])
            dm = SimpleNamespace(
                config={'preferred': 'browser'},
                device_dict={'browser': browser(), 'pc_1': pc('pc_1')},
                capture_method=None,
                get_preferred_device=lambda: dm.device_dict.get(dm.config['preferred']),
            )
            fake_mon = MagicMock()
            fake_mon.og = SimpleNamespace(device_manager=dm)
            fake_cloud = MagicMock()
            with patch.dict('sys.modules', {'Mon': fake_mon, 'src.cloud_compat': fake_cloud}), \
                    patch('src.schedule_runtime.scheduled_device', return_value=None), \
                    patch.object(dsp, '_wants_extra_client_cleanup', return_value=False), \
                    patch('src.flow_start_patch._should_skip_start_device', return_value='custom flow owns game start'):
                dsp._before_start_hook(None, task)
            self.assertEqual(dm.config['preferred'], 'pc_1')
            fake_cloud.close_cloud_browser.assert_called_once_with(dm)

    def test_device_manager_do_start_suppresses_eager_browser_launch(self):
        from types import SimpleNamespace

        class FakeBrowserCM:
            def __init__(self, *args, **kwargs):
                self.started = False
                self._automation_active = False

            def start_browser(self):
                self.started = True

            def connected(self):
                return False

        class FakeBrowserInteraction:
            def __init__(self, capture):
                self.capture = capture

        dm = SimpleNamespace(
            config={'preferred': 'browser'},
            device_dict={'browser': browser()},
            capture_method=None,
            interaction=None,
            browser_config={},
            exit_event=MagicMock(),
            global_config=MagicMock(),
            _leave_child_session=MagicMock(),
            get_preferred_device=lambda: dm.device_dict.get(dm.config['preferred']),
        )
        ctrl = SimpleNamespace()
        ctrl.__dict__['_active_task'] = object()
        fake_mon = MagicMock()
        fake_mon.og = SimpleNamespace(app=SimpleNamespace(start_controller=ctrl))
        fake_mon.BrowserInteraction = FakeBrowserInteraction
        fake_browser_mod = MagicMock(BrowserCaptureMethod=FakeBrowserCM)

        with patch.dict('sys.modules', {
            'Mon': fake_mon,
            'Mon.device.capture_methods.browser': fake_browser_mod,
        }), \
                patch('src.flow_start_patch._should_skip_start_device', return_value='custom flow owns game start'), \
                patch.object(dsp, '_original_dm_do_start') as orig_do_start:
            dsp._device_manager_do_start(dm, notify=True)
            orig_do_start.assert_not_called()
            self.assertIsInstance(dm.capture_method, FakeBrowserCM)
            self.assertFalse(dm.capture_method.started)
            fake_mon.communicate.adb_devices.emit.assert_called_once_with(True)

            # When no active task is in pre-launch, delegate normally
            ctrl.__dict__['_active_task'] = None
            dsp._device_manager_do_start(dm, notify=False)
            orig_do_start.assert_called_once_with(dm, notify=False)


if __name__ == '__main__':
    unittest.main()
