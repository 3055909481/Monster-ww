"""行为拟人化层与会话编排层的单元测试。

不依赖 ok 框架 / 不连接游戏 / 不做真实 Windows 输入。
通过替身类验证包装逻辑，通过统计断言验证拟人化分布特征。
"""

import statistics
import threading
import time
import unittest
from unittest.mock import patch

from src.anti.humanize import (
    CoordinateConfig,
    DelayConfig,
    HumanizeConfig,
    Humanizer,
    KeyConfig,
    SessionConfig,
    TrajectoryConfig,
    get_humanizer,
    install_humanizer,
    uninstall_humanizer,
)
from src.anti.session import SessionPacer, get_pacer, install_pacer


class FakeTask:
    """模拟 BaseWWTask 的点击/按键接口。"""

    def __init__(self):
        self.calls = []

    def click(self, x=-1, y=-1, move_back=False, name=None, interval=-1,
              move=False, down_time=0.01, after_sleep=0, key="left"):
        result = {
            "x": x, "y": y, "move": move, "down_time": down_time,
            "after_sleep": after_sleep, "key": key,
        }
        self.calls.append(result)
        return result

    def send_key(self, key, after_sleep=0, duration=None):
        result = {"key": key, "after_sleep": after_sleep, "duration": duration}
        self.calls.append(result)
        return result


class TestHumanizeConfig(unittest.TestCase):

    def test_from_dict_maps_nested_fields(self):
        cfg = HumanizeConfig.from_dict({
            "enabled": False,
            "delay": {"jitter_ratio": 0.5, "reaction_min_ms": 10},
            "coordinate": {"sigma_px": 1.5},
            "key": {"min_down_time": 0.01},
            "trajectory": {"steps": 3},
            "session": {"startup_jitter_max_s": 5},
        })
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.delay.jitter_ratio, 0.5)
        self.assertEqual(cfg.delay.reaction_min_ms, 10)
        self.assertEqual(cfg.coordinate.sigma_px, 1.5)
        self.assertEqual(cfg.key.min_down_time, 0.01)
        self.assertEqual(cfg.trajectory.steps, 3)
        self.assertEqual(cfg.session.startup_jitter_max_s, 5)

    def test_from_dict_ignores_unknown_keys(self):
        cfg = HumanizeConfig.from_dict({
            "delay": {"unknown_field": 123, "jitter_ratio": 0.2},
            "totally_unknown": "ignored",
        })
        self.assertEqual(cfg.delay.jitter_ratio, 0.2)
        self.assertFalse(hasattr(cfg.delay, "unknown_field"))

    def test_from_dict_handles_none_and_wrong_types(self):
        cfg = HumanizeConfig.from_dict(None)
        self.assertTrue(cfg.enabled)
        cfg2 = HumanizeConfig.from_dict({"delay": "not a dict"})
        self.assertEqual(cfg2.delay.jitter_ratio, DelayConfig().jitter_ratio)

    def test_default_config_is_valid(self):
        cfg = HumanizeConfig()
        self.assertTrue(cfg.enabled)
        self.assertGreater(cfg.delay.jitter_ratio, 0)
        self.assertLess(cfg.coordinate.max_px, 10)


class TestHumanizerDelay(unittest.TestCase):

    def test_disabled_returns_original(self):
        h = Humanizer(HumanizeConfig(enabled=False))
        self.assertEqual(h.delay(1.0), 1.0)
        h2 = Humanizer(HumanizeConfig(delay=DelayConfig(enabled=False)))
        self.assertEqual(h2.delay(0.75), 0.75)

    def test_delay_has_variance(self):
        h = Humanizer(HumanizeConfig(seed=42))
        samples = [h.delay(1.0) for _ in range(1000)]
        self.assertGreater(statistics.pstdev(samples), 0.05)
        self.assertGreater(statistics.mean(samples), 1.0)

    def test_delay_respects_max_total(self):
        cfg = HumanizeConfig(seed=1, delay=DelayConfig(max_total_seconds=2.0))
        h = Humanizer(cfg)
        for base in (5.0, 100.0):
            self.assertLessEqual(h.delay(base), 2.0)

    def test_delay_never_negative(self):
        h = Humanizer(HumanizeConfig(seed=7))
        for _ in range(200):
            self.assertGreaterEqual(h.delay(0.0), 0.0)
            self.assertGreaterEqual(h.delay(-1.0), 0.0)

    def test_delay_handles_invalid_input(self):
        h = Humanizer(HumanizeConfig(seed=8))
        self.assertIsInstance(h.delay(None), float)
        self.assertIsInstance(h.delay("bad"), float)


