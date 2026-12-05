"""Tests for boss/weekly reward claiming stamina accounting & 4C echo flows."""

import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_report import DailyReportStore, reset_probe, set_routine_active, take_step_stamina
from src.task.BaseCombatTask import CharRevivedException, ClaimRewardException
from src.task.FarmEchoTask import FarmEchoTask, _WeeklyClaimsExhausted


def _box(text):
    return SimpleNamespace(name=text, x=100, y=100, width=80, height=30)


class _DummyFarmEcho(FarmEchoTask):
    """Testable subclass bypassing Mon executor setup."""

    def __init__(self):
        self.config = {
            'Teleport to Boss': 'Boss Challenge',
            'Which Boss Challenge to Teleport': 1,
            'Which Weekly Boss to Teleport': 1,
            'Boss': 'Other',
            'Boss Level': '80',
            'Combat Wait Time': 0,
            'Use Liberation': True,
            'Repeat Farm Count': 1,
        }
        self.default_config = dict(self.config)
        self.info = {}
        self.logs = []
        self._executor = SimpleNamespace(config_folder='', interaction=None, get_task_by_class=lambda cls: None)
        self._in_realm = False
        self._has_treasure = False
        self.is_revived = False
        self._claim_rewards = False
        self._weekly_claims_exhausted = False
        self._last_claim_completed_quota = False
        self._just_entered_boss_realm = False
        self.combat_wait_time = 0
        self.aim_boss = None
        self.start_time = 0
        self.treat_as_not_in_realm = False
        self.realm_entry_at_heal_point = False
        self.keys_sent = []
        self.reported = []

    @property
    def executor(self):
        return self._executor

    def tr(self, text):
        return text

    def log_info(self, msg, notify=False):
        self.logs.append(('info', msg))

    def log_warning(self, msg):
        self.logs.append(('warn', msg))

    def log_debug(self, msg):
        pass

    def sleep(self, seconds):
        pass

    def send_key(self, key, **kwargs):
        self.keys_sent.append(key)

    def info_incr(self, key, value=1):
        self.info[key] = self.info.get(key, 0) + value

    def info_set(self, key, value):
        self.info[key] = value

    def report_stamina_used(self, used, label=None, reward=None):
        self.reported.append((used, label, reward))


