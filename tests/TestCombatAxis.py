"""战斗排轴引擎单测（src/task/CombatAxis.py）。

覆盖（对应 WWBS 排轴的执行语义）：
1. 默认轴的配置校验、默认值、坏配置拒绝；
2. 有序通过：每个非周期模块每次驻场只跑一次；
3. 周期施放：技能/大招/声骸按 interval 在一次驻场内重复，未到点不重复；
4. 驻场到点：有显式 switch_N 就走它，没有就按 slot_order 轮转；
5. 切人确认成功后才重计驻场（切人耗时不吃驻场预算）；
6. 切人确认失败：跳过本轮并推进到下一个角色位，不原地空转、不假装上岗；
7. 计数普攻整批预留时间，不因驻场快到点被截断；
8. 待机普攻每 N 下穿插一次长击；施放后的稳定窗内不插普攻；
9. 复核耗时用 delay_visit 冻结时间轴；
10. 默认轴跑 60 秒预演，三列都轮到且动作种类齐全。
"""
import importlib.util
import os
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_AXIS_PATH = _HERE.parent / 'src' / 'task' / 'CombatAxis.py'


def _load_axis():
    spec = importlib.util.spec_from_file_location('okww_combat_axis', _AXIS_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules['okww_combat_axis'] = module
    spec.loader.exec_module(module)
    return module


axis = _load_axis()


class FakeDriver:
    """记录动作序列的假 driver，用来验证调度而不是真的按键。"""

    def __init__(self, switch_ok=True):
        self.t = 0.0
        self.switch_ok = switch_ok
        self.slot = 1
        self.log = []
        self.switch_calls = []

    def now(self):
        return self.t

    def in_combat(self):
        return True

    def current_slot(self):
        return self.slot

    def select_slot(self, slot):
        self.switch_calls.append((self.t, slot))
        if self.switch_ok:
            self.slot = slot
            return True
        return False

    def left_click(self):
        self.log.append((self.t, 'click'))

    def hold_left(self, ms):
        self.log.append((self.t, 'hold'))

    def skill(self):
        self.log.append((self.t, 'skill'))

    def ultimate(self):
        self.log.append((self.t, 'ultimate'))

    def echo(self):
        self.log.append((self.t, 'echo'))

    def jump(self):
        self.log.append((self.t, 'jump'))

    def dodge(self):
        self.log.append((self.t, 'dodge'))

    def approach(self, seconds):
        self.log.append((self.t, 'approach'))

    def execute(self):
        self.log.append((self.t, 'execute'))

    def sleep(self, seconds):
        self.t += seconds

    def kinds(self):
        return [k for _, k in self.log]


def _mod(kind, slot=1, value=None, interval=None, mid=None):
    module = axis.new_module(kind, slot, value=value, interval=interval)
    if mid:
        module['id'] = mid
    return module


class TestAxisStore(unittest.TestCase):
    def test_default_store_is_valid_and_covers_all_slots(self):
        store = axis.validate_store(axis.default_store())
        preset = store['presets'][0]
        self.assertEqual(store['active'], 'default')
        self.assertEqual(preset['slot_order'], [3, 2, 1])
        for slot in (1, 2, 3):
            self.assertTrue([m for m in preset['modules'] if m['slot'] == slot])
        kinds = {m['kind'] for m in preset['modules']}
        for kind in ('skill', 'ultimate', 'echo', 'execute', 'idle_attack', 'switch_1', 'switch_2'):
            self.assertIn(kind, kinds)
        # 每个角色位最多一个 idle_attack
        for slot in (1, 2, 3):
            self.assertLessEqual(
                sum(m['kind'] == 'idle_attack' and m['slot'] == slot for m in preset['modules']), 1)

    def test_reject_bad_configs(self):
        cases = []
        bad_kind = axis.default_store()
        bad_kind['presets'][0]['modules'][0]['kind'] = 'nope'
        cases.append(bad_kind)

        bad_time = axis.default_store()
        bad_time['presets'][0]['slot_times'] = {'1': 999, '2': 6, '3': 8}
        cases.append(bad_time)

        bad_order = axis.default_store()
        bad_order['presets'][0]['slot_order'] = [1, 2, 2]
        cases.append(bad_order)

        dup_id = axis.default_store()
        dup_id['presets'][0]['modules'][1]['id'] = dup_id['presets'][0]['modules'][0]['id']
        cases.append(dup_id)

        empty = axis.default_store()
        empty['presets'][0]['modules'] = []
        cases.append(empty)

        for case in cases:
            with self.assertRaises(ValueError):
                axis.validate_store(case)

    def test_load_store_falls_back_to_default_on_broken_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'combat_axis.json'
            path.write_text('{not json', encoding='utf-8')
            store = axis.load_store(path)
            self.assertEqual(store['active'], 'default')

    def test_save_store_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config' / 'combat_axis.json'
            axis.save_store(path, axis.default_store())
            again = axis.load_store(path)
            self.assertEqual(again['presets'][0]['name'], '云·4C 默认轴')
            self.assertEqual(again['presets'][0]['slot_times'], {'1': 12.0, '2': 6.0, '3': 8.0})


class TestRotationClock(unittest.TestCase):
    def _clock(self, modules, started=0.0, times=None, order=(1, 2, 3), attack_interval=0.2):
        return axis.RotationClock(modules, started, attack_interval,
                                  times or {'1': 5, '2': 5, '3': 5}, list(order))

    def test_ordered_pass_runs_finite_modules_once(self):
        modules = [
            _mod('skill', 1, interval=5, mid='s1'),
            _mod('execute', 1, mid='e1'),
            _mod('attack_count', 1, value=2, mid='a1'),
        ]
        clock = self._clock(modules, times={'1': 3, '2': 3, '3': 3})
        seen = []
        now = 0.0
        for _ in range(400):
            action = clock.next_action(now)
            if action:
                if action['kind'] == 'select_slot':
                    clock.start_visit(now, after_switch=True)
                else:
                    seen.append((action['kind'], action['module']['id']))
                    clock.finish_module_action(action['module'], now)
            now += 0.05
            if now > 2.5:
                break
        kinds = [k for k, _ in seen]
        self.assertEqual(kinds.count('execute'), 1)      # 有限动作只跑一次
        self.assertEqual(kinds.count('left_click'), 2)   # attack_count 2 次
        self.assertGreaterEqual(kinds.count('skill'), 1)

    def test_periodic_cast_respects_interval(self):
        modules = [_mod('skill', 1, interval=2, mid='s1')]
        clock = self._clock(modules, times={'1': 6, '2': 6, '3': 6})
        times = []
        now = 0.0
        for _ in range(400):
            action = clock.next_action(now)
            if action:
                if action['kind'] == 'select_slot':
                    clock.start_visit(now, after_switch=True)
                elif action['kind'] == 'skill':
                    times.append(now)
                    clock.finish_module_action(action['module'], now)
            now += 0.05
            if now > 5.5:
                break
        self.assertGreaterEqual(len(times), 3)
        for earlier, later in zip(times, times[1:]):
            self.assertGreaterEqual(later - earlier, 1.9)

    def test_explicit_switch_wins_over_auto_rotation(self):
        modules = [_mod('attack_seconds', 1, value=0.5, mid='a1'), _mod('switch_3', 1, mid='sw3'),
                   _mod('skill', 3, interval=5, mid='s3')]
        clock = self._clock(modules, times={'1': 1, '2': 5, '3': 5}, order=(1, 2, 3))
        now = 0.0
        clock.start_visit(0.0)
        clock.cursor = 1  # 跳过 select 分支之外的干扰，直接看 deadline 行为
        clock.needs_select = False
        found = None
        for _ in range(200):
            action = clock.next_action(now)
            if action and action['kind'] == 'switch_3':
                found = action
                break
            now += 0.05
        self.assertIsNotNone(found, '驻场到点时应执行本列写明的 switch_3')

    def test_auto_rotation_follows_slot_order_without_switch_module(self):
        modules = [_mod('skill', 1, interval=5, mid='s1'), _mod('skill', 2, interval=5, mid='s2')]
        clock = self._clock(modules, times={'1': 0.5, '2': 0.5, '3': 5}, order=(2, 1, 3))
        self.assertEqual(clock.slot, 2)  # order 首位有模块的角色
        now = 0.0
        for _ in range(60):
            clock.next_action(now)
            now += 0.05
        self.assertIn(clock.slot, (1, 2))
        self.assertNotEqual(clock.slot, 3)

    def test_start_visit_after_switch_restarts_budget(self):
        modules = [_mod('skill', 1, interval=5, mid='s1')]
        clock = self._clock(modules, started=0.0, times={'1': 8, '2': 8, '3': 8})
        clock.switch_to(2, 10.0)
        # 切人瞬间不开始计时，确认上场后（这里模拟 2.5 秒切人耗时）才从确认时刻重计
        clock.start_visit(12.5, after_switch=True)
        self.assertAlmostEqual(clock.visit_deadline, 12.5 + 8.0, places=3)

    def test_counted_attack_batch_reserves_time(self):
        modules = [_mod('attack_count', 1, value=6, mid='a1')]
        clock = self._clock(modules, times={'1': 0.6, '2': 5, '3': 5})
        clock.needs_select = False
        base_deadline = clock.visit_deadline
        now = 0.0
        actions = 0
        first_batch = 0
        while now < 1.4:
            action = clock.next_action(now)
            if action and action['kind'] == 'left_click':
                actions += 1
                if now <= 1.4:
                    first_batch += 1
                clock.finish_module_action(action['module'], now)
            now += 0.05
        self.assertEqual(first_batch, 6, '整批 6 次普攻不能被 0.6 秒驻场截断')
        self.assertGreater(clock.visit_deadline, base_deadline + 0.5, '批次时间应被预留')
        self.assertLessEqual(actions, 12)

    def test_delay_visit_freezes_timeline(self):
        modules = [_mod('attack_seconds', 1, value=4, mid='a1')]
        clock = self._clock(modules, times={'1': 4, '2': 4, '3': 4})
        before = clock.visit_deadline
        clock.delay_visit(2.0)
        self.assertAlmostEqual(clock.visit_deadline, before + 2.0, places=3)

    def test_heavy_every_n_idle_clicks(self):
        modules = [_mod('idle_attack', 1, value=3, mid='i1')]
        clock = self._clock(modules, times={'1': 5, '2': 5, '3': 5})
        clock.needs_select = False
        clock.cursor = 1
        clock.in_ordered_pass = False
        now = 0.0
        kinds = []
        for _ in range(200):
            action = clock.next_action(now)
            if action:
                kinds.append(action['kind'])
            now += 0.05
            if len(kinds) >= 8:
                break
        self.assertEqual(kinds[:4], ['left_click', 'left_click', 'left_click', 'hold_left'])

    def test_cast_settle_window_blocks_idle_click(self):
        modules = [_mod('skill', 1, interval=10, mid='s1'), _mod('idle_attack', 1, value=20, mid='i1')]
        clock = self._clock(modules, times={'1': 5, '2': 5, '3': 5})
        clock.needs_select = False
        now = 0.0
        clock.defer_cast_followup(now, 0.5)
        self.assertIsNone(clock.next_action(now + 0.1))
        self.assertIsNotNone(clock.next_action(now + 0.6))


class TestAxisRunner(unittest.TestCase):
    def _run(self, driver, modules, seconds=5.0, times=None, order=(1, 2, 3), **kwargs):
        clock = axis.RotationClock(modules, driver.t, 0.2,
                                   times or {'1': 5, '2': 5, '3': 5}, list(order))
        runner = axis.AxisRunner(driver, clock, deadline=seconds, **kwargs)
        while driver.t < seconds and not runner.finished:
            runner.step(driver.t)
            driver.t += axis.AxisRunner.TICK
        return clock, runner

    def test_switch_failure_skips_visit_and_advances(self):
        driver = FakeDriver(switch_ok=False)
        modules = [_mod('skill', 1, interval=1, mid='s1'), _mod('skill', 2, interval=1, mid='s2')]
        clock, runner = self._run(driver, modules, seconds=2.0, times={'1': 1, '2': 1, '3': 1},
                                  order=(1, 2, 3))
        self.assertGreaterEqual(len(driver.switch_calls), 4)
        # 切不到人时一次技能都不该发（绝不拿错角色的轴硬打）
        self.assertNotIn('skill', driver.kinds())
        self.assertIn(clock.slot, (1, 2))

    def test_switch_success_starts_timeline_from_confirmation(self):
        driver = FakeDriver(switch_ok=True)
        modules = [_mod('skill', 2, interval=0.5, mid='s2')]
        clock, _ = self._run(driver, modules, seconds=3.0, times={'1': 5, '2': 3, '3': 5},
                             order=(1, 2, 3))
        self.assertEqual(driver.switch_calls[0][1], 2)
        self.assertIn('skill', driver.kinds())
        first_skill = driver.log[driver.kinds().index('skill')][0]
        self.assertGreaterEqual(first_skill, driver.switch_calls[0][0])

    def test_default_axis_preview_covers_three_slots(self):
        store = axis.default_store()
        lines = axis.axis_preview(store, 'combat_4c', seconds=60.0)
        text = '\n'.join(lines)
        for name in ('一号位', '二号位', '三号位'):
            self.assertIn(name, text)
        self.assertIn('switch-ok', text)

    def test_default_axis_runner_issues_expected_actions(self):
        driver = FakeDriver(switch_ok=True)
        store = axis.default_store()
        modules = axis.active_modules(store, 'combat_4c')
        clock = axis.RotationClock(modules, 0.0, 0.2,
                                   axis.active_slot_times(store, 'combat_4c'),
                                   axis.active_slot_order(store, 'combat_4c'))
        runner = axis.AxisRunner(driver, clock, deadline=45.0)
        while driver.t < 45.0 and not runner.finished:
            runner.step(driver.t)
            driver.t += axis.AxisRunner.TICK
        kinds = set(driver.kinds())
        for kind in ('click', 'skill', 'ultimate', 'echo', 'hold', 'execute'):
            self.assertIn(kind, kinds)
        self.assertGreaterEqual(len(set(driver.switch_calls)), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
