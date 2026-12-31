"""等待体力恢复：缺口阈值 / 超时 / 次数0等一次即结束 / 开关默认关。"""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

from src.task.BaseWWTask import BaseWWTask
from src.task.DomainTask import DomainTask
from src.task.FarmEchoTask import FarmEchoTask
from src.task.RoutineTask import (
    BACKUP_CRYSTAL_MAX_KEY, RoutineTask, STAMINA_GAP_KEY,
    USE_BACKUP_CRYSTAL_KEY, WAIT_STAMINA_KEY,
)
from src.task.TacetTask import TacetTask


def _stamina_task(values):
    """values: list of current stamina readings across polls."""
    task = BaseWWTask.__new__(BaseWWTask)
    task.log_info = Mock()
    task.tr = lambda msg, **kw: msg
    it = iter(values)

    def read():
        current = next(it, values[-1])
        return current, 0, current  # (current, backup, total)

    task.get_stamina = Mock(side_effect=read)
    return task


class TestWaitForStaminaEnough(unittest.TestCase):
    def test_already_enough_no_wait(self):
        task = _stamina_task([60])
        task.wait_until = Mock()
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_not_called()

    def test_gap_within_limit_waits(self):
        task = _stamina_task([55, 60])
        task.wait_until = Mock(side_effect=lambda cond, **kw: cond() or True)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_called_once()
        # 缺口 5 点 * 360s/点 + 300s 余量 = 2100s（抵消 OCR 轮询开销）
        self.assertEqual(task.wait_until.call_args.kwargs['time_out'], 2100)

    def test_gap_above_limit_skips(self):
        task = _stamina_task([30])
        task.wait_until = Mock()
        self.assertFalse(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_not_called()

    def test_timeout_returns_false(self):
        task = _stamina_task([55, 55, 55])
        task.wait_until = Mock(return_value=False)
        self.assertFalse(task.wait_for_stamina_enough(60, 10))

    def test_hard_cap_on_large_gap(self):
        # 即使 gap_limit 放宽到 60，超时也被 3600s 封顶
        task = _stamina_task([10])
        gap_limit = 60
        self.assertTrue(gap_limit * BaseWWTask.STAMINA_RECOVER_SECONDS > BaseWWTask.STAMINA_WAIT_HARD_CAP)
        task.wait_until = Mock(side_effect=lambda cond, **kw: kw['time_out'] <= BaseWWTask.STAMINA_WAIT_HARD_CAP)
        task.wait_for_stamina_enough(70, gap_limit)
        self.assertLessEqual(task.wait_until.call_args.kwargs['time_out'], BaseWWTask.STAMINA_WAIT_HARD_CAP)

    def test_read_failure_retries_then_skips(self):
        # OCR 偶发失败要重试，不是一次读不到就放弃
        task = _stamina_task([-1, -1, 60])
        task.sleep = Mock()
        task.wait_until = Mock()
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(task.sleep.call_count, 2)
        task.wait_until.assert_not_called()  # 读到的 60 已够，无需等待

    def test_read_failure_all_retries_skips(self):
        task = _stamina_task([-1])
        task.sleep = Mock()
        task.wait_until = Mock()
        self.assertFalse(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(task.sleep.call_count, 2)
        task.wait_until.assert_not_called()


class TestUseStaminaContinuation(unittest.TestCase):
    """can_continue 只看扣减前的自然体力，不看备用结晶/本地模拟扣减。"""

    def _task(self, values):
        task = BaseWWTask.__new__(BaseWWTask)
        task.sleep = Mock()
        it = iter(values)

        def read():
            return next(it, values[-1])

        task.get_stamina = Mock(side_effect=read)
        task.click_dialog_left_button = Mock(return_value=(100, 100))
        task.click_dialog_right_button = Mock(return_value=(100, 100))
        task.wait_feature = Mock(return_value=False)
        return task

    def test_119_single_then_wait(self):
        # 119 不够双倍 → 单倍刷 60 → 剩 59 < 60 → 返回 False 让外层等恢复补刷
        task = self._task([(119, 0, 119)])
        can_continue, used = task.use_stamina(once=60, must_use=0)
        self.assertEqual(used, 60)  # 单倍，不是双倍
        self.assertFalse(can_continue)

    def test_double_deduction_stops_when_drained(self):
        # 120 够双倍 → 扣 120 剩 0 → False（外层缺口大，正常结束）
        task = self._task([(120, 48, 168)])
        can_continue, used = task.use_stamina(once=60, must_use=0)
        self.assertEqual(used, 120)
        self.assertFalse(can_continue)

    def test_stops_only_when_current_below_once(self):
        task = self._task([(50, 200, 250)])  # 备用很多，但自然体力 50 < 60
        can_continue, _ = task.use_stamina(once=60, must_use=0)
        self.assertFalse(can_continue)

    def test_daily_must_use_completion_stops(self):
        task = self._task([(120, 48, 168)])
        can_continue, _ = task.use_stamina(once=60, must_use=120)
        self.assertFalse(can_continue)  # 日常额度扣完


class TestRoutineStaminaWaitConfig(unittest.TestCase):
    def _task(self, routine_config):
        task = RoutineTask.__new__(RoutineTask)
        task.config = routine_config
        return task

    def test_disabled_by_default(self):
        domain = Mock()
        self._task({})._configure_stamina_wait(domain, 4)
        self.assertFalse(domain._routine_wait_stamina)

    def test_enabled_for_finite_runs(self):
        domain = Mock()
        self._task({WAIT_STAMINA_KEY: True, STAMINA_GAP_KEY: 10})._configure_stamina_wait(domain, 4)
        self.assertTrue(domain._routine_wait_stamina)
        self.assertEqual(domain._routine_stamina_gap, 10)
        self.assertFalse(domain._routine_stamina_single_run)

    def test_enabled_for_unlimited_runs_with_single_run_flag(self):
        domain = Mock()
        self._task({WAIT_STAMINA_KEY: True})._configure_stamina_wait(domain, 0)
        self.assertTrue(domain._routine_wait_stamina)
        self.assertTrue(domain._routine_stamina_single_run)

    def test_unlimited_runs_disabled_when_switch_off(self):
        domain = Mock()
        self._task({})._configure_stamina_wait(domain, 0)
        self.assertFalse(domain._routine_wait_stamina)
        self.assertFalse(domain._routine_stamina_single_run)


class TestSingleThenWaitReplay(unittest.TestCase):
    """119 体力：不够双倍→单倍刷→剩 59 缺口小→等恢复→补刷一次→结束。"""

    def test_119_waits_one_point_then_replays_once(self):
        task = TacetTask.__new__(TacetTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.config = {'Which Tacet Suppression to Farm': 1}
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.info_incr = Mock()
        task.realm_entry_at_heal_point = False
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock()
        task.click_team_challenge = Mock()
        task.wait_in_team_and_world = Mock()
        task.combat_once = Mock()
        task.walk_to_treasure = Mock()
        task.pick_f = Mock()
        task.has_claim_stamina = Mock(return_value=True)
        task.click_relative = Mock()
        task.click_dialog_left_button = Mock()
        task.click_dialog_right_button = Mock()
        task.wait_feature = Mock(return_value=False)
        task.back = Mock()

        # 每次 get_stamina：外层进本读 119 → 领奖 use_stamina 读 119(单倍剩59)
        # → 等待后外层读 60 → 补刷领奖读 60(单倍剩 0)
        readings = iter([(119, 0, 119), (119, 0, 119), (60, 0, 60), (60, 0, 60)])
        task.get_stamina = Mock(side_effect=lambda: next(readings, (0, 0, 0)))
        waited = []
        task.wait_for_stamina_enough = Mock(side_effect=lambda need, gap: (
            waited.append((need, gap)) or True))

        task.farm_tacet(max_runs=0)

        # 打了两轮（首轮 + 补刷一轮），等待只触发一次，缺口阈值 10
        self.assertEqual(task.combat_once.call_count, 2)
        self.assertEqual(waited, [(60, 10)])
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)


class TestUnlimitedRunCap(unittest.TestCase):
    """次数为 0 时耗尽体力：等待恢复后补刷一轮，然后结束。"""

    def test_domain_waits_and_caps_to_one_run(self):
        """进入时体力不足：等恢复后 max_runs=1，只补刷一轮。"""
        task = DomainTask.__new__(DomainTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task.realm_entry_at_heal_point = False
        # 55 不足一次 -> 等待成功后恢复为 60 -> 进入副本补刷
        readings = iter([(55, 0, 55), (60, 0, 60)])
        task.open_F2_book_and_get_stamina = Mock(
            side_effect=lambda: next(readings, (60, 0, 60)))
        task.wait_for_stamina_enough = Mock(return_value=True)
        seen = {}

        def farm_in_domain(must_use=0, max_runs=0):
            seen['max_runs'] = max_runs
            return True, must_use

        task.farm_in_domain = Mock(side_effect=farm_in_domain)
        task.farm_domain_with_recovery_loop(0, Mock(), max_runs=0)
        self.assertEqual(seen['max_runs'], 1)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)

    def test_domain_retries_when_stamina_drops_after_runs(self):
        """刷几轮后体力不足：回顶层等待，再补刷一轮后结束。"""
        task = DomainTask.__new__(DomainTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task.realm_entry_at_heal_point = False
        # 第一轮读体力充足(110) -> 刷完掉到 55 -> 等待恢复到 60 -> 补刷
        readings = iter([(110, 0, 110), (55, 0, 55), (60, 0, 60)])
        task.open_F2_book_and_get_stamina = Mock(
            side_effect=lambda: next(readings, (60, 0, 60)))
        task.wait_for_stamina_enough = Mock(return_value=True)
        farm_calls = []

        def farm_in_domain(must_use=0, max_runs=0):
            farm_calls.append(max_runs)
            return True, must_use

        task.farm_in_domain = Mock(side_effect=farm_in_domain)
        task.farm_domain_with_recovery_loop(0, Mock(), max_runs=0)
        # 第一次不限次数刷, 补刷时限制为 1 轮
        self.assertEqual(farm_calls, [0, 1])
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)

    def test_tacet_waits_and_caps_to_one_run(self):
        task = TacetTask.__new__(TacetTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.config = {'Which Tacet Suppression to Farm': 1}
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.info_incr = Mock()
        task.realm_entry_at_heal_point = False
        task.sleep = Mock()
        task.openF2Book = Mock()
        readings = iter([(55, 0, 55), (60, 0, 60)])
        task.get_stamina = Mock(side_effect=lambda: next(readings, (60, 0, 60)))
        task.wait_for_stamina_enough = Mock(return_value=True)
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock()
        task.click_team_challenge = Mock()
        task.wait_in_team_and_world = Mock()
        task.combat_once = Mock()
        task.walk_to_treasure = Mock()
        task.pick_f = Mock()
        task.has_claim_stamina = Mock(return_value=True)
        task.use_stamina = Mock(return_value=(True, 60))
        task.click_relative = Mock()

        task.farm_tacet(max_runs=0)
        self.assertEqual(task.combat_once.call_count, 1)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)

    def test_disabled_wait_stops_without_retry(self):
        """未开启等待时，次数=0 刷到体力不足直接结束，不回顶层补刷。"""
        task = DomainTask.__new__(DomainTask)
        task.stamina_once = 60
        task._routine_wait_stamina = False
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task.realm_entry_at_heal_point = False
        task.open_F2_book_and_get_stamina = Mock(return_value=(110, 0, 110))
        task.wait_for_stamina_enough = Mock()
        task.farm_in_domain = Mock(return_value=(True, 0))
        task.farm_domain_with_recovery_loop(0, Mock(), max_runs=0)
        task.farm_in_domain.assert_called_once()
        task.wait_for_stamina_enough.assert_not_called()


class TestBackupCrystalStamina(unittest.TestCase):
    def _backup_task(self, values, wait_enabled=True, backup_enabled=True, backup_max=5):
        task = BaseWWTask.__new__(BaseWWTask)
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task._routine_wait_stamina = wait_enabled
        task._routine_use_backup_crystal = backup_enabled
        task._routine_backup_crystal_max = backup_max
        it = iter(values)
        task.get_stamina = Mock(side_effect=lambda: next(it, values[-1]))
        return task

    def test_backup_crystal_disabled_when_wait_stamina_off(self):
        routine = RoutineTask.__new__(RoutineTask)
        routine.config = {
            WAIT_STAMINA_KEY: False,
            USE_BACKUP_CRYSTAL_KEY: True,
            BACKUP_CRYSTAL_MAX_KEY: 5,
        }
        domain = Mock()
        routine._configure_stamina_wait(domain, 4)
        self.assertFalse(domain._routine_wait_stamina)
        self.assertFalse(domain._routine_use_backup_crystal)
        self.assertEqual(domain._routine_backup_crystal_max, 0)

    def test_backup_crystal_defaults_off(self):
        routine = RoutineTask.__new__(RoutineTask)
        routine.config = {}
        domain = Mock()
        routine._configure_stamina_wait(domain, 4)
        self.assertFalse(domain._routine_use_backup_crystal)
        self.assertEqual(domain._routine_backup_crystal_max, 0)

    def test_shortfall_above_backup_max_waits_only_for_excess(self):
        # 50/60, max_backup=5, backup=287, gap_limit=10 -> 等到 55 即停 (5点 * 360 + 300 = 2100s)
        task = self._backup_task([(50, 287, 337), (54, 287, 341), (55, 287, 342)], backup_max=5)
        conds = []

        def fake_wait(cond, **kw):
            conds.append((cond(), cond()))
            return True

        task.wait_until = Mock(side_effect=fake_wait)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_called_once()
        self.assertEqual(task.wait_until.call_args.kwargs['time_out'], 2100)
        # 54 < 55 (False), 55 >= 55 (True)
        self.assertEqual(conds, [(False, True)])

    def test_shortfall_within_backup_max_returns_immediately(self):
        # 56/60, max_backup=5 -> 差 4 点直接用备用结晶，不等待
        task = self._backup_task([(56, 287, 343)], backup_max=5)
        task.wait_until = Mock()
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_not_called()

    def test_backup_crystal_capped_by_actual_inventory(self):
        # 50/60, max_backup=5, 但只有 2 点备用结晶 -> 等到 58 (8点 * 360 + 300 = 3180s)
        task = self._backup_task([(50, 2, 52), (58, 2, 60)], backup_max=5)
        task.wait_until = Mock(side_effect=lambda cond, **kw: cond() or True)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(task.wait_until.call_args.kwargs['time_out'], 3180)

    def test_zero_backup_crystal_waits_full_natural_stamina(self):
        # 50/60, max_backup=5, 但备用结晶为 0 -> 等待恢复到 60 (10点 * 360 + 300 = 3900s)
        task = self._backup_task([(50, 0, 50), (55, 0, 55), (60, 0, 60)], backup_max=5)
        conds = []

        def fake_wait(cond, **kw):
            conds.append((cond(), cond()))
            return True

        task.wait_until = Mock(side_effect=fake_wait)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(task.wait_until.call_args.kwargs['time_out'], 3900)
        self.assertEqual(conds, [(False, True)])

    def test_shortfall_above_gap_limit_skips_wait_and_backup(self):
        task = self._backup_task([(40, 287, 327)], backup_max=5)
        task.wait_until = Mock()
        self.assertFalse(task.wait_for_stamina_enough(60, 10))
        task.wait_until.assert_not_called()

    def test_use_stamina_exchanges_backup_crystal_and_reclicks_claim(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.sleep = Mock()
        task._routine_wait_stamina = True
        task._routine_use_backup_crystal = True
        task._routine_backup_crystal_max = 5
        task.get_stamina = Mock(return_value=(56, 287, 343))
        btn = (300, 400)
        task.click_dialog_left_button = Mock(return_value=btn)
        task.click_dialog_right_button = Mock(return_value=btn)
        task.wait_feature = Mock(return_value=True)
        task.click_relative = Mock()
        task.back = Mock()
        task.click = Mock()
        ocr_pages = iter([
            [SimpleNamespace(name='提取等量结晶单质')],
            [SimpleNamespace(name='结晶单质x4')],
            [SimpleNamespace(name='兑换次数:4')],
        ])
        task.ocr = Mock(side_effect=lambda *a, **kw: next(ocr_pages, []))

        can_continue, used = task.use_stamina(once=60, must_use=0)
        self.assertEqual(used, 60)
        self.assertFalse(can_continue)
        self.assertEqual(task.click_relative.call_count, 2)
        for call in task.click_relative.call_args_list:
            self.assertEqual(call.args, (0.70, 0.71))
        task.back.assert_called_once_with(after_sleep=1)
        task.click.assert_called_once_with(btn, after_sleep=1)

    def _dialog_task(self, ocr_responses, max_amount=5):
        task = BaseWWTask.__new__(BaseWWTask)
        task.wait_feature = Mock(return_value=True)
        task.click_relative = Mock()
        task.back = Mock()
        task.click = Mock()
        pages = iter(ocr_responses)
        task.ocr = Mock(side_effect=lambda *a, **kw: next(pages, []))
        result = task._confirm_backup_crystal_dialog((300, 400), max_amount=max_amount)
        return result, task

    def test_dialog1_solvent_refused_and_cancelled(self):
        ok, task = self._dialog_task([
            [SimpleNamespace(name='提取等量结晶溶剂')],
            [SimpleNamespace(name='提取等量结晶溶剂')],
        ])
        self.assertFalse(ok)
        self.assertIn(((0.30, 0.71), {'hcenter': True, 'after_sleep': 0.8}),
                      [(c.args, c.kwargs) for c in task.click_relative.call_args_list])
        self.assertFalse(any(c.args == (0.70, 0.71) for c in task.click_relative.call_args_list))

    def test_dialog1_astrite_refused_and_cancelled(self):
        ok, task = self._dialog_task([
            [SimpleNamespace(name='使用星声补充')],
            [SimpleNamespace(name='使用星声补充')],
        ])
        self.assertFalse(ok)
        self.assertFalse(any(c.args == (0.70, 0.71) for c in task.click_relative.call_args_list))

    def test_dialog1_empty_ocr_fails_safe_to_cancel(self):
        ok, task = self._dialog_task([[], []])
        self.assertFalse(ok)
        self.assertFalse(any(c.args == (0.70, 0.71) for c in task.click_relative.call_args_list))

    def test_dialog2_solvent_refused_without_second_confirm(self):
        ok, task = self._dialog_task([
            [SimpleNamespace(name='提取等量结晶单质')],
            [SimpleNamespace(name='结晶溶剂x1')],
            [SimpleNamespace(name='兑换次数:1')],
        ])
        self.assertFalse(ok)
        confirms = [c for c in task.click_relative.call_args_list if c.args == (0.70, 0.71)]
        cancels = [c for c in task.click_relative.call_args_list if c.args == (0.30, 0.71)]
        self.assertEqual(len(confirms), 1)
        self.assertEqual(len(cancels), 1)
        task.click.assert_not_called()

    def test_dialog2_amount_over_max_refused_without_second_confirm(self):
        ok, task = self._dialog_task([
            [SimpleNamespace(name='提取等量结晶单质')],
            [SimpleNamespace(name='结晶单质x10')],
            [SimpleNamespace(name='兑换次数:10')],
        ], max_amount=5)
        self.assertFalse(ok)
        confirms = [c for c in task.click_relative.call_args_list if c.args == (0.70, 0.71)]
        cancels = [c for c in task.click_relative.call_args_list if c.args == (0.30, 0.71)]
        self.assertEqual(len(confirms), 1)
        self.assertEqual(len(cancels), 1)
        task.click.assert_not_called()

    def test_use_stamina_falls_back_to_configured_cap_when_dialog_backup_is_zero(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.sleep = Mock()
        task.get_stamina = Mock(return_value=(57, 0, 57))
        task.click_dialog_left_button = Mock(return_value='claim_btn')
        task.click_dialog_right_button = Mock()
        task._confirm_backup_crystal_dialog = Mock(return_value=True)
        task._record_profile_stamina = Mock()
        task._routine_wait_stamina = True
        task._routine_use_backup_crystal = True
        task._routine_backup_crystal_max = 5

        task.use_stamina(once=60, must_use=0)

        task._confirm_backup_crystal_dialog.assert_called_once_with('claim_btn', max_amount=5)


class TestGetStaminaBackupFiltering(unittest.TestCase):
    """get_stamina 仅读取 current/240 左侧最邻近的合法纯数字框（0~480）作为备用结晶，不被右侧/非纯数字/远端/超限噪点覆盖。"""

    def _task_with_boxes(self, boxes):
        task = BaseWWTask.__new__(BaseWWTask)
        task.wait_ocr = Mock(return_value=boxes)
        task._screenshot_stamina_error_throttled = Mock()
        task.info_set = Mock()
        task._record_profile_stamina = Mock()
        return task

    def test_right_side_stray_digit_does_not_overwrite_backup(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='159', x=726),
            SimpleNamespace(name='59/240', x=887),
            SimpleNamespace(name='2', x=1050),
        ])
        self.assertEqual(task.get_stamina(), (59, 159, 218))

    def test_non_pure_digit_left_box_is_ignored(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='159', x=726),
            SimpleNamespace(name='x2', x=810),
            SimpleNamespace(name='59/240', x=887),
        ])
        self.assertEqual(task.get_stamina(), (59, 159, 218))

    def test_multiple_left_digits_picks_closest_valid_to_stamina(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='426', x=600),
            SimpleNamespace(name='159', x=726),
            SimpleNamespace(name='12345', x=810),
            SimpleNamespace(name='59/240', x=887),
        ])
        self.assertEqual(task.get_stamina(), (59, 159, 218))

    def test_only_right_side_stray_digit_returns_zero_backup(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='59/240', x=887),
            SimpleNamespace(name='2', x=1050),
        ])
        self.assertEqual(task.get_stamina(), (59, 0, 59))

    def test_far_left_stray_digit_filtered_by_width(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='99', x=350),
            SimpleNamespace(name='59/240', x=1050),
        ])
        task_near = self._task_with_boxes([
            SimpleNamespace(name='159', x=700),
            SimpleNamespace(name='59/240', x=1050),
        ])
        with patch.object(BaseWWTask, 'width', new_callable=PropertyMock, return_value=1920):
            self.assertEqual(task.get_stamina(), (59, 0, 59))
            self.assertEqual(task_near.get_stamina(), (59, 159, 218))

    def test_boxes_without_x_attribute_remain_compatible_and_filter_over_480(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='12345'),
            SimpleNamespace(name='156'),
            SimpleNamespace(name='56/240'),
        ])
        self.assertEqual(task.get_stamina(), (56, 156, 212))

    def test_supports_x_slash_480_and_space_digits_and_filters_over_480(self):
        task_480 = self._task_with_boxes([
            SimpleNamespace(name='159/480', x=726),
            SimpleNamespace(name='59/240', x=887),
        ])
        self.assertEqual(task_480.get_stamina(), (59, 159, 218))

        task_comma = self._task_with_boxes([
            SimpleNamespace(name='1,234', x=726),
            SimpleNamespace(name='59/240', x=887),
        ])
        self.assertEqual(task_comma.get_stamina(), (59, 0, 59))

        task_space = self._task_with_boxes([
            SimpleNamespace(name='1 59', x=726),
            SimpleNamespace(name='59/240', x=887),
        ])
        self.assertEqual(task_space.get_stamina(), (59, 159, 218))

    def test_prefers_slash_480_box_and_keeps_cloud_spacing(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='180/480', x=1020),
            SimpleNamespace(name='60', x=1180),
            SimpleNamespace(name='86/240', x=1247),
        ])
        with patch.object(BaseWWTask, 'width', new_callable=PropertyMock, return_value=1799):
            self.assertEqual(task.get_stamina(), (86, 180, 266))

        # 1247 - 1020 = 227 (~0.126 * 1799) must stay inside the 0.22*width window.
        task_cloud = self._task_with_boxes([
            SimpleNamespace(name='260', x=1020),
            SimpleNamespace(name='86/240', x=1247),
        ])
        with patch.object(BaseWWTask, 'width', new_callable=PropertyMock, return_value=1799):
            self.assertEqual(task_cloud.get_stamina(), (86, 260, 346))

    def test_zero_slash_480_does_not_fall_back_to_plain_digit(self):
        task = self._task_with_boxes([
            SimpleNamespace(name='0/480', x=1020),
            SimpleNamespace(name='60', x=1180),
            SimpleNamespace(name='86/240', x=1247),
        ])
        with patch.object(BaseWWTask, 'width', new_callable=PropertyMock, return_value=1799):
            self.assertEqual(task.get_stamina(), (86, 0, 86))


