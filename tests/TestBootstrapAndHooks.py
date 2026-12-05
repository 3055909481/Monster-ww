"""Regression tests for unified bootstrap and Mon.hooks runtime extensions."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from Mon.hooks import hooks

ROOT = Path(__file__).resolve().parents[1]


class TestUnifiedBootstrap(unittest.TestCase):
    def test_all_entrypoints_share_bootstrap(self):
        for entry, expected_gui in (
            ("main.py", "qt"),
            ("main_debug.py", "qt"),
            ("main_web.py", "web"),
        ):
            src = (ROOT / entry).read_text(encoding="utf-8")
            self.assertIn("from src.bootstrap import bootstrap", src, f"{entry} missing bootstrap import")
            self.assertIn(f'bootstrap(gui_type="{expected_gui}")',
                          src.replace("'", '"'),
                          f"{entry} does not pass gui_type={expected_gui}")

    def test_bootstrap_order_and_web_mode_filters_qt_only(self):
        from src import bootstrap as bs

        post_names = [name for name, _ in bs._POST_OK_EXTENSIONS]
        self.assertLess(
            post_names.index("src.click_jitter"),
            post_names.index("src.humanize_patch"),
            "click_jitter must precede humanize_patch",
        )

        installed = []

        def fake_import(name):
            installed.append(name)
            return SimpleNamespace(install=lambda: None)

        with patch.object(bs.importlib, "import_module", side_effect=fake_import):
            failed = bs.install_post_ok_extensions(gui_type="web")
        self.assertEqual(failed, [])
        self.assertIn("src.click_jitter", installed)
        self.assertIn("src.humanize_patch", installed)
        self.assertIn("src.ak_accel_patch", installed)
        self.assertIn("src.exit_cleanup", installed)
        self.assertNotIn("src.schedule_patch", installed)
        self.assertNotIn("src.team_overlay", installed)

    def test_bootstrap_logs_and_reports_failed_extension(self):
        from src import bootstrap as bs

        def fake_import(name):
            if name == "src.click_jitter":
                raise RuntimeError("broken ext")
            return SimpleNamespace(install=lambda: None)

        with patch.object(bs.importlib, "import_module", side_effect=fake_import):
            failed = bs.install_post_ok_extensions(gui_type="web")
        self.assertEqual(failed, ["src.click_jitter"])


class TestMonHooksExtensions(unittest.TestCase):
    def setUp(self):
        hooks.reset()

    def tearDown(self):
        hooks.reset()

    def _fake_executor(self, basic_options):
        gc = SimpleNamespace(get_config=lambda name: basic_options if name == "Basic Options" else {})
        return SimpleNamespace(global_config=gc, scene=None, trigger_tasks=[], onetime_tasks=[], sleep=MagicMock())

    def test_click_jitter_via_mon_hooks_preserves_sentinels_and_clamps_zero(self):
        import src.click_jitter as cj

        cj._INSTALLED = False
        self.assertTrue(cj.install())

        op = SimpleNamespace(executor=self._fake_executor({
            cj.KEY_ENABLED: True,
            cj.KEY_RADIUS: 5,
        }))

        # (-1, -1) in-place sentinel must NEVER be jittered
        for _ in range(50):
            x, y, dt = hooks.transform_click(op, -1, -1, 0.02)
            self.assertEqual((x, y, dt), (-1, -1, 0.02))

        # Relative (0, 1) coordinates must NEVER be jittered
        x, y, _ = hooks.transform_click(op, 0.5, 0.5, 0.02)
        self.assertEqual((x, y), (0.5, 0.5))

        # Boolean coordinates must NEVER be jittered
        x, y, _ = hooks.transform_click(op, True, False, 0.02)
        self.assertEqual((x, y), (True, False))

        # Near-zero pixel clicks must clamp >= 0 (never turning into -1 sentinel)
        for _ in range(100):
            x, y, _ = hooks.transform_click(op, 1, 1, 0.02)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x, 6)
            self.assertLessEqual(y, 6)

    def test_humanize_preserves_long_press_and_propagates_task_disabled(self):
        import src.humanize_patch as hp

        hp._INSTALLED = False
        with patch.object(hp, "logger"):
            hp.install()

        op = SimpleNamespace(executor=self._fake_executor({hp.KEY_ENABLED: True}))

        # Short press (0.02) gets randomized into [DOWN_MIN, DOWN_MAX]
        _, _, short_dt = hooks.transform_click(op, 100, 100, 0.02)
        self.assertGreaterEqual(short_dt, hp.DOWN_MIN)
        self.assertLessEqual(short_dt, hp.DOWN_MAX)

        # Explicit long press (0.8s heavy attack) MUST NOT be overwritten
        _, _, long_dt = hooks.transform_click(op, 100, 100, 0.8)
        self.assertEqual(long_dt, 0.8)

        _, key_short = hooks.transform_key(op, "e", 0.02)
        self.assertGreaterEqual(key_short, hp.DOWN_MIN)
        self.assertLessEqual(key_short, hp.DOWN_MAX)

        _, key_long = hooks.transform_key(op, "e", 1.2)
        self.assertEqual(key_long, 1.2)

        # _maybe_micro_break must propagate TaskDisabledException
        class TaskDisabledException(Exception):
            pass

        class GardenTask:
            pass

        hp._MICRO_COUNT = 100
        hp._MICRO_NEXT = 1
        old_sleep = hp._ORIG_SLEEP
        try:
            hp._ORIG_SLEEP = MagicMock(side_effect=TaskDisabledException("stop"))
            with self.assertRaises(TaskDisabledException):
                hp._maybe_micro_break(GardenTask())
        finally:
            hp._ORIG_SLEEP = old_sleep

    def test_humanize_swipe_releases_mouse_up_on_move_failure(self):
        import src.humanize_patch as hp

        fake_interaction = SimpleNamespace(
            capture=None,
            move=MagicMock(side_effect=[None, RuntimeError("window lost")]),
            mouse_down=MagicMock(),
            mouse_up=MagicMock(),
        )
        with patch.object(hp, "_enabled", return_value=True), \
             patch("src.humanize_patch.time.sleep"):
            with self.assertRaises(RuntimeError):
                hp._patched_swipe(fake_interaction, 10, 10, 100, 100, duration=3)
        fake_interaction.mouse_down.assert_called_once()
        fake_interaction.mouse_up.assert_called_once()

    def test_adaptive_interval_via_mon_hooks(self):
        import src.adaptive_interval as ai

        ai._INSTALLED = False
        self.assertTrue(ai.install())

        ex = self._fake_executor({
            ai.KEY_ENABLED: True,
            ai.KEY_IDLE_MIN: 30,
            ai.KEY_IDLE_MAX: 30,
            ai.KEY_COMBAT_MIN: 2,
            ai.KEY_COMBAT_MAX: 2,
        })
        self.assertTrue(hooks.run_trigger_sleep(ex))
        ex.sleep.assert_called_once_with(0.03)

        # Disabled returns False so TaskExecutor falls back to default Trigger Interval
        ex_disabled = self._fake_executor({ai.KEY_ENABLED: False})
        self.assertFalse(hooks.run_trigger_sleep(ex_disabled))

    def test_ak_accel_patch_does_not_swallow_exceptions_or_start_on_failed_prepare(self):
        import src.ak_accel_patch as akp

        akp._accel_owned = False
        ctrl = MagicMock()
        ctrl.start.return_value = True

        # Legacy wrapper path: exception in _original_prepare MUST propagate and NOT call ctrl.start()
        akp._original_prepare = MagicMock(side_effect=RuntimeError("prepare boom"))
        ex = SimpleNamespace(exit_event=SimpleNamespace(is_set=lambda: False), current_task=None)
        with patch("src.ak_accel_patch._should_accelerate", return_value=True), \
             patch("src.ak_accelerator.accelerator", return_value=ctrl):
            with self.assertRaisesRegex(RuntimeError, "prepare boom"):
                akp._patched_prepare_task_for_run(ex, False)
        ctrl.start.assert_not_called()

        # Exception in _original_finish MUST propagate even when _accel_owned is False
        akp._original_finish = MagicMock(side_effect=ValueError("finish boom"))
        with self.assertRaisesRegex(ValueError, "finish boom"):
            akp._patched_finish_task(ex, None, False)

        # Mon.hooks registration path works cleanly
        akp._INSTALLED = False
        akp.install()
        fake_config = SimpleNamespace(ak_exe_path=lambda: "")
        with patch.dict(sys.modules, {"config": fake_config}), \
             patch("src.ak_accel_patch._should_accelerate", return_value=True), \
             patch("src.ak_accelerator.accelerator", return_value=ctrl):
            hooks.emit_task_prepare(ex, False)
            self.assertTrue(akp._accel_owned)
            ctrl.start.assert_called_once()
            hooks.emit_task_finish(ex, None, False)
            self.assertFalse(akp._accel_owned)
            ctrl.stop.assert_called_once()

    def test_exit_cleanup_stops_f_key_watcher_even_when_executor_is_none(self):
        import src.exit_cleanup as ec

        ec._INSTALLED = False
        ec.install()

        watcher = MagicMock()
        uninstall_filter = MagicMock()
        stop_ak = MagicMock()
        fake_og = SimpleNamespace(executor=None, app=None)
        fake_fkey_mod = SimpleNamespace(f_key_watcher=watcher, uninstall_self_f_filter=uninstall_filter)

        with patch.dict(sys.modules, {"src.combat.FKeyStart": fake_fkey_mod}), \
             patch("src.ak_accel_patch.stop_now", stop_ak), \
             patch("Mon.og", fake_og):
            hooks.emit_app_about_to_quit()

        stop_ak.assert_called_once_with(timeout=3)
        watcher.stop.assert_called_once()
        uninstall_filter.assert_called_once()

    def test_flow_start_patch_via_mon_hooks(self):
        import src.flow_start_patch as fsp

        fsp._INSTALLED = False
        fsp.install()

        with patch.object(fsp, "_wants_task_start_game", return_value=False):
            allow, reason = hooks.should_start_device(object(), None)
        self.assertFalse(allow)
        self.assertEqual(reason, "task-start auto launch disabled")

        with patch.object(fsp, "_wants_task_start_game", return_value=True), \
             patch.object(fsp, "_flow_starts_game", return_value=False):
            allow, reason = hooks.should_start_device(object(), None)
        self.assertTrue(allow)
        self.assertIsNone(reason)


if __name__ == "__main__":
    unittest.main()