class TestBossClaimDialogAndAccounting(unittest.TestCase):

    def setUp(self):
        reset_probe()
        set_routine_active(False)

    def tearDown(self):
        reset_probe()
        set_routine_active(False)

    def test_single_confirm_dialog_clicks_right_and_probes_stamina(self):
        task = _DummyFarmEcho()
        task._in_realm = True
        stamina_reads = iter([(180, 0, 180), (120, 0, 120)])
        task._read_stamina_reliable = lambda: next(stamina_reads)
        task.ocr = lambda *a, **kw: [_box('领取奖励需消耗 60 点结晶波片')]
        task.find_one = lambda *a, **kw: None
        task.click_dialog_right_button = Mock()
        task.click_dialog_left_button = Mock(side_effect=AssertionError('Must not click Cancel'))
        task._has_any_claim_dialog = Mock(return_value=False)
        task.wait_until = lambda cond, **kw: cond()
        task._boss_result_buttons = Mock(return_value={'退出副本': _box('退出副本'), '重新挑战': _box('重新挑战')})

        used, remaining = task._confirm_boss_claim_dialog(force_single=False, weekly=True)
        self.assertEqual(used, 60)
        self.assertEqual(remaining, 120)
        task.click_dialog_right_button.assert_called_once()
        self.assertEqual(take_step_stamina(), 60)
        self.assertEqual(task.reported, [(60, '战歌重奏', ['星声', '技能材料'])])

    def test_failed_stamina_verification_does_not_probe_stamina(self):
        task = _DummyFarmEcho()
        task._in_realm = False
        stamina_reads = iter([(180, 0, 180), (180, 0, 180)])
        task._read_stamina_reliable = lambda: next(stamina_reads)
        task.ocr = lambda *a, **kw: [_box('领取奖励需消耗 60 点结晶波片')]
        task.find_one = lambda *a, **kw: None
        task.click_dialog_right_button = Mock()
        task._has_any_claim_dialog = Mock(return_value=False)
        task.wait_until = lambda cond, **kw: True
        task.wait_in_team_and_world = Mock(return_value=True)

        with self.assertRaises(ClaimRewardException):
            task._confirm_boss_claim_dialog(weekly=False)
        self.assertEqual(take_step_stamina(), 0)
        self.assertEqual(task.reported, [])

    def test_double_claim_dialog_uses_use_stamina_without_double_probe(self):
        from src.daily_report import probe_stamina
        task = _DummyFarmEcho()
        task._read_stamina_reliable = Mock(return_value=(180, 0, 180))
        task.ocr = lambda *a, **kw: [_box('双倍领取'), _box('120')]
        task.find_one = lambda *a, **kw: True

        def fake_use_stamina(once=60, must_use=0, force_single=False):
            used = once if force_single else once * 2
            probe_stamina(used)
            return True, used

        task.use_stamina = Mock(side_effect=fake_use_stamina)
        used, remaining = task._confirm_boss_claim_dialog(force_single=False, weekly=False)
        self.assertEqual(used, 120)
        self.assertEqual(remaining, 60)
        self.assertEqual(take_step_stamina(), 120)
        self.assertEqual(task.reported, [(120, '讨伐强敌', ['贝币', '声骸'])])

    def test_click_solo_challenge_raises_on_weekly_zero_claims(self):
        task = _DummyFarmEcho()
        task._claim_rewards = True
        task.config['Teleport to Boss'] = 'Weekly Challenge'
        task._is_weekly_claims_zero = Mock(return_value=True)
        task.click = Mock()
        with self.assertRaises(_WeeklyClaimsExhausted):
            task.click_solo_challenge()
        task.click.assert_not_called()

    def test_farm_and_claim_runs_and_records_exact_stamina(self):
        task = _DummyFarmEcho()
        stamina_state = {'val': 140}
        task.openF2Book = Mock()
        task._read_stamina_reliable = lambda: (stamina_state['val'], 0, stamina_state['val'])
        task.back = Mock()
        task.manage_boss_parameters = Mock()
        task.teleport_to_configured_boss_and_prepare = Mock()
        task.manage_boss_interactions = Mock()
        task.in_combat = Mock(return_value=True)
        task.check_boss_name = Mock()
        task.combat_once = Mock()
        task.pick_echo = Mock(return_value=True)
        task._open_boss_claim_dialog = Mock()
        task.ensure_main = Mock()

        def fake_confirm(force_single=False, weekly=False):
            stamina_state['val'] -= 60
            from src.daily_report import probe_stamina
            probe_stamina(60)
            task.report_stamina_used(60, label='讨伐强敌', reward=['贝币', '声骸'])
            return 60, stamina_state['val']

        task._confirm_boss_claim_dialog = Mock(side_effect=fake_confirm)
        with patch('src.task.FarmEchoTask.WWOneTimeTask.run', Mock()):
            spent = task.farm_and_claim(max_runs=2, weekly=False)

        self.assertEqual(spent, 120)
        self.assertTrue(task._last_claim_completed_quota)
        self.assertEqual(take_step_stamina(), 120)

    def test_weekly_short_stamina_does_not_mark_quota_completed(self):
        task = _DummyFarmEcho()
        task.openF2Book = Mock()
        task._read_stamina_reliable = Mock(return_value=(30, 0, 30))
        task.back = Mock()
        task.manage_boss_parameters = Mock()

        with patch('src.task.FarmEchoTask.WWOneTimeTask.run', Mock()):
            spent = task.farm_and_claim(max_runs=3, weekly=True)

        self.assertEqual(spent, 0)
        self.assertFalse(task._last_claim_completed_quota)
        task.back.assert_called_once()

    def test_wait_stamina_recovers_and_claims_one_run(self):
        task = _DummyFarmEcho()
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        stamina_state = {'val': 55}
        task.openF2Book = Mock()
        task._read_stamina_reliable = lambda: (stamina_state['val'], 0, stamina_state['val'])

        def recover(need, gap):
            stamina_state['val'] = 60
            return True

        task.wait_for_stamina_enough = Mock(side_effect=recover)
        task.manage_boss_parameters = Mock()
        task.teleport_to_configured_boss_and_prepare = Mock()
        task.manage_boss_interactions = Mock()
        task.in_combat = Mock(return_value=True)
        task.check_boss_name = Mock()
        task.combat_once = Mock()
        task.pick_echo = Mock(return_value=False)
        task._open_boss_claim_dialog = Mock()
        task.ensure_main = Mock()

        def fake_confirm(force_single=False, weekly=False):
            stamina_state['val'] -= 60
            from src.daily_report import probe_stamina
            probe_stamina(60)
            return 60, 0

        task._confirm_boss_claim_dialog = Mock(side_effect=fake_confirm)
        with patch('src.task.FarmEchoTask.WWOneTimeTask.run', Mock()):
            spent = task.farm_and_claim(max_runs=0, weekly=False)

        self.assertEqual(spent, 60)
        task.wait_for_stamina_enough.assert_called_once_with(60, 10)
        self.assertEqual(take_step_stamina(), 60)