class TestHumanizerCoordinate(unittest.TestCase):

    def test_disabled_keeps_exact(self):
        h = Humanizer(HumanizeConfig(enabled=False))
        self.assertEqual(h.coordinate(100, 200), (100, 200))

    def test_jitter_within_cap(self):
        cfg = HumanizeConfig(seed=11, coordinate=CoordinateConfig(sigma_px=3.0, max_px=6))
        h = Humanizer(cfg)
        for _ in range(2000):
            x, y = h.coordinate(500, 400)
            self.assertLessEqual(abs(x - 500), 6)
            self.assertLessEqual(abs(y - 400), 6)

    def test_jitter_has_variance(self):
        h = Humanizer(HumanizeConfig(seed=12))
        xs = [h.coordinate(500, 400)[0] for _ in range(1000)]
        self.assertGreater(statistics.pstdev(xs), 0.5)

    def test_center_click_not_jittered_by_default(self):
        h = Humanizer(HumanizeConfig(seed=13))
        self.assertEqual(h.coordinate(640, 360, is_center=True), (640, 360))

    def test_center_click_jitter_when_enabled(self):
        cfg = HumanizeConfig(seed=14, coordinate=CoordinateConfig(center_click_jitter=True, max_px=4))
        h = Humanizer(cfg)
        seen = {h.coordinate(640, 360, is_center=True) for _ in range(100)}
        self.assertGreater(len(seen), 1)

    def test_zero_sigma_no_jitter(self):
        cfg = HumanizeConfig(seed=15, coordinate=CoordinateConfig(sigma_px=0))
        h = Humanizer(cfg)
        self.assertEqual(h.coordinate(1, 2), (1, 2))


class TestHumanizerKey(unittest.TestCase):

    def test_down_time_range(self):
        cfg = HumanizeConfig(seed=21, key=KeyConfig(min_down_time=0.03, max_down_time=0.3))
        h = Humanizer(cfg)
        samples = [h.down_time(0.2) for _ in range(1000)]
        self.assertTrue(all(0.03 <= s <= 0.3 for s in samples))

    def test_down_time_disabled(self):
        h = Humanizer(HumanizeConfig(enabled=False))
        self.assertEqual(h.down_time(0.2), 0.2)

    def test_down_time_invalid_input(self):
        h = Humanizer(HumanizeConfig(seed=22))
        self.assertIsInstance(h.down_time(None), float)
        self.assertIsInstance(h.down_time("x"), float)

    def test_key_hold_none_passthrough(self):
        h = Humanizer(HumanizeConfig(seed=23))
        self.assertIsNone(h.key_hold(None))

    def test_key_hold_applies_jitter(self):
        h = Humanizer(HumanizeConfig(seed=24))
        values = {h.key_hold(0.1) for _ in range(50)}
        self.assertGreater(len(values), 1)