class TestBackupFlickerAndPostWaitContinuation(unittest.TestCase):
    """备用结晶单帧抖动不会误早退，且 wait_for_stamina_enough 返回 True 后外层不再重读翻车。"""

    def test_single_frame_backup_flicker_does_not_exit_wait_early(self):
        # 初始 (56, 2) 进入等待；轮询第 1 次先抖动成 (56, 156)，确认读回落为 (56, 2) -> 不早退
        # 轮询第 2 次自然恢复到 60 -> 成功退出等待
        task = BaseWWTask.__new__(BaseWWTask)
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task._routine_wait_stamina = True
        task._routine_use_backup_crystal = True
        task._routine_backup_crystal_max = 5
        readings = iter([
            (56, 2, 58),
            (56, 156, 212),
            (56, 2, 58),
            (60, 2, 62),
        ])
        task.get_stamina = Mock(side_effect=lambda: next(readings, (60, 2, 62)))
        conds = []

        def fake_wait(cond, **kw):
            conds.append(cond())
            conds.append(cond())
            return conds[-1]

        task.wait_until = Mock(side_effect=fake_wait)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(conds, [False, True])

    def test_stable_backup_crystal_confirms_and_exits_wait(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task._routine_wait_stamina = True
        task._routine_use_backup_crystal = True
        task._routine_backup_crystal_max = 5
        readings = iter([
            (56, 2, 58),
            (56, 156, 212),
            (56, 156, 212),
        ])
        task.get_stamina = Mock(side_effect=lambda: next(readings, (56, 156, 212)))
        conds = []

        def fake_wait(cond, **kw):
            conds.append(cond())
            return conds[-1]

        task.wait_until = Mock(side_effect=fake_wait)
        self.assertTrue(task.wait_for_stamina_enough(60, 10))
        self.assertEqual(conds, [True])

    def test_tacet_enters_directly_after_wait_even_if_stamina_would_flicker(self):
        task = TacetTask.__new__(TacetTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.config = {'Which Tacet Suppression to Farm': 1}
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.info_incr = Mock()
        task.realm_entry_at_heal_point = False
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock()
        task.click_team_challenge = Mock()
        task.wait_in_team_and_world = Mock()
        task.combat_once = Mock()
        task.walk_to_treasure = Mock()
        task.pick_f = Mock()
        task.has_claim_stamina = Mock(return_value=True)
        task.use_stamina = Mock(return_value=(True, 60))
        task.click_relative = Mock()
        # 进本读 (56, 2) 触发 wait；即使后续 get_stamina 仍返回 (56, 2)，也不能把已确认的等待推翻
        task.get_stamina = Mock(return_value=(56, 2, 58))
        task.wait_for_stamina_enough = Mock(return_value=True)

        task.farm_tacet(max_runs=0)
        self.assertEqual(task.combat_once.call_count, 1)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)

    def test_tacet_post_run_wait_enters_followup_even_if_outer_flickers(self):
        task = TacetTask.__new__(TacetTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.config = {'Which Tacet Suppression to Farm': 1}
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.info_incr = Mock()
        task.realm_entry_at_heal_point = False
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock()
        task.click_team_challenge = Mock()
        task.wait_in_team_and_world = Mock()
        task.combat_once = Mock()
        task.walk_to_treasure = Mock()
        task.pick_f = Mock()
        task.has_claim_stamina = Mock(return_value=True)
        task.click_relative = Mock()
        task.use_stamina = Mock(side_effect=[(False, 60), (False, 60)])
        # 首轮读 119 进本，打完剩 59 触发 post-run wait 返回 True，
        # 外层 break 后重读哪怕抖动成 (56, 2)，也必须直接放行进入补刷这一轮
        readings = iter([(119, 0, 119), (56, 2, 58)])
        task.get_stamina = Mock(side_effect=lambda: next(readings, (56, 2, 58)))
        task.wait_for_stamina_enough = Mock(return_value=True)

        task.farm_tacet(max_runs=0)
        self.assertEqual(task.combat_once.call_count, 2)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)

    def test_domain_enters_directly_after_wait_without_reread(self):
        task = DomainTask.__new__(DomainTask)
        task.stamina_once = 40
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.log_info = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task.realm_entry_at_heal_point = False
        task.open_F2_book_and_get_stamina = Mock(return_value=(36, 2, 38))
        task.wait_for_stamina_enough = Mock(return_value=True)
        teleport = Mock()
        seen = {}

        def farm_in_domain(must_use=0, max_runs=0):
            seen['max_runs'] = max_runs
            return True, must_use

        task.farm_in_domain = Mock(side_effect=farm_in_domain)
        task.farm_domain_with_recovery_loop(0, teleport, max_runs=0)
        teleport.assert_called_once()
        task.open_F2_book_and_get_stamina.assert_called_once()
        self.assertEqual(seen['max_runs'], 1)

    def test_boss_claim_enters_directly_after_wait_without_reread_abort(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task.config = {'Use Liberation': True}
        task.info = {'Echo Count': 0}
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.log_info = Mock()
        task.info_set = Mock()
        task.info_incr = Mock()
        task.ensure_main = Mock()
        task.tr = lambda msg, **kw: msg
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.back = Mock()
        task.manage_boss_parameters = Mock()
        task.manage_boss_interactions = Mock()
        task.in_combat = Mock(return_value=True)
        task.check_boss_name = Mock()
        task.combat_once = Mock()
        task._pickup_boss_echo = Mock()
        task._open_boss_claim_dialog = Mock()
        task._confirm_boss_claim_dialog = Mock(return_value=(60, 0))
        task._boss_result_buttons = Mock(return_value=False)
        task._read_stamina_reliable = Mock(return_value=(56, 2, 58))
        task.wait_for_stamina_enough = Mock(return_value=True)
        task.teleport_to_configured_boss_and_prepare = Mock()
        task._make_sure_in_world = Mock()

        with patch('src.task.FarmEchoTask.WWOneTimeTask.run'):
            spent = task.farm_and_claim(max_runs=0, weekly=False)
        self.assertEqual(spent, 60)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)
        task.teleport_to_configured_boss_and_prepare.assert_called_once()
        task._read_stamina_reliable.assert_called_once()


if __name__ == '__main__':
    unittest.main()
