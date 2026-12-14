import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from Mon import TaskDisabledException
from src.char.BaseChar import BaseChar
from src.char.CharFactory import get_char_by_pos
from src.scene.WWScene import WWScene
from src.task.AutoCombatTask import AutoCombatTask


AUTO_COMBAT_SRC = Path('src/task/AutoCombatTask.py').read_text(encoding='utf-8')


class TestAutoCombatTask(unittest.TestCase):
    def test_runtime_error_does_not_persist_disable(self):
        """运行期异常不能再把自动战斗开关写死为关闭。"""
        tree = ast.parse(AUTO_COMBAT_SRC)
        run = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == 'run')
        source = ast.get_source_segment(AUTO_COMBAT_SRC, run)
        self.assertIn('except TaskDisabledException:', source)
        self.assertIn('except Exception as error:', source)
        self.assertIn('return False', source)

    def setUp(self):
        self.scene = WWScene()
        self.executor = Mock(scene=self.scene, debug=False)
        self.task = AutoCombatTask(self.executor, None)
        self.task.tr = str
        self.task.scene = self.scene
        self.task.config = dict(self.task.default_config)
        self.task.char_config = {}
        self.task.warm_up_char_features = Mock()
        self.task.in_team_and_world = Mock(return_value=True)
        self.task.in_world = Mock(return_value=True)
        self.task.switch_healer = Mock()
        self.task.combat_end = Mock()

    def seed_combat(self):
        old_char = BaseChar(self.task, 0, char_name='old_team')
        old_char.is_current_char = True
        old_char.perform = Mock(side_effect=TaskDisabledException)
        self.task.chars = [old_char, None, None]
        self.task._in_combat = True
        self.task.in_liberation = True
        self.task.skip_combat_check = True
        self.task.cds = {'resonance': 12}
        self.task.freeze_durations = [(1, 2, 0.1)]
        self.scene.set_in_combat()
        return old_char

    def assert_combat_cleared(self):
        self.assertFalse(self.task._in_combat)
        self.assertFalse(self.task.in_liberation)
        self.assertFalse(self.task.skip_combat_check)
        self.assertFalse(self.task.in_sleep_check)
        self.assertEqual(self.task.chars, [None, None, None])
        self.assertEqual(self.task.cds, {})
        self.assertEqual(self.task.freeze_durations, [])
        self.assertFalse(self.scene.in_combat())

    def test_capture_error_keeps_switch_enabled(self):
        self.seed_combat()
        self.task.run_auto_combat = Mock(side_effect=RuntimeError('no frame for 10 sec'))
        self.assertFalse(self.task.run())
        self.assertTrue(self.task.config['_enabled'])
        self.assert_combat_cleared()

    def test_disable_during_rotation_cleans_up_and_propagates(self):
        old_char = self.seed_combat()

        with self.assertRaises(TaskDisabledException):
            self.task.run()

        old_char.perform.assert_called_once()
        self.assert_combat_cleared()
        self.task.combat_end.assert_not_called()
        self.task.switch_healer.assert_called_once()

    def test_disable_inside_combat_check_cleans_up_and_propagates(self):
        old_char = self.seed_combat()
        self.task.in_liberation = False
        self.scene.reset()
        self.task.check_f_break = Mock()
        self.task.on_combat_check = Mock(return_value=True)
        self.task.has_target = Mock(side_effect=TaskDisabledException)

        with self.assertRaises(TaskDisabledException):
            self.task.run()

        self.assert_combat_cleared()
        old_char.perform.assert_not_called()
        self.task.combat_end.assert_not_called()
        self.task.switch_healer.assert_not_called()

    def test_disable_between_runs_invalidates_chars_before_reentry(self):
        old_char = self.seed_combat()
        self.task._in_combat = False
        self.task.in_liberation = False
        self.task._enabled = True
        self.task.disable()
        self.task.enable()
        self.scene.reset()
        self.task.load_hotkey = Mock()
        self.task.in_team = Mock(return_value=(True, 0, 3))
        self.task.get_box_by_name = Mock()
        self.task.has_target = Mock(return_value=True)
        self.task.find_one = Mock(return_value=None)
        # Simulate an obscured portrait: no match must not revive an old char.
        self.task.find_best_match_in_box = Mock(return_value=None)
        recognized_chars = []

        def recognize(task, box, index, previous):
            self.assertIsNone(previous)
            char = get_char_by_pos(task, box, index, previous)
            char.perform = Mock(side_effect=TaskDisabledException)
            recognized_chars.append(char)
            return char

        with patch('src.task.BaseCombatTask.get_char_by_pos', side_effect=recognize):
            with self.assertRaises(TaskDisabledException):
                self.task.run()

        self.assertEqual([char.char_name for char in recognized_chars], ['unknown'] * 3)
        old_char.perform.assert_not_called()
        recognized_chars[0].perform.assert_called_once()
        self.assert_combat_cleared()

    def test_leaving_world_invalidates_combat_and_chars(self):
        old_char = self.seed_combat()
        self.task.in_team_and_world.return_value = False

        self.assertFalse(self.task.run())

        self.assert_combat_cleared()
        old_char.perform.assert_not_called()
        self.task.switch_healer.assert_not_called()

    def test_normal_polling_preserves_character_cache(self):
        char = BaseChar(self.task, 0, char_name='same_team')
        self.task.chars = [char, None, None]
        self.task.in_combat = Mock(return_value=False)

        self.assertFalse(self.task.run())
        self.scene.reset()
        self.assertFalse(self.task.run())

        self.assertIs(self.task.chars[0], char)

    def test_sleep_restores_skip_flag_after_disable(self):
        char = BaseChar(self.task, 0)
        for previous in (False, True):
            for check_combat in (False, True):
                with self.subTest(previous=previous, check_combat=check_combat):
                    self.task.skip_combat_check = previous

                    def interrupt_sleep(seconds):
                        self.assertEqual(self.task.skip_combat_check, previous or not check_combat)
                        raise TaskDisabledException()

                    self.task.sleep = interrupt_sleep
                    with self.assertRaises(TaskDisabledException):
                        char.sleep(0.1, check_combat=check_combat)
                    self.assertEqual(self.task.skip_combat_check, previous)

    def test_nested_sleep_keeps_outer_combat_check_suppressed(self):
        char = BaseChar(self.task, 0)
        flags = []

        def sleep(seconds):
            flags.append(self.task.skip_combat_check)
            if seconds == 1:
                char.sleep(0.1)
                flags.append(self.task.skip_combat_check)

        self.task.sleep = sleep
        char.sleep(1, check_combat=False)

        self.assertEqual(flags, [True, True, True])
        self.assertFalse(self.task.skip_combat_check)

    def test_disable_from_executor_thread_preserves_enabled_and_config(self):
        self.task._enabled = True
        self.task.config['_enabled'] = True
        self.executor.is_executor_thread = Mock(return_value=True)

        self.task.disable()

        self.assertTrue(self.task._enabled)
        self.assertTrue(self.task.config['_enabled'])
        self.assertTrue(self.task._reset_combat_on_run)

    def test_disable_from_main_thread_still_disables(self):
        self.task._enabled = True
        self.task.config['_enabled'] = True
        self.executor.is_executor_thread = Mock(return_value=False)

        self.task.disable()

        self.assertFalse(self.task._enabled)
        self.assertFalse(self.task.config['_enabled'])

    def test_f_key_start_and_axis_watch_macrokit_wired(self):
        import time
        from unittest.mock import patch
        import config as app_config
        from src.combat import AxisWatch, MacroKit

        self.assertTrue(hasattr(AxisWatch, 'start_f_watch'))
        self.assertTrue(hasattr(MacroKit, 'MacroKit'))
        self.assertIn(
            ['src.combat.FKeyStart', 'FStartCombatTask'],
            app_config.config.get('trigger_tasks', []),
        )

        self.assertFalse(self.task.default_config[self.task.F_START_KEY])
        self.task._f_consumed = -1.0
        self.task.config[self.task.F_START_KEY] = True
        self.task.config[self.task.F_DELAY_KEY] = 0.0
        self.task.config[self.task.F_GRACE_KEY] = 10.0
        self.task.note_f_prompt = lambda: None
        self.task.load_chars = lambda: True
        self.task.is_open_world_auto_combat = lambda: False
        self.task.pressed_to_absorb = lambda ts: False
        self.task.find_one = lambda *args, **kwargs: None
        self.task.middle_click = lambda *args, **kwargs: True
        self.task.last_f_press = lambda: time.time()

        # 未进入自动打本开启监听时，不触发按 F 开战
        self.assertFalse(self.task.should_start_combat_by_key())

        with patch('src.task.AutoCombatTask.f_key_watcher.is_running', return_value=True), \
                patch('src.task.AutoCombatTask.f_key_watcher.stop') as stop_mock:
            self.assertTrue(self.task.should_start_combat_by_key())
            self.assertTrue(self.task.start_combat_by_key())
            stop_mock.assert_called_once()
        self.assertTrue(self.task._in_combat)
        self.assertGreater(self.task._f_grace_since, 0)
        # 保护期内未锁到目标不卡 3s 找怪
        with patch.object(self.task, 'target_visible', return_value=False):
            self.assertTrue(self.task.target_enemy(wait=True))

    def test_on_create_does_not_start_f_key_watcher_and_stop_uninstalls_filter(self):
        from unittest.mock import patch
        from src.combat.FKeyStart import FKeyWatcher

        with patch('src.task.AutoCombatTask.f_key_watcher.start') as start_mock:
            self.task.on_create()
            start_mock.assert_not_called()

        watcher = FKeyWatcher()
        with patch('src.combat.FKeyStart.install_self_f_filter') as install_mock, \
                patch('src.combat.FKeyStart.uninstall_self_f_filter') as uninstall_mock:
            watcher.start(lambda: False)
            try:
                install_mock.assert_called_once()
                self.assertTrue(watcher.is_running())
            finally:
                watcher.stop()
            uninstall_mock.assert_called_once()
            self.assertFalse(watcher.is_running())

    def test_axis_watch_stop_watches_exits_threads_cleanly(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from src.combat.AxisWatch import start_enable_watch, start_f_watch, stop_watches

        dummy = SimpleNamespace(enabled=True)
        with patch('src.combat.AxisWatch.ctypes.windll.user32.GetAsyncKeyState', return_value=0):
            start_enable_watch(dummy)
            start_f_watch(dummy)
            self.assertTrue(dummy._ww_enable_watch_started)
            self.assertTrue(dummy._f_watch_started)
            stop_watches(dummy)
            self.assertTrue(dummy._axis_watch_stop.is_set())
            self.assertFalse(dummy._ww_enable_watch_started)
            self.assertFalse(dummy._f_watch_started)

    def test_self_f_key_state_proxy_supports_ctypes_attrs_and_class_binding(self):
        import ctypes
        from src.combat.FKeyStart import F_VK, FKeyWatcher, _filter_self_f

        class FakeKeyState:
            def __init__(self):
                self.argtypes = None
                self.restype = None
                self.errcheck = None
                self.extra_attr = 'ok'
                self.calls = []

            def __call__(self, vk):
                self.calls.append(vk)
                return -32768

        watcher = FKeyWatcher()
        original = FakeKeyState()
        proxy = _filter_self_f(original, watcher)

        # Not a descriptor: attaching as a class attribute (like pynput KeyTranslator._GetAsyncKeyState)
        # must not bind `self` as the first argument.
        self.assertFalse(hasattr(proxy, '__get__'))

        class DummyTranslator:
            _GetAsyncKeyState = proxy

        translator = DummyTranslator()
        translator._GetAsyncKeyState.argtypes = (ctypes.c_int,)
        translator._GetAsyncKeyState.restype = ctypes.c_short
        translator._GetAsyncKeyState.errcheck = lambda res, func, args: res

        self.assertEqual(original.argtypes, (ctypes.c_int,))
        self.assertEqual(original.restype, ctypes.c_short)
        self.assertIsNotNone(original.errcheck)
        self.assertEqual(proxy.argtypes, (ctypes.c_int,))
        self.assertEqual(proxy.restype, ctypes.c_short)
        self.assertEqual(proxy.extra_attr, 'ok')

        # Not self-pressing: passes through F_VK and other keys
        self.assertEqual(translator._GetAsyncKeyState(F_VK), -32768)
        self.assertEqual(translator._GetAsyncKeyState(0x41), -32768)

        # Self-pressing: suppresses F_VK and ctypes.c_int(F_VK), passes through other keys
        watcher.note_self_key('f')
        try:
            self.assertEqual(translator._GetAsyncKeyState(F_VK), 0)
            self.assertEqual(translator._GetAsyncKeyState(ctypes.c_int(F_VK)), 0)
            self.assertEqual(translator._GetAsyncKeyState(0x41), -32768)
        finally:
            watcher.note_self_key_up('f')

    def test_portable_preflight_import_order_with_pynput(self):
        import os
        import subprocess
        import sys

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
        script = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {repo_root!r})\n"
            "import config as app_config\n"
            "cfg = app_config.config\n"
            "mods = set()\n"
            "for key in ('onetime_tasks', 'trigger_tasks', 'custom_tabs'):\n"
            "    for entry in cfg.get(key, []) or []:\n"
            "        if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):\n"
            "            mods.add(entry[0])\n"
            "for key in ('scene', 'my_app'):\n"
            "    entry = cfg.get(key)\n"
            "    if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):\n"
            "        mods.add(entry[0])\n"
            "for m in sorted(mods):\n"
            "    importlib.import_module(m)\n"
            "for dep in ('pynput.keyboard._win32', 'pynput.mouse._win32', 'pynput._util.win32'):\n"
            "    importlib.import_module(dep)\n"
            "print('PREFLIGHT_SUBPROCESS_OK')\n"
        )
        proc = subprocess.run(
            [sys.executable, '-c', script],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Preflight import failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIn('PREFLIGHT_SUBPROCESS_OK', proc.stdout)


if __name__ == '__main__':
    unittest.main()
