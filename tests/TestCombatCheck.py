import time
import unittest
from unittest.mock import MagicMock, patch
from config import config
from Mon.test.TaskTestCase import TaskTestCase
from src.char.BaseChar import BaseChar
from src.Labels import Labels
from src.char.CharFactory import get_char_by_pos
from src.task.AutoCombatTask import AutoCombatTask

config['debug'] = True


def return_true():
    return True


class TestCombatCheck(TaskTestCase):
    task_class = AutoCombatTask
    config = config

    def test_in_combat_check(self):
        self.task.ensure_levitator = return_true
        self.task.do_reset_to_false()
        self.set_image('tests/images/in_combat.png')
        in_combat = self.task.in_combat()
        # self.task.screenshot('in_combat.png', show_box=True)
        # time.sleep(1)
        self.assertTrue(in_combat)

    def test_4k_combat_check(self):
        self.task.ensure_levitator = return_true
        self.task.do_reset_to_false()
        self.set_image("templates_src/57d8d801-BitBlt_True_3840x2160_1759986393607.1733_original.png")
        in_combat = self.task.in_combat()
        # self.task.screenshot('in_combat4k.png', show_box=True)
        # time.sleep(1)
        self.assertTrue(in_combat)

    def test_not_in_combat_check(self):
        self.task.ensure_levitator = return_true
        self.task.do_reset_to_false()
        self.set_image('tests/images/in_combat3.png')
        in_combat = self.task.in_combat()
        self.assertFalse(in_combat)

    def test_target_box_short(self):
        self.set_image('templates_src/25.png')
        self.task.chars = [BaseChar(self.task, 0)]
        self.task.chars[0].is_current_char = True
        self.assertFalse(self.task.has_target())

        self.task.chars[0].target_box_short_combat_check = True
        self.assertTrue(self.task.has_target())
        self.assertTrue(BaseChar(self.task, 0).has_short_action())

    def test_lucilla_enables_target_box_short_combat_check_from_char_factory(self):
        class Box:
            def __init__(self, name):
                self.name = name

        class Match:
            def __init__(self, name):
                self.name = name
                self.confidence = 0.95

        class Task:
            char_config = {}

            def find_one(self, name, box=None, threshold=0.6):
                return Match(name) if name == Labels.char_lucilla else None

            def find_best_match_in_box(self, box, names, threshold=0.6):
                return Match(Labels.char_lucilla)

            def log_info(self, *args, **kwargs):
                pass

        lucilla = get_char_by_pos(Task(), Box('box_char_1'), 0, None)

        self.assertTrue(lucilla.target_box_short_combat_check)

    def test_enter_combat_loads_chars_before_target_check(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._abyss_force_combat_until = 0
        task._in_combat = False
        task.in_liberation = False
        task.chars = [None, None, None]
        task.config = {'Auto Target': True}
        task.target_enemy_error_notified = False
        task.find_one = lambda *args, **kwargs: False
        task.log_info = lambda *args, **kwargs: None
        order = []

        class Char:
            is_current_char = True

        def load_chars():
            order.append('load_chars')
            task.chars = [Char()]
            return True

        def has_target():
            order.append(('has_target', task.get_current_char() is not None))
            return True

        task.load_chars = load_chars
        task.has_target = has_target

        self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(order, ['load_chars', ('has_target', True)])

    def test_in_combat_retarget_with_health_bar_extends_timeout(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._abyss_force_combat_until = 0
        task._in_combat = True
        task.in_liberation = False
        task.scene = type('Scene', (), {'in_combat': lambda *args, **kwargs: None, 'set_in_combat': lambda *args, **kwargs: True})()
        task.check_f_break = lambda: None
        task.get_current_char = lambda: None
        task.on_combat_check = lambda: True
        task.has_target = lambda: False
        task.combat_end_condition = None
        task.check_health_bar = lambda: True
        task.target_enemy_time_out = 3

        calls = []
        task.target_enemy = lambda wait, time_out, check_health: calls.append((wait, time_out, check_health)) or True

        result = task.do_check_in_combat(False)
        self.assertTrue(result)
        self.assertEqual(calls, [(True, 30, True)])

    def test_in_combat_retarget_without_health_bar_uses_default_timeout(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._abyss_force_combat_until = 0
        task._in_combat = True
        task.in_liberation = False
        task.scene = type('Scene', (), {'in_combat': lambda *args, **kwargs: None, 'set_in_combat': lambda *args, **kwargs: True})()
        task.check_f_break = lambda: None
        task.get_current_char = lambda: None
        task.on_combat_check = lambda: True
        task.has_target = lambda: False
        task.combat_end_condition = None
        task.check_health_bar = lambda: False
        task.target_enemy_time_out = 3
        task.should_check_monthly_card = lambda: False
        task.reset_to_false = lambda reason: False

        calls = []
        task.target_enemy = lambda wait, time_out, check_health: calls.append((wait, time_out, check_health)) or False

        result = task.do_check_in_combat(False)
        self.assertFalse(result)
        self.assertEqual(calls, [(True, 3, False)])

    def test_target_enemy_breaks_early_when_health_bar_disappears(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.has_target = lambda: False
        task.middle_click = lambda **kwargs: None
        task.next_frame = lambda: time.sleep(0.01)
        task.combat_end_condition = None
        task.target_enemy_time_out = 30
        task.check_health_bar = lambda: False

        start = time.time()
        result = task.target_enemy(wait=True, time_out=30, check_health=True)
        elapsed = time.time() - start

        self.assertFalse(result)
        self.assertLess(elapsed, 10.0)

    def test_target_enemy_resumes_combat_when_health_bar_stays_visible(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._in_combat = True
        task.has_target = lambda: False
        clicks = []
        task.middle_click = lambda **kwargs: clicks.append(kwargs)
        task.next_frame = lambda: time.sleep(0.01)
        task.target_enemy_time_out = 30
        task.check_health_bar = lambda: True

        start = time.time()
        first = task.target_enemy(wait=True, time_out=30, check_health=True)
        elapsed_first = time.time() - start
        self.assertTrue(first)
        self.assertLess(elapsed_first, 10.0)

        clicks.clear()
        start = time.time()
        second = task.target_enemy(wait=True, time_out=30, check_health=True)
        elapsed_second = time.time() - start
        self.assertTrue(second)
        self.assertLess(elapsed_second, 2.0)
        self.assertEqual(len(clicks), 1)

    def test_target_enemy_stops_when_unlocked_health_budget_exhausted(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._in_combat = True
        task._unlocked_health_since = time.time() - 31
        task._last_unlocked_retarget = time.time() - 1
        task.has_target = lambda: False
        task.middle_click = lambda **kwargs: None
        task.next_frame = lambda: time.sleep(0.01)
        task.target_enemy_time_out = 30
        task.check_health_bar = lambda: True

        start = time.time()
        result = task.target_enemy(wait=True, time_out=30, check_health=True)
        elapsed = time.time() - start
        self.assertFalse(result)
        self.assertLess(elapsed, 2.0)

    def test_target_enemy_resumes_when_health_bar_appears_during_wave_retarget(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._in_combat = True
        task.has_target = lambda: False
        task.middle_click = lambda **kwargs: None
        task.next_frame = lambda: time.sleep(0.01)
        task.target_enemy_time_out = 5
        task.check_health_bar = lambda: True

        start = time.time()
        result = task.target_enemy(wait=True, time_out=5, check_health=False)
        elapsed = time.time() - start
        self.assertTrue(result)
        self.assertLess(elapsed, 4.0)

    def test_target_enemy_does_not_bypass_lock_before_entering_combat(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._in_combat = False
        task.has_target = lambda: False
        task.middle_click = lambda **kwargs: None
        task.next_frame = lambda: None
        task.target_enemy_time_out = 1.5
        task.check_health_bar = lambda: True

        result = task.target_enemy(wait=True, time_out=1.5, check_health=True)
        self.assertFalse(result)


class TestRetargetFrameOrder(unittest.TestCase):
    """重锁：必须先点击、等锁定生效、刷新帧，再判定，且不能经由月卡检查重入 in_combat。"""

    def _task(self, targets, click_result=True):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.is_browser = lambda: False
        task.check_health_bar = lambda: False
        remaining = list(targets)
        task.has_target = lambda: remaining.pop(0) if remaining else False
        order = []

        def middle_click(interval=-1, **kwargs):
            order.append(('click', interval))
            return click_result

        ex = MagicMock()
        ex.sleep = lambda seconds: order.append(('sleep', seconds))
        task._executor = ex
        task.middle_click = middle_click
        task.next_frame = lambda: order.append('next_frame')
        return task, order

    def test_judges_on_a_fresh_frame_after_the_click(self):
        task, order = self._task([False, True])

        self.assertTrue(task.target_enemy(wait=True, time_out=1))
        self.assertEqual(order, [('click', 0.45), ('sleep', 0.2), 'next_frame'])

    def test_skips_the_settle_when_the_click_is_throttled(self):
        task, order = self._task([False, True], click_result=False)

        self.assertTrue(task.target_enemy(wait=True, time_out=1))
        self.assertEqual(order, [('click', 0.45), 'next_frame'])

    def test_browser_keeps_the_stream_interval_with_shorter_settle(self):
        task, order = self._task([False, True])
        task.is_browser = lambda: True

        self.assertTrue(task.target_enemy(wait=True, time_out=1))
        self.assertEqual(order, [('click', 0.8), ('sleep', 0.4), 'next_frame'])

    def test_retarget_does_not_recurse_during_monthly_card_window(self):
        from src.scene.WWScene import WWScene

        task = AutoCombatTask.__new__(AutoCombatTask)
        task._in_combat = True
        task._abyss_force_combat_until = 0
        task.in_liberation = False
        task.in_sleep_check = False
        task.target_enemy_time_out = 3
        task.combat_end_condition = None
        task.scene = WWScene()
        task.last_click_time = 0
        ex = MagicMock()
        ex.reset_scene = lambda check_enabled=True: task.scene.reset()
        ex.sleep = lambda t: None
        ex.interaction = MagicMock()
        task._executor = ex
        task.width_of_screen = lambda x: int(1920 * x)
        task.height_of_screen = lambda y: int(1080 * y)
        task.is_browser = lambda: False
        task.check_f_break = lambda: None
        task.get_current_char = lambda: None
        task.on_combat_check = lambda: True
        task.has_target = lambda: False
        task.check_health_bar = lambda: False
        task.in_team_and_world = lambda: False
        task.handle_monthly_card = MagicMock(return_value=True)
        task.reset_to_false = lambda reason='': False

        now = [1000.0]
        task.next_monthly_card_start = 990.0
        depth = [0]
        max_depth = [0]
        orig_target_enemy = task.target_enemy

        def wrapped_target_enemy(*args, **kwargs):
            depth[0] += 1
            max_depth[0] = max(max_depth[0], depth[0])
            try:
                return orig_target_enemy(*args, **kwargs)
            finally:
                depth[0] -= 1

        task.target_enemy = wrapped_target_enemy
        task.next_frame = lambda: now.__setitem__(0, now[0] + 0.5)

        with patch('time.time', side_effect=lambda: now[0]):
            self.assertTrue(task.in_combat())

        self.assertEqual(max_depth[0], 1)
        task.handle_monthly_card.assert_called_once()
        self.assertAlmostEqual(now[0] - 1000.0, 3.0)


    def test_no_duplicate_template_categories(self):
        from collections import defaultdict
        from pathlib import Path
        import re
        from Mon.feature.FeatureSet import read_feature_crops

        pat = re.compile(r'^(.+?)_(\d+)x(\d+)_(\d+)_(\d+)\.png$')
        by_cat = defaultdict(list)
        templates_dir = Path('assets/templates')
        for p in sorted(templates_dir.glob('*.png')):
            m = pat.match(p.name)
            if m:
                by_cat[m.group(1)].append(p.name)
        dups = {k: v for k, v in by_cat.items() if len(v) > 1}
        self.assertEqual(dups, {}, f'Duplicate template categories found: {dups}')
        features, boxes, _, _, _ = read_feature_crops(
            str(templates_dir), width=1920, height=1080, adjust=True
        )
        self.assertIn('has_target_cloud', features)
        self.assertIn('no_target_cloud', features)

    def test_cloud_has_health_bar_allows_shortened_bar_in_combat(self):
        from types import SimpleNamespace
        from src.combat.CombatCheck import CombatCheck, enemy_health_color_red
        from Mon.feature.Box import Box

        checker = CombatCheck.__new__(CombatCheck)
        checker._executor = SimpleNamespace(
            frame=object(),
            method=SimpleNamespace(width=1920, height=1080),
            device_manager=SimpleNamespace(supported_ratio=None),
        )
        checker.is_browser = lambda: True
        checker.height_of_screen = lambda ratio: 10
        checker.width_of_screen = lambda ratio: 12
        checker.draw_boxes = lambda *args, **kwargs: None

        def _fake_find(bars):
            return lambda frame, color, *args, **kwargs: bars if color is enemy_health_color_red else []

        # Low-HP enemy red bar: width=22, height=10 (ratio 2.2)
        short_bar = [Box(0, 0, 22, 10)]
        with patch('src.combat.CombatCheck.find_color_rectangles', side_effect=_fake_find(short_bar)):
            checker._in_combat = True
            self.assertTrue(checker.has_health_bar())
            checker._in_combat = False
            self.assertFalse(checker.has_health_bar())

        # Square-ish red particle: width=15, height=10 (ratio 1.5)
        blob = [Box(0, 0, 15, 10)]
        with patch('src.combat.CombatCheck.find_color_rectangles', side_effect=_fake_find(blob)):
            checker._in_combat = True
            self.assertFalse(checker.has_health_bar())


if __name__ == '__main__':
    unittest.main()