class TestHumanizerTrajectory(unittest.TestCase):

    def test_trajectory_calls_setter_for_each_step(self):
        cfg = HumanizeConfig(seed=31, trajectory=TrajectoryConfig(
            enabled=True, steps=5, step_min_ms=0, step_max_ms=0,
            overshoot_prob=0.0,
        ))
        h = Humanizer(cfg)
        points = []
        h.trajectory(0, 0, 100, 100, lambda x, y: points.append((x, y)))
        self.assertEqual(len(points), 5)
        self.assertEqual(points[-1], (100, 100))

    def test_trajectory_disabled_does_nothing(self):
        h = Humanizer(HumanizeConfig(seed=32, trajectory=TrajectoryConfig(enabled=False)))
        points = []
        h.trajectory(0, 0, 10, 10, lambda x, y: points.append((x, y)))
        self.assertEqual(points, [])

    def test_trajectory_is_curved(self):
        cfg = HumanizeConfig(seed=33, trajectory=TrajectoryConfig(
            enabled=True, steps=6, step_min_ms=0, step_max_ms=0,
            curve_bias_px=20, overshoot_prob=0.0,
        ))
        h = Humanizer(cfg)
        points = []
        h.trajectory(0, 0, 100, 100, lambda x, y: points.append((x, y)))
        mid = points[2]
        self.assertNotEqual(mid[0], mid[1], "贝塞尔控制点偏移应产生非直线轨迹")


class TestHumanizerSession(unittest.TestCase):

    def test_startup_delay_range(self):
        cfg = HumanizeConfig(seed=41, session=SessionConfig(
            enabled=True, startup_jitter_min_s=2, startup_jitter_max_s=5,
        ))
        h = Humanizer(cfg)
        samples = [h.startup_delay() for _ in range(500)]
        self.assertTrue(all(2 <= s <= 5 for s in samples))

    def test_startup_delay_disabled(self):
        h = Humanizer(HumanizeConfig(session=SessionConfig(enabled=False)))
        self.assertEqual(h.startup_delay(), 0.0)

    def test_task_gap_range_and_long_break(self):
        cfg = HumanizeConfig(seed=42, session=SessionConfig(
            enabled=True, task_gap_min_s=0.5, task_gap_max_s=1.5,
            long_break_prob=1.0, long_break_min_s=3.0, long_break_max_s=4.0,
        ))
        h = Humanizer(cfg)
        samples = [h.task_gap() for _ in range(100)]
        self.assertTrue(all(3.5 <= s <= 5.5 for s in samples))

    def test_need_rest_boundary(self):
        cfg = HumanizeConfig(seed=43, session=SessionConfig(
            enabled=True, max_continuous_minutes=0,
        ))
        h = Humanizer(cfg)
        self.assertTrue(h.need_rest())

    def test_need_rest_disabled(self):
        h = Humanizer(HumanizeConfig(session=SessionConfig(enabled=False)))
        self.assertFalse(h.need_rest())

    def test_rest_seconds_range(self):
        cfg = HumanizeConfig(seed=44, session=SessionConfig(
            enabled=True, rest_minutes=(1, 2),
        ))
        h = Humanizer(cfg)
        samples = [h.rest_seconds() for _ in range(200)]
        self.assertTrue(all(60 <= s <= 120 for s in samples))


