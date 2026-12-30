from contextlib import nullcontext
from datetime import datetime, timedelta
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Mon import Box

from src.daily_report import DailyReportStore, ENTRY_META, step_run_count
from src.task.BaseCombatTask import BaseCombatTask, NotInCombatException
from src.task.BaseWWTask import BaseWWTask
from src.task.CustomFlowTask import CustomFlowTask
from src.task.DailyTask import DailyTask
from src.task.TrainingGuideTask import TrainingGuideTask
from src.task.account.AccountProfileStore import (
    AccountProfileStore,
    _match_account_key,
    _merge_report_rows,
)


class TestAuditFixes(unittest.TestCase):
    def test_backup_crystal_max_zero_and_unreadable_refused(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.wait_feature = Mock(return_value=Box(0, 0, 10, 10))
        task.ocr = Mock(return_value=[SimpleNamespace(name='补充结晶单质 10')])
        task.find_boxes = Mock(return_value=[SimpleNamespace(name='补充结晶单质 10')])
        task.click_relative = Mock()
        task.back = Mock()
        task.click = Mock()
        task.box_of_screen = Mock(return_value=Box(0, 0, 100, 100))
        btn = Box(10, 10, 20, 20)

        self.assertFalse(task._confirm_backup_crystal_dialog(btn, max_amount=0))
        task.click_relative.assert_called_with(0.30, 0.71, hcenter=True, after_sleep=0.8)

        task.ocr = Mock(return_value=[SimpleNamespace(name='补充结晶单质')])
        task.find_boxes = Mock(return_value=[SimpleNamespace(name='补充结晶单质')])
        self.assertFalse(task._confirm_backup_crystal_dialog(btn, max_amount=5))

    def test_use_stamina_cancel_and_ocr_fail_do_not_corrupt_stats(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.sleep = Mock()
        task._read_stamina_reliable = Mock(return_value=(10, 50, 60))
        task.click_dialog_left_button = Mock(return_value=Box(1, 1, 10, 10))
        task.click_dialog_right_button = Mock(return_value=Box(2, 2, 10, 10))
        task._confirm_backup_crystal_dialog = Mock(return_value=False)
        task._effective_backup_budget = Mock(return_value=0)
        task._record_profile_stamina = Mock()

        with patch('src.daily_report.probe_stamina') as probe:
            can_cont, used = task.use_stamina(40, must_use=0)
        self.assertFalse(can_cont)
        self.assertEqual(used, 0)
        probe.assert_not_called()
        task._record_profile_stamina.assert_not_called()

        # OCR failure (-1) must never clobber profile stamina with 0/0
        task._read_stamina_reliable = Mock(return_value=(-1, -1, -1))
        task._confirm_backup_crystal_dialog = Mock(return_value=True)
        with patch('src.daily_report.probe_stamina'):
            task.use_stamina(40, must_use=0)
        task._record_profile_stamina.assert_not_called()

    def test_wait_for_stamina_enough_deducts_backup_before_gap_limit(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task._read_stamina_reliable = Mock(return_value=(48, 20, 68))
        task._effective_backup_budget = Mock(return_value=5)
        task.log_info = Mock()
        task.log_warning = Mock()
        task.set_flow_detail = Mock()
        task.tr = lambda s: s
        # wait_gap = max(0, (60 - 5) - 48) = 7 <= 10, so it must wait!
        task._stamina_wait_ledger = Mock(return_value=(None, ''))
        task.wait_until = Mock(return_value=True)

        self.assertTrue(task.wait_for_stamina_enough(60, gap_limit=10))
        task.wait_until.assert_called_once()

    def test_wait_for_stamina_enough_exits_on_reset_and_repeated_ocr_failure(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task._read_stamina_reliable = Mock(return_value=(20, 0, 20))
        task._effective_backup_budget = Mock(return_value=0)
        task._stamina_wait_ledger = Mock(return_value=(None, ''))
        task.log_info = Mock()
        task.log_warning = Mock()
        task.set_flow_detail = Mock()
        task.openF2Book = Mock()
        task.tr = lambda s: s

        # Simulate 04:00 daily reset mid-wait
        def fake_wait_until(cond, **kwargs):
            cond()
            return True

        task.wait_until = fake_wait_until
        with patch('src.task.routine.StaminaBudget.reset_day', side_effect=['2026-12-12', '2099-01-01']):
            self.assertFalse(task.wait_for_stamina_enough(25, gap_limit=10))

        # Simulate 6 consecutive unreadable OCR reads (-1)
        task._read_stamina_reliable = Mock(side_effect=[(20, 0, 20)] + [(-1, -1, -1)] * 7)

        def fake_wait_unreadable(cond, **kwargs):
            for _ in range(6):
                if cond():
                    return True
            return False

        task.wait_until = fake_wait_unreadable
        self.assertFalse(task.wait_for_stamina_enough(25, gap_limit=10))
        task.openF2Book.assert_called_once_with('gray_book_boss')

    def test_monthly_card_sets_in_sleep_check_and_marks_next_day_early(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.should_check_monthly_card = Mock(return_value=True)
        task.in_combat = Mock(return_value=False)
        task.in_team_and_world = Mock(return_value=True)
        seen_in_sleep = []

        def fake_wait_until(fn, **kwargs):
            seen_in_sleep.append(getattr(task, 'in_sleep_check', False))
            return True

        task.wait_until = fake_wait_until
        task.check_for_monthly_card()
        self.assertEqual(seen_in_sleep, [True])
        self.assertFalse(task.in_sleep_check)

        # handle_monthly_card marks next_day=True BEFORE calling sleep(2)
        order = []
        task2 = BaseWWTask.__new__(BaseWWTask)
        task2.find_monthly_card = Mock(return_value=Box(0, 0, 10, 10))
        task2.log_info = Mock()
        task2.tr = lambda s: s
        task2.click_relative = Mock()
        task2.set_check_monthly_card = Mock(side_effect=lambda next_day=False: order.append('mark'))
        task2.sleep = Mock(side_effect=lambda s: order.append('sleep'))
        task2.wait_until = Mock(return_value=True)
        task2.handle_monthly_card()
        self.assertEqual(order[0], 'mark')

    def test_daily_claim_mail_does_not_report_claim_daily(self):
        task = DailyTask.__new__(DailyTask)
        task.info_set = Mock()
        task.back = Mock()
        task.click = Mock()
        task.box_of_screen = Mock(return_value=Mock())
        task.calculate_color_percentage = Mock(return_value=0.0)
        task.ensure_main = Mock()
        task.report_reward = Mock()
        task.claim_mail()
        task.report_reward.assert_not_called()

    def test_training_guide_reports_stamina_and_entry_meta(self):
        from src.task.TrainingGuideTask import CATEGORY_KEYS
        self.assertEqual(ENTRY_META['training_guide'][1], 40)
        task = TrainingGuideTask.__new__(TrainingGuideTask)
        task.config = {CATEGORY_KEYS['forgery']: True}
        task.tr = lambda s: s
        task.log_info = Mock()
        task.info_set = Mock()
        task.report_stamina_used = Mock()
        task._open_material_panel = Mock(return_value=True)
        task.ensure_main = Mock()
        task.log_warning = Mock()
        task._read_rows = Mock(side_effect=[
            [{'domain': 'forgery', 'have': 0, 'need': 5}],
            [],
        ])
        task._farm_one = Mock(return_value=True)
        with patch('src.task.DomainTask.DomainTask.run', return_value=None), \
             patch('src.daily_report.probe_stamina') as probe:
            task.run()
        probe.assert_called_once_with(40)
        task.report_stamina_used.assert_called_once_with(40)

    def test_daily_report_partial_failed_step_counts_spent_stamina(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DailyReportStore(tmp)
            step = store.record_step('forgery', {}, 80, account='u1', status='failed')
            self.assertEqual(step['count'], 2)
            self.assertTrue(step['reward'])
            self.assertEqual(step_run_count(step), 2)

    def test_custom_flow_exit_app_step_and_direct_domain_overrides(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._stop_client = Mock()
        flow.log_info = Mock()
        flow.tr = lambda s: s
        flow.exit_after_task = False
        flow._early_exit = False
        flow._exit_app_step()
        self.assertTrue(flow.exit_after_task)
        self.assertTrue(flow._early_exit)

        from src.task.routine.FlowSteps import (
            FLOW_BACKUP_CRYSTAL_KEY, FLOW_WAIT_STAMINA_KEY, STAMINA_POLICY_ON,
        )
        flow._active_flow_settings = {
            FLOW_WAIT_STAMINA_KEY: STAMINA_POLICY_ON,
            FLOW_BACKUP_CRYSTAL_KEY: STAMINA_POLICY_ON,
        }
        dummy_task = SimpleNamespace()
        with patch('src.schedule_runtime.scheduled_stamina_overrides', return_value={}):
            with flow._with_stamina_overrides(dummy_task, {}, 0):
                self.assertTrue(dummy_task._routine_wait_stamina)
                self.assertEqual(dummy_task._routine_stamina_gap, 10)
                self.assertTrue(dummy_task._routine_use_backup_crystal)
                self.assertEqual(dummy_task._routine_backup_crystal_max, 5)
        self.assertFalse(dummy_task._routine_wait_stamina)

    def test_account_profile_store_freshness_weekly_source_and_key_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountProfileStore(tmp)
            now = datetime(2026, 12, 12, 12, 0, 0)
            store.update_stamina('u1', 10, back_up=50, source='game', now=now)
            store.record_weekly_garden('u1', done=True, now=now)
            self.assertEqual(store.get('u1')['weekly']['source'], 'game')

            # Older Kuro payload must not overwrite fresh game stamina
            older_ts = int((now - timedelta(minutes=5)).timestamp() * 1000)
            store.apply_widget_payload(
                'u1',
                {'energyData': {'cur': 200, 'total': 240}, 'refreshTimeStamp': older_ts},
                now=now,
            )
            self.assertEqual(store.get('u1')['stamina']['current'], 10)
            self.assertEqual(store.get('u1')['stamina']['source'], 'game')

        # Ambiguous masked keys must not collide
        known = {'13811116688', '13822226688'}
        self.assertEqual(_match_account_key('138****6688', {}, known), '138****6688')
        merged = _merge_report_rows(
            {'groups': [{'name': 'A'}], 'status': 'success', 'finished_at': '10:00'},
            {'groups': [{'name': 'B'}], 'status': 'failed', 'finished_at': '11:00'},
        )
        self.assertEqual(len(merged['groups']), 2)
        self.assertEqual(merged['status'], 'failed')

    def test_combat_once_timeout_raises_not_in_combat(self):
        task = BaseCombatTask.__new__(BaseCombatTask)
        task.switch_healer_enabled = Mock(return_value=False)
        task.info = {}
        task.chars = [None, None, None]
        task.in_combat = Mock(return_value=True)
        task.wait_in_team_and_world = Mock(return_value=True)
        task.in_team = Mock(return_value=(False, 0))
        task.raise_not_in_combat = Mock(side_effect=NotInCombatException('combat_once timed out'))
        task._revive_on_combat_exit = Mock(side_effect=NotInCombatException('combat_once timed out'))
        with patch('src.task.BaseCombatTask.delegate_sleep_check', return_value=nullcontext()):
            with patch('src.task.BaseCombatTask.time.monotonic', side_effect=[0.0, 500.0]):
                with self.assertRaises(NotInCombatException):
                    task.combat_once(wait_combat_time=0, combat_time_out=480)
        task.raise_not_in_combat.assert_called_once_with('combat_once timed out')


if __name__ == '__main__':
    unittest.main()