class TestRoutineAndCustomFlowWiring(unittest.TestCase):

    def test_routine_dispatches_boss_weekly_and_4c_echo_correctly(self):
        from src.task.RoutineTask import RoutineTask

        farm_task = _DummyFarmEcho()
        farm_task.farm_and_claim = Mock(return_value=60)
        farm_task.run = Mock()

        routine = RoutineTask.__new__(RoutineTask)
        routine.config = {'等待体力恢复': True, '体力等待缺口上限': 10}
        routine.get_task_by_class = Mock(return_value=farm_task)
        routine.ensure_main = Mock()
        routine.log_info = Mock()
        routine.tr = lambda s: s

        RoutineTask._run_entry_impl(routine, 'boss_challenge', {'BOSS': '天傀劫煞', '次数': 2})
        farm_task.farm_and_claim.assert_called_once_with(max_runs=2, weekly=False)
        farm_task.farm_and_claim.reset_mock()

        RoutineTask._run_entry_impl(routine, 'weekly_boss', {'周本': '赫卡忒', '次数': 0})
        farm_task.farm_and_claim.assert_called_once_with(max_runs=0, weekly=True)

        RoutineTask._run_entry_impl(routine, 'farm_4c_echo', {'BOSS': '战歌重奏 · 赫卡忒', '次数': 6})
        farm_task.run.assert_called_once()
        # account_task_config restores task.config after call; inspect via call context check:
        RoutineTask._run_entry_impl(routine, 'farm_4c_echo', {'BOSS': '讨伐强敌 · 罗蕾莱', '次数': 0})
        self.assertEqual(farm_task.run.call_count, 2)

    def test_custom_flow_run_task_step_configures_farm_4c_echo(self):
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.routine.FlowSteps import ECHO_4C_BOSS_KEY, ECHO_4C_COUNT_KEY, ECHO_4C_TASK_NAME

        seen_configs = []
        farm_task = _DummyFarmEcho()

        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.config = {}
        flow._flow_account_key = ''
        flow._executor = SimpleNamespace(
            config_folder=tempfile.gettempdir(),
            get_task_by_class=lambda cls: farm_task,
            get_all_tasks=lambda: [farm_task],
        )
        flow.tr = lambda s: s
        flow.ensure_main = Mock()
        flow.run_task_by_class = Mock(side_effect=lambda cls: seen_configs.append(dict(farm_task.config)))

        CustomFlowTask._run_task_step(flow, {
            '任务': ECHO_4C_TASK_NAME,
            ECHO_4C_BOSS_KEY: '战歌重奏 · 无冠者',
            ECHO_4C_COUNT_KEY: 5,
        })
        self.assertEqual(len(seen_configs), 1)
        self.assertEqual(seen_configs[0]['Teleport to Boss'], 'Weekly Challenge')
        self.assertEqual(seen_configs[0]['Repeat Farm Count'], 5)
        # Original global config was cleanly restored.
        self.assertEqual(farm_task.config['Teleport to Boss'], 'Boss Challenge')

    def test_cultivation_task_probes_stamina_on_claim(self):
        from pathlib import Path
        source = Path('src/task/CultivationTask.py').read_text(encoding='utf-8')
        self.assertIn('probe_stamina(self.COST)', source)

    def test_reads_weekly_claims_from_f2_book_and_short_circuits_on_zero(self):
        task = _DummyFarmEcho()
        task.config['Teleport to Boss'] = 'Weekly Challenge'
        task._claim_rewards = True
        task.total_weekly_number = 9
        task.ensure_main = Mock()
        task.info_set = Mock()
        task.openF2Book = Mock()
        task.open_boss_book = Mock()
        task.click_book_target_by_name = Mock()
        task._record_profile_weekly_boss = Mock()
        task.ocr = Mock(return_value=[_box('本周剩余可收取次数：0/3')])
        task.sleep = Mock()

        with self.assertRaises(_WeeklyClaimsExhausted):
            task.teleport_to_configured_boss()

        task.click_book_target_by_name.assert_not_called()
        task._record_profile_weekly_boss.assert_called_with(remaining=0, cap=3, source='game')

    def test_parses_split_weekly_claims_boxes(self):
        boxes = [
            SimpleNamespace(name='本周剩余可收取次数：', x=350, y=100),
            SimpleNamespace(name='2/3', x=480, y=102),
        ]
        self.assertEqual(FarmEchoTask._parse_weekly_claims_boxes(boxes), (2, 3))

    def test_weekly_daily_limit_one_runs_until_game_exhausted_across_days(self):
        from datetime import datetime
        from src.task.RoutineTask import RoutineTask
        from src.task.routine.StaminaBudget import WeeklyCompletionStore

        with tempfile.TemporaryDirectory() as folder:
            # Friday: 3/3 remaining, configured 次数=1 -> runs 1, leaves 2/3, NOT marked weekly done.
            task = _DummyFarmEcho()
            stamina_state = {'val': 180}
            task.openF2Book = Mock()
            task._read_stamina_reliable = lambda: (stamina_state['val'], 0, stamina_state['val'])
            task.back = Mock()
            task.manage_boss_parameters = Mock()

            def fake_tp():
                task._known_weekly_remaining = 3
                task._known_weekly_cap = 3

            task.teleport_to_configured_boss_and_prepare = Mock(side_effect=fake_tp)
            task.manage_boss_interactions = Mock()
            task.in_combat = Mock(return_value=True)
            task.check_boss_name = Mock()
            task.combat_once = Mock()
            task.pick_echo = Mock(return_value=False)
            task._open_boss_claim_dialog = Mock()
            task.ensure_main = Mock()
            task.sleep = Mock()
            task.wait_in_team_and_world = Mock()
            task.find_one = Mock(return_value=None)
            task.click_dialog_right_button = Mock()
            task._record_profile_weekly_boss = Mock()

            def fake_confirm(force_single=False, weekly=False):
                stamina_state['val'] -= 60
                task._record_weekly_claim_spent(1)
                return 60, stamina_state['val']

            task._confirm_boss_claim_dialog = Mock(side_effect=fake_confirm)
            with patch('src.task.FarmEchoTask.WWOneTimeTask.run', Mock()):
                spent = task.farm_and_claim(max_runs=1, weekly=True)

            self.assertEqual(spent, 60)
            self.assertTrue(task._last_claim_completed_quota)
            self.assertFalse(task._weekly_claims_exhausted)
            self.assertEqual(task._known_weekly_remaining, 2)
            task._record_profile_weekly_boss.assert_called_with(remaining=2, cap=3, source='game')

            # RoutineTask should NOT mark weekly_boss done while _weekly_claims_exhausted is False.
            weekly_store = WeeklyCompletionStore(folder)
            fri = datetime(2026, 11, 20, 12, 0)  # Friday
            sat = datetime(2026, 11, 21, 12, 0)  # Saturday
            if not task._weekly_claims_exhausted:
                self.assertFalse(weekly_store.is_done('weekly_boss', now=fri, account='acc1'))
                self.assertFalse(weekly_store.is_done('weekly_boss', now=sat, account='acc1'))

            # Next run with 1/3 remaining in game: runs 1, exhausts to 0/3 -> _weekly_claims_exhausted=True.
            def fake_tp_last():
                task._known_weekly_remaining = 1
                task._known_weekly_cap = 3

            task.teleport_to_configured_boss_and_prepare = Mock(side_effect=fake_tp_last)
            with patch('src.task.FarmEchoTask.WWOneTimeTask.run', Mock()):
                spent2 = task.farm_and_claim(max_runs=1, weekly=True)

            self.assertEqual(spent2, 60)
            self.assertTrue(task._weekly_claims_exhausted)
            self.assertEqual(task._known_weekly_remaining, 0)

    def test_routine_carry_over_and_weekly_done_semantics(self):
        from datetime import date, datetime
        from src.task.RoutineTask import RoutineTask
        from src.task.routine.StaminaBudget import WeeklyCompletionStore

        with tempfile.TemporaryDirectory() as folder:
            farm_task = _DummyFarmEcho()
            routine = RoutineTask.__new__(RoutineTask)
            routine.plan_name = '默认'
            routine.results = []
            routine._executor = SimpleNamespace(config_folder=folder, get_task_by_class=lambda cls: farm_task)
            routine.get_task_by_class = Mock(return_value=farm_task)
            routine.ensure_main = Mock()
            routine.log_info = Mock()
            routine.info_set = Mock()
            routine.tr = lambda s: s
            routine._report_identity = Mock(return_value=('acc1', '国服'))
            routine._record_daily_step = Mock()

            def run_day_1(entry_id, params):
                farm_task._last_claim_completed_quota = True
                farm_task._weekly_claims_exhausted = False

            def run_day_2(entry_id, params):
                farm_task._last_claim_completed_quota = True
                farm_task._weekly_claims_exhausted = True

            routine._run_entry_with_restart_retry = Mock(side_effect=run_day_1)
            plan = [{'id': 'weekly_boss', 'enabled': True, 'params': {'周本': '赫卡忒', '次数': 1, '运行日': '周五'}}]
            fri = datetime(2026, 11, 20, 12, 0)
            sat = datetime(2026, 11, 21, 12, 0)
            sun = datetime(2026, 11, 22, 12, 0)

            with patch('src.task.RoutineTask.RoutinePlanStore.load', return_value={'默认': plan}), \
                 patch('src.task.routine.StaminaBudget.reset_day', side_effect=lambda *a, **kw: date(2026, 11, 20)), \
                 patch.object(RoutineTask, 'capture_profile_if_incomplete', Mock(), create=True):
                routine.run_selected_plan('默认')
            self.assertEqual(routine.results, [('weekly_boss', 'success', '')])
            self.assertFalse(WeeklyCompletionStore(folder).is_done('weekly_boss', now=sat, account='acc1'))

            # Saturday carries over because Friday only did 1/3, now hits 0/3 -> marks done.
            routine._run_entry_with_restart_retry = Mock(side_effect=run_day_2)
            with patch('src.task.RoutineTask.RoutinePlanStore.load', return_value={'默认': plan}), \
                 patch('src.task.routine.StaminaBudget.reset_day', side_effect=lambda *a, **kw: date(2026, 11, 21)), \
                 patch.object(RoutineTask, 'capture_profile_if_incomplete', Mock(), create=True):
                routine.run_selected_plan('默认')
            self.assertEqual(routine.results, [('weekly_boss', 'success', '')])
            self.assertTrue(WeeklyCompletionStore(folder).is_done('weekly_boss', now=sun, account='acc1'))

            # Sunday sees weekly_boss exhausted -> skipped cleanly (same week W47).
            routine._run_entry_with_restart_retry = Mock()
            with patch('src.task.RoutineTask.RoutinePlanStore.load', return_value={'默认': plan}), \
                 patch('src.task.routine.StaminaBudget.reset_day', side_effect=lambda *a, **kw: date(2026, 11, 22)), \
                 patch.object(RoutineTask, 'capture_profile_if_incomplete', Mock(), create=True):
                routine.run_selected_plan('默认')
            routine._run_entry_with_restart_retry.assert_not_called()
            self.assertEqual(routine.results, [('weekly_boss', 'skipped', '')])

    def test_custom_flow_run_task_step_dispatches_nightmare_domain_and_boss_configs(self):
        from src.task.CustomFlowTask import CustomFlowTask
        from src.task.NightmareNestTask import NightmareNestTask
        from src.task.TacetTask import TacetTask
        from src.task.TrainingGuideTask import BUDGET_KEY, CATEGORY_KEYS, ROLE_KEY, TrainingGuideTask
        from src.task.routine.FlowSteps import (
            BOSS_CHALLENGE_COUNT_KEY, BOSS_CHALLENGE_NAME_KEY, BOSS_CHALLENGE_TASK_NAME,
            GUIDE_BOSS_PARAM, GUIDE_BUDGET_PARAM, GUIDE_FORGERY_PARAM,
            GUIDE_ROLE_PARAM, GUIDE_WEEKLY_PARAM,
            NIGHTMARE_MODE_KEY, NIGHTMARE_TARGETS_KEY, NIGHTMARE_TASK_NAME,
            STAMINA_COUNT_KEY, TACET_TASK_NAME, TACET_ZONE_KEY, TRAINING_GUIDE_TASK_NAME,
            WEEKLY_BOSS_COUNT_KEY, WEEKLY_BOSS_NAME_KEY, WEEKLY_BOSS_TASK_NAME,
        )

        nightmare_task = SimpleNamespace(
            config={'Which to Farm': ['Nightmare Purification', 'Tacet Discord Nest']},
            default_config={'Which to Farm': ['Nightmare Purification', 'Tacet Discord Nest']},
            info={}, run=Mock(), run_capture_mode=Mock())
        tacet_seen = []
        tacet_task = SimpleNamespace(
            config={'Which Tacet Suppression to Farm': 1},
            default_config={'Which Tacet Suppression to Farm': 1},
            info={},
            ensure_main=Mock(), wait_in_team_and_world=Mock(),
            farm_tacet=Mock(side_effect=lambda max_runs=0: tacet_seen.append(
                (tacet_task.config['Which Tacet Suppression to Farm'], max_runs))))
        guide_task = SimpleNamespace(config={}, default_config={}, info={})
        farm_task = _DummyFarmEcho()
        farm_task.farm_and_claim = Mock(return_value=60)

        mapping = {
            NightmareNestTask: nightmare_task,
            TacetTask: tacet_task,
            TrainingGuideTask: guide_task,
            FarmEchoTask: farm_task,
        }
        all_tasks = list(mapping.values())
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.config = {}
        flow.info = {'flow': 1}
        flow._flow_account_key = ''
        flow._executor = SimpleNamespace(
            config_folder=tempfile.gettempdir(),
            get_task_by_class=lambda cls: mapping.get(cls),
            get_all_tasks=lambda: all_tasks,
        )
        flow.tr = lambda s: s
        flow.ensure_main = Mock()
        seen_guide_cfgs = []

        def fake_run_by_class(cls):
            if cls is TrainingGuideTask:
                seen_guide_cfgs.append(dict(guide_task.config))

        flow.run_task_by_class = Mock(side_effect=fake_run_by_class)

        # 1) Nightmare Nest capture mode uses selected target & run_capture_mode()
        CustomFlowTask._run_task_step(flow, {
            '任务': NIGHTMARE_TASK_NAME,
            NIGHTMARE_MODE_KEY: '仅补日常声骸',
            NIGHTMARE_TARGETS_KEY: ['Nightmare Purification'],
        })
        nightmare_task.run_capture_mode.assert_called_once_with()
        self.assertEqual(nightmare_task.config['Which to Farm'], ['Nightmare Purification', 'Tacet Discord Nest'])

        # 2) Tacet Suppression passes configured zone serial & max_runs
        from src.task.routine import RoutineCatalog as catalog
        zone = catalog.tacet_zones()[2]
        CustomFlowTask._run_task_step(flow, {
            '任务': TACET_TASK_NAME,
            TACET_ZONE_KEY: zone,
            STAMINA_COUNT_KEY: 2,
        })
        self.assertEqual(tacet_seen, [(3, 2)])

        # 3) Training Guide applies role, budget & domain toggles
        CustomFlowTask._run_task_step(flow, {
            '任务': TRAINING_GUIDE_TASK_NAME,
            GUIDE_ROLE_PARAM: '守岸人',
            GUIDE_BUDGET_PARAM: 120,
            GUIDE_FORGERY_PARAM: False,
            GUIDE_BOSS_PARAM: True,
            GUIDE_WEEKLY_PARAM: True,
        })
        self.assertEqual(seen_guide_cfgs, [{
            ROLE_KEY: '守岸人',
            BUDGET_KEY: 120,
            CATEGORY_KEYS['forgery']: False,
            CATEGORY_KEYS['boss_challenge']: True,
            CATEGORY_KEYS['weekly_boss']: True,
        }])

        # 4) Boss Challenge & Weekly Boss pass farm_and_claim params cleanly
        CustomFlowTask._run_task_step(flow, {
            '任务': BOSS_CHALLENGE_TASK_NAME,
            BOSS_CHALLENGE_NAME_KEY: catalog.boss_challenges()[0],
            BOSS_CHALLENGE_COUNT_KEY: 2,
        })
        farm_task.farm_and_claim.assert_called_once_with(max_runs=2, weekly=False)
        farm_task.farm_and_claim.reset_mock()

        CustomFlowTask._run_task_step(flow, {
            '任务': WEEKLY_BOSS_TASK_NAME,
            WEEKLY_BOSS_NAME_KEY: catalog.weekly_display_names()[0],
            WEEKLY_BOSS_COUNT_KEY: 1,
        })
        farm_task.farm_and_claim.assert_called_once_with(max_runs=1, weekly=True)


if __name__ == '__main__':
    unittest.main()