class TestInstallHumanizer(unittest.TestCase):

    def setUp(self):
        # 清理可能存在的全局状态
        uninstall_humanizer(FakeTask)

    def tearDown(self):
        uninstall_humanizer(FakeTask)

    def test_install_modifies_click(self):
        cfg = HumanizeConfig(seed=51, coordinate=CoordinateConfig(max_px=5))
        install_humanizer(cfg, task_cls=FakeTask)
        result = FakeTask().click(500, 300, after_sleep=1.0, down_time=0.2)
        self.assertNotEqual((result["x"], result["y"]), (500, 300))
        self.assertNotEqual(result["after_sleep"], 1.0)
        self.assertNotEqual(result["down_time"], 0.2)

    def test_install_modifies_send_key(self):
        install_humanizer(HumanizeConfig(seed=52), task_cls=FakeTask)
        result = FakeTask().send_key("w", after_sleep=0.5, duration=0.1)
        self.assertNotEqual(result["after_sleep"], 0.5)
        self.assertNotEqual(result["duration"], 0.1)

    def test_install_is_idempotent(self):
        first = install_humanizer(HumanizeConfig(seed=53), task_cls=FakeTask)
        wrapped = FakeTask.click
        second = install_humanizer(HumanizeConfig(seed=54), task_cls=FakeTask)
        self.assertIs(first, second)
        self.assertIs(FakeTask.click, wrapped)

    def test_uninstall_restores_original(self):
        original = FakeTask.click
        install_humanizer(HumanizeConfig(seed=55), task_cls=FakeTask)
        self.assertIsNot(FakeTask.click, original)
        uninstall_humanizer(FakeTask)
        self.assertIs(FakeTask.click, original)

    def test_disabled_config_passthrough(self):
        install_humanizer(HumanizeConfig(enabled=False, seed=56), task_cls=FakeTask)
        result = FakeTask().click(500, 300, after_sleep=1.0, down_time=0.2)
        self.assertEqual((result["x"], result["y"]), (500, 300))
        self.assertEqual(result["after_sleep"], 1.0)

    def test_trajectory_only_when_move_requested(self):
        cfg = HumanizeConfig(seed=57, trajectory=TrajectoryConfig(
            enabled=True, steps=3, step_min_ms=0, step_max_ms=0,
        ))
        h = install_humanizer(cfg, task_cls=FakeTask)
        with patch.object(h, "trajectory") as traj, \
             patch("src.anti.humanize._cursor_pos", return_value=(0, 0)), \
             patch("src.anti.humanize._cursor_setter"):
            FakeTask().click(100, 100, move=False)
            traj.assert_not_called()
            FakeTask().click(200, 200, move=True)
            traj.assert_called_once()

    def test_global_humanizer_accessible(self):
        h = install_humanizer(HumanizeConfig(seed=58), task_cls=FakeTask)
        self.assertIs(get_humanizer(), h)


class TestSessionPacer(unittest.TestCase):

    def setUp(self):
        install_humanizer(HumanizeConfig(seed=61), task_cls=FakeTask)
        self.h = get_humanizer()

    def tearDown(self):
        uninstall_humanizer(FakeTask)
        get_pacer()  # 不重置全局单例，避免影响其他测试

    def test_pacer_shares_humanizer(self):
        pacer = install_pacer()
        self.assertIs(pacer._h, self.h)

    def test_stop_event_interrupts_wait(self):
        pacer = SessionPacer(humanizer=self.h)
        event = threading.Event()
        pacer.set_stop_event(event)
        start = time.monotonic()
        event.set()
        completed = pacer._interruptible_sleep(10.0)
        elapsed = time.monotonic() - start
        self.assertFalse(completed)
        self.assertLess(elapsed, 1.0)

    def test_interruptible_sleep_completes(self):
        pacer = SessionPacer(humanizer=self.h)
        self.assertTrue(pacer._interruptible_sleep(0.01))

    def test_before_start_zero_delay(self):
        cfg = HumanizeConfig(seed=62, session=SessionConfig(
            enabled=True, startup_jitter_min_s=0, startup_jitter_max_s=0,
        ))
        pacer = SessionPacer(humanizer=Humanizer(cfg))
        self.assertEqual(pacer.before_start(), 0.0)

    def test_between_accounts_uses_task_gap(self):
        pacer = SessionPacer(humanizer=self.h)
        with patch.object(pacer._h, "task_gap", return_value=0.01) as gap:
            result = pacer.between_accounts()
            gap.assert_called_once()
            self.assertGreaterEqual(result, 0.0)

    def test_checkpoint_triggers_rest(self):
        cfg = HumanizeConfig(seed=63, session=SessionConfig(
            enabled=True, max_continuous_minutes=0, rest_minutes=(0, 0),
        ))
        pacer = SessionPacer(humanizer=Humanizer(cfg))
        self.assertTrue(pacer.checkpoint())

    def test_checkpoint_respects_stop(self):
        pacer = SessionPacer(humanizer=self.h)
        event = threading.Event()
        event.set()
        pacer.set_stop_event(event)
        self.assertFalse(pacer.checkpoint())

    def test_reset_session(self):
        pacer = SessionPacer(humanizer=self.h)
        pacer._last_checkpoint = 0.0
        pacer.reset_session()
        self.assertGreater(pacer._last_checkpoint, 0.0)

    def test_get_pacer_returns_singleton(self):
        p1 = get_pacer()
        p2 = get_pacer()
        self.assertIs(p1, p2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
