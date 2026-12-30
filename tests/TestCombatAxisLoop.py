# -*- coding: utf-8 -*-
"""排轴模式接进 BaseCombatTask 后的接线回归。

只验证"接线"：开关命不命中、循环会不会打、会不会切人、脱战会不会收手、异常会不会回退。
出招节奏、驻场时长这些属于引擎语义，在 tests/TestCombatAxis.py 里已经按 WWBS 语义逐条测过。
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get('APP_WORK', str(ROOT)))
if str(WORK) not in sys.path:
    sys.path.insert(0, str(WORK))

from src.task.BaseCombatTask import BaseCombatTask  # noqa: E402
from src.task import CombatAxis as axis  # noqa: E402
from src.combat import axis_settings  # noqa: E402


def make_task(combat_seconds=3.0, switch_ok=True, fail_on=None):
    task = BaseCombatTask.__new__(BaseCombatTask)
    task.now = 0.0
    task.keys = []
    task.switches = []
    task.mouse_state = []
    task.sleep_calls = []
    task.slot_now = 0

    def sleep(seconds):
        task.sleep_calls.append(round(float(seconds), 3))
        task.now += float(seconds)
        if fail_on == 'sleep':
            raise RuntimeError('boom')

    def in_combat():
        return task.now < combat_seconds

    def send_key(key, down_time=0.01, after_sleep=0, **kwargs):
        task.keys.append(key)
        if fail_on == 'key':
            raise RuntimeError('boom')

    task.sleep = sleep
    task.in_combat = in_combat
    task.send_key = send_key
    task.log_info = lambda *a, **k: None
    task.click = lambda *a, **k: task.keys.append('click')
    task.mouse_down = lambda *a, **k: task.mouse_state.append('down')
    task.mouse_up = lambda *a, **k: task.mouse_state.append('up')
    task.next_frame = lambda *a, **k: None
    task.find_one = lambda *a, **k: False
    task.is_adb = lambda: False
    task.in_team = lambda: (True, task.slot_now, None)
    task.get_resonance_key = lambda: 'e'
    task.get_liberation_key = lambda: 'r'
    task.get_echo_key = lambda: 'q'

    def select_slot(slot):
        task.switches.append(slot)
        if not switch_ok:
            return False
        task.slot_now = slot - 1
        return True

    task._axis_select_slot = select_slot
    return task


def fake_axis(monkeypatch_store=None):
    """把设置层换成内存里的固定轴，避免读用户 disk 上的 combat_axis.json。"""
    store = monkeypatch_store or axis.default_store()
    return store


class AxisLoopTest(unittest.TestCase):
    def setUp(self):
        self._orig = (axis_settings.mode_for_task, axis_settings.load_axis_store)
        store = fake_axis()
        axis_settings.mode_for_task = lambda task: 'combat_4c'
        axis_settings.load_axis_store = lambda: store
        # 假时钟：driver 的时间跟着 task.now 走，测试才能几毫秒跑完几十秒的轴
        from src.combat import axis_driver
        self._orig_now = axis_driver.AxisDriver.now
        axis_driver.AxisDriver.now = lambda driver: driver.task.now

    def tearDown(self):
        axis_settings.mode_for_task, axis_settings.load_axis_store = self._orig
        from src.combat import axis_driver
        axis_driver.AxisDriver.now = self._orig_now

    def test_switch_off_returns_false_and_keeps_legacy_path(self):
        task = make_task()
        self.assertFalse(task.combat_axis_enabled())

    def test_switch_on_reads_config(self):
        task = make_task()
        orig = axis_settings.axis_enabled
        axis_settings.axis_enabled = lambda: True
        try:
            self.assertTrue(task.combat_axis_enabled())
        finally:
            axis_settings.axis_enabled = orig

    def test_loop_runs_until_out_of_combat_and_releases(self):
        task = make_task(combat_seconds=3.0)
        self.assertTrue(task._combat_loop_axis())
        self.assertGreaterEqual(len(task.keys), 5, '三秒里应该打出好几下')
        self.assertIn('e', task.keys, '技能键必须按出来')
        self.assertNotEqual(task.mouse_state[-1:], ['down'], '退出时必须抬手，别把长按留在游戏里')
        self.assertGreaterEqual(task.now, 3.0)

    def test_loop_switches_slot_per_axis(self):
        task = make_task(combat_seconds=30.0)
        task._combat_loop_axis()
        self.assertTrue(task.switches, '驻场到点必须切人')
        self.assertNotIn(1, [1 for i in range(1, len(task.switches)) if task.switches[i] == task.switches[i - 1]],
                         f'同一个位子不该连着切两次: {task.switches}')
        self.assertEqual(sorted(set(task.switches)), [1, 2, 3], '默认轴会轮完三个位子')

    def test_start_slot_from_field_char_needs_no_switch(self):
        task = make_task(combat_seconds=2.0)
        task._combat_loop_axis()
        self.assertEqual(task.switches, [], '开场已经站在一号位，不该先花一次切人')
        self.assertIn('e', task.keys, '一号位第一件事就是铺技能')

    def test_heavy_attack_holds_and_releases(self):
        task = make_task(combat_seconds=30.0)
        task._combat_loop_axis()
        self.assertIn('down', task.mouse_state, '一号位轴里有重击')
        self.assertEqual(task.mouse_state[-1], 'up', '长按必须收尾抬手')

    def test_failed_switch_skips_slot_without_spamming(self):
        task = make_task(combat_seconds=30.0, switch_ok=False)
        before = len(task.keys)
        task._combat_loop_axis()
        self.assertTrue(task.switches, '切人还是要试一次')
        # 跳过本角色：仍然打普攻维持节奏，但不能出现"每帧都在按技能"的轰炸
        self.assertLess(len(task.keys) - before, 600)

    def test_exception_propagates_to_legacy_fallback(self):
        task = make_task(combat_seconds=1.0, fail_on='key')
        with self.assertRaises(RuntimeError):
            task._combat_loop_axis()
        self.assertNotEqual(task.mouse_state[-1:], ['down'], '异常时 finally 也应抬手')

    def test_default_store_has_four_c_mode(self):
        store = axis.default_store()
        self.assertIn('云·4C 默认轴', [preset['name'] for preset in store['presets']])


if __name__ == '__main__':
    unittest.main()
