"""基础按键按压时长配置与开关的单元测试。"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from src import humanize_patch as hp

REPO = Path(__file__).resolve().parents[1]


def _executor(custom_enabled=False, ms=50, jitter=0, humanized=False):
    ex = Mock()
    cfg = {
        hp.KEY_PRESS_ENABLED: custom_enabled,
        hp.KEY_PRESS_DURATION_MS: ms,
        hp.KEY_PRESS_JITTER_MS: jitter,
        hp.KEY_ENABLED: humanized,
    }
    gc = Mock()
    gc.get_config.return_value = cfg
    ex.global_config = gc
    return ex


class TestKeyPressDurationConfig(unittest.TestCase):
    def test_config_defaults_present(self):
        source = (REPO / 'config.py').read_text(encoding='utf-8')
        self.assertIn("'Enable Custom Key Press Duration': False", source)
        self.assertIn("'Base Key Press Duration (ms)': 50", source)
        self.assertIn("'Key Press Duration Jitter (ms)': 10", source)


class TestResolveKeyDownTime(unittest.TestCase):
    def test_disabled_keeps_original_down_time(self):
        ex = _executor(custom_enabled=False, ms=80, jitter=10, humanized=False)
        self.assertEqual(hp._resolve_key_down_time(0.01, ex), 0.01)
        self.assertEqual(hp._resolve_key_down_time(0.02, ex), 0.02)

    def test_enabled_with_zero_jitter_overrides_short_press_but_keeps_long_press(self):
        ex = _executor(custom_enabled=True, ms=50, jitter=0, humanized=False)
        self.assertEqual(hp._resolve_key_down_time(0.01, ex), 0.05)
        self.assertEqual(hp._resolve_key_down_time(0.02, ex), 0.05)
        self.assertEqual(hp._resolve_key_down_time(0.6, ex), 0.6)

    def test_enabled_with_jitter_fluctuates_within_configured_range(self):
        ex = _executor(custom_enabled=True, ms=50, jitter=15, humanized=False)
        samples = [hp._resolve_key_down_time(0.02, ex) for _ in range(120)]
        self.assertTrue(all(0.035 <= v <= 0.065 for v in samples))
        self.assertGreater(len(set(samples)), 10)
        self.assertEqual(hp._resolve_key_down_time(0.6, ex), 0.6)

    def test_default_jitter_applies_when_key_omitted(self):
        ex = Mock()
        gc = Mock()
        gc.get_config.return_value = {
            hp.KEY_PRESS_ENABLED: True,
            hp.KEY_PRESS_DURATION_MS: 50,
        }
        ex.global_config = gc
        samples = [hp._resolve_key_down_time(0.02, ex) for _ in range(120)]
        self.assertTrue(all(0.04 <= v <= 0.06 for v in samples))
        self.assertGreater(len(set(samples)), 10)

    def test_clamps_out_of_range_and_invalid_values(self):
        self.assertEqual(hp._custom_key_press_params(_executor(True, ms=1, jitter=-5)), (0.01, 0.0))
        self.assertEqual(hp._custom_key_press_params(_executor(True, ms=999, jitter=999)), (0.15, 0.05))
        self.assertEqual(hp._custom_key_press_params(_executor(True, ms='bad', jitter='bad')), (0.05, 0.01))

    def test_combined_with_humanize_when_jitter_zero_stays_around_base_duration(self):
        ex = _executor(custom_enabled=True, ms=60, jitter=0, humanized=True)
        samples = [hp._resolve_key_down_time(0.02, ex) for _ in range(100)]
        self.assertTrue(all(0.048 <= v <= 0.072 for v in samples))
        self.assertGreater(len(set(samples)), 10)

    def test_key_hook_applies_custom_duration(self):
        op = Mock()
        op.executor = _executor(custom_enabled=True, ms=70, jitter=0, humanized=False)
        key, dt = hp._key_hook(op, 'e', 0.02)
        self.assertEqual(key, 'e')
        self.assertEqual(dt, 0.07)

    def test_click_hook_humanizes_ui_200ms_and_post_click_invokes_micro_break(self):
        from unittest.mock import patch

        op = Mock()
        op.executor = _executor(custom_enabled=False, humanized=True)
        samples = [hp._click_hook(op, 100, 200, 0.2)[2] for _ in range(80)]
        self.assertTrue(all(hp.UI_CLICK_MIN <= v <= hp.UI_CLICK_MAX for v in samples))
        self.assertGreater(len(set(samples)), 10)
        # Explicit long press untouched
        self.assertEqual(hp._click_hook(op, 100, 200, 0.8)[2], 0.8)

        order = []

        class GardenTask:
            pass

        act = GardenTask()
        act.executor = _executor(humanized=True)
        with patch.object(hp, '_ORIG_CLICK', side_effect=lambda *a, **k: order.append('click') or True), \
                patch.object(hp, '_ORIG_SLEEP', side_effect=lambda self_, s: order.append(('sleep', s))):
            hp._MICRO_COUNT = hp._MICRO_NEXT - 1
            # _click_hook itself must NOT sleep before the click
            hp._click_hook(act, 10, 20, 0.2)
            self.assertEqual(order, [])
            # _patched_post_click runs click first, then micro-break sleep
            self.assertTrue(hp._patched_post_click(act, 10, 20, down_time=0.2))
        self.assertEqual(order[0], 'click')
        self.assertEqual(order[1][0], 'sleep')

    def test_basewwtask_click_preserves_explicit_down_time(self):
        from src.task.BaseWWTask import BaseWWTask
        from Mon import BaseTask
        from unittest.mock import patch

        task = BaseWWTask.__new__(BaseWWTask)
        task.width_of_screen = lambda r: int(1280 * r)
        task.height_of_screen = lambda r: int(720 * r)
        with patch.object(BaseTask, 'click', return_value=True) as super_click:
            task.click(100, 200)
            self.assertEqual(super_click.call_args.kwargs['down_time'], 0.2)
            task.click(100, 200, down_time=0.04)
            self.assertEqual(super_click.call_args.kwargs['down_time'], 0.04)

    def test_patched_swipe_holds_before_move_and_settles_before_mouse_up(self):
        from unittest.mock import patch

        events = []

        class FakeInteraction:
            capture = _executor(humanized=True)

            def move(self, x, y, down_btn=0):
                events.append(('move', x, y, down_btn))

            def mouse_down(self, x, y):
                events.append(('down', x, y))

            def mouse_up(self):
                events.append(('up',))

        with patch('src.humanize_patch.time.sleep', side_effect=lambda s: events.append(('sleep', round(s, 3)))):
            hp._patched_swipe(FakeInteraction(), 100, 100, 200, 100, duration=0.2, settle_time=0.5)

        down_idx = next(i for i, e in enumerate(events) if e[0] == 'down')
        up_idx = next(i for i, e in enumerate(events) if e[0] == 'up')
        first_held_move = next(i for i, e in enumerate(events) if e[0] == 'move' and e[3] == 1)
        self.assertGreater(first_held_move, down_idx)
        # Hold sleep happens between mouse_down and first held move
        self.assertTrue(any(e[0] == 'sleep' for e in events[down_idx:first_held_move]))
        # settle_time=0.5 happens in 5x 0.1s chunks before mouse_up.
        # Count only sleeps after the first held move: the hold sleep before it
        # is randomized (0.1 * uniform(0.9, 1.15)) and can round to 0.1.
        self.assertEqual(events[first_held_move:up_idx].count(('sleep', 0.1)), 5)
        self.assertEqual(events[-1], ('up',))


if __name__ == '__main__':
    unittest.main()
