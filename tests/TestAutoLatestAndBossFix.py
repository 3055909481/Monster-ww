"""Tests for auto-latest unlocked domain selection, boss echo pickup, and result stamina OCR."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, '.')

from Mon import og
from Mon.task.exceptions import WaitFailedException
from src.char.BaseChar import BaseChar, StuckCharTurnException, SwitchPriority
from src.task.BaseCombatTask import BaseCombatTask, ClaimRewardException
from src.task.BaseWWTask import BaseWWTask
from src.task.DailyTask import DailyTask
from src.task.DomainTask import AUTO_LATEST_DOMAIN_KEY, DomainNotFoundException
from src.task.FarmEchoTask import FarmEchoTask
from src.task.ForgeryTask import ForgeryTask
from src.task.SimulationTask import SimulationTask
from src.task.TacetTask import TacetTask
from src.task.routine import RoutineCatalog as catalog
from src.task.routine.FlowSteps import (
    DOMAIN_REGION_KEY, FORGERY_TASK_NAME, FORGERY_WEAPON_KEY,
    SIMULATION_MATERIAL_KEY, SIMULATION_TASK_NAME, TACET_TASK_NAME,
    TACET_ZONE_KEY, WEEKLY_BOSS_NAME_KEY, WEEKLY_BOSS_TASK_NAME,
    ENTRIES_BY_ID as FLOW_ENTRIES,
)
from src.task.routine.RoutinePlans import (
    AUTO_LATEST_STEP_KEY, ENTRIES_BY_ID as ROUTINE_ENTRIES,
)


def _box(name, x, y, w=60, h=24):
    return SimpleNamespace(name=name, x=x, y=y, width=w, height=h)


def _init_real_task(cls):
    fake_exec = SimpleNamespace(
        config_folder='',
        scene=None,
        text_fix={},
        global_config=SimpleNamespace(get_config=lambda *a, **kw: {}),
        device_manager=None,
    )
    return cls(fake_exec, SimpleNamespace())


class _DummyBookTask(BaseWWTask):
    width = 1280
    height = 720

    def __init__(self, pages, wait_results=None):
        self._executor = None
        self.pages = list(pages)
        self.page_idx = 0
        self.wait_results = list(wait_results or [True])
        self.clicks = []
        self.clicked_boxes = []
        self.reopened = []
        self.logs = []
        self.next_frame = lambda: None
        self.draw_boxes = lambda *a, **kw: None
        self.sleep = lambda *a, **kw: None
        self.log_info = lambda msg, *a, **kw: self.logs.append(('info', msg))
        self.log_warning = lambda msg, *a, **kw: self.logs.append(('warn', msg))
        self.tr = lambda s: s
        self.ocr = self._mock_ocr
        self.scroll_relative = self._mock_scroll_relative

    def _mock_ocr(self, *args, **kwargs):
        left = args[0]
        if kwargs.get('match') is not None:
            return []
        current_names, current_actions = self.pages[min(self.page_idx, len(self.pages) - 1)]
        if abs(left - 0.36) < 0.05:
            return current_names
        if abs(left - 0.86) < 0.05:
            return current_actions
        return []

    def _mock_scroll_relative(self, *args, **kwargs):
        if self.page_idx + 1 < len(self.pages):
            self.page_idx += 1

    def click(self, box, **kwargs):
        self.clicks.append(getattr(box, 'name', str(box)))

    def click_box(self, box, **kwargs):
        self.clicked_boxes.append(getattr(box, 'name', str(box)))
        if self.page_idx + 1 < len(self.pages):
            self.page_idx += 1

    def scroll_relative_unused(self, *args, **kwargs):
        pass

    def wait_after_book_click(self):
        return self.wait_results.pop(0) if self.wait_results else True

    def open_boss_book(self, category):
        self.reopened.append(category)

    def _reopen_book_category_after_map(self, category):
        self.reopened.append(category)


class _DummyResultScreenFarmEcho(FarmEchoTask):
    def __init__(self):
        self._executor = None
        self.config = {
            'Teleport to Boss': 'Weekly Challenge',
            'Boss': 'Other',
            'Echo Pickup Method': 'Walk',
        }
        self._in_realm = True
        self.stamina_calls = 0
        self.tr = lambda s: s
        self.sleep = lambda *a, **kw: None
        self.info_incr = lambda *a, **kw: None
        self.report_stamina_used = lambda *a, **kw: None
        self._record_profile_stamina = lambda *a, **kw: None
        self._record_weekly_claim_spent = lambda *a, **kw: None
        self.send_key = lambda *a, **kw: None
        self.click_dialog_right_button = lambda: setattr(self, '_dialog_closed', True)
        self._dialog_closed = False
        self.wait_until = lambda pred, **kw: pred()
        self.in_team_and_world = lambda **kw: False
        self._boss_result_buttons = lambda: [_box('退出副本', 400, 610), _box('重新挑战', 760, 610)]
        self.find_one = lambda *a, **kw: None

    def _has_any_claim_dialog(self):
        return not self._dialog_closed

    def _read_stamina_reliable(self, retries=3):
        self.stamina_calls += 1
        if self.stamina_calls > 1:
            raise AssertionError('_read_stamina_reliable must not be called on 挑战成功 screen')
        return (224, 0, 224)

    def ocr(self, left, top, right, bottom, **kwargs):
        if abs(left - 0.25) < 0.05:
            return [_box('领取奖励需消耗60点结晶波片', 500, 380)]
        if abs(left - 0.50) < 0.05 and abs(top - 0.86) < 0.05:
            return [_box('剩余164', 760, 645)]
        return []


class TestAutoLatestAndBossFix(unittest.TestCase):

    def test_click_latest_direct_challenge_skips_go_and_expands_collapsed_region(self):
        page0 = (
            [_box('梦州Boss', 470, 220), _box('黎那汐塔', 475, 290), _box('今州', 475, 350)],
            [_box('前往', 1150, 220)],
        )
        page1 = (
            [_box('梦州Boss', 470, 220), _box('黎那汐塔', 475, 290), _box('黎那汐塔周本', 560, 340)],
            [_box('前往', 1150, 220), _box('直接挑战', 1150, 340)],
        )
        task = _DummyBookTask([page0, page1], wait_results=[True])
        picked = task.click_latest_direct_challenge_in_book('zhange', region_names=['黎那汐塔', '今州'])
        self.assertEqual(picked, '黎那汐塔周本')
        self.assertEqual(task.clicked_boxes, ['黎那汐塔'])
        self.assertEqual(task.clicks, ['直接挑战'])

    def test_click_latest_excludes_map_redirect_and_raises_when_none(self):
        page = (
            [_box('伪作直接行', 560, 220), _box('备选周本', 560, 300)],
            [_box('直接挑战', 1150, 220), _box('直接挑战', 1150, 300)],
        )
        task = _DummyBookTask([page], wait_results=[False, True])
        picked = task.click_latest_direct_challenge_in_book('zhange', region_names=[])
        self.assertEqual(picked, '备选周本')
        self.assertEqual(task.reopened, ['zhange'])

        locked_task = _DummyBookTask([([_box('锁定副本', 560, 220)], [_box('前往', 1150, 220)])])
        with self.assertRaises(DomainNotFoundException):
            locked_task.click_latest_direct_challenge_in_book('wuyin', region_names=[])

    def test_click_region_domain_in_book_rejects_map_redirect(self):
        locked = _DummyBookTask([
            ([_box('梦州', 475, 220), _box('星炬之剑', 560, 280)], [_box('前往', 1150, 280)]),
        ])
        with self.assertRaises(DomainNotFoundException):
            locked.click_region_domain_in_book(
                'ningsu', '瑾珑·梦州', 1, 20, [5, 5, 5, 5],
                target_names=('星炬',), region_names=catalog.forgery_region_names(),
            )
        self.assertEqual(locked.clicks, [])

    def test_simulation_and_forgery_auto_and_toggle_fallback(self):
        sim = SimulationTask.__new__(SimulationTask)
        sim.config = {
            'Region Selection': '自动',
            'Material Selection': 'Shell Credit',
            AUTO_LATEST_DOMAIN_KEY: False,
        }
        tried = []

        def fake_sim_tp(sel, reg):
            tried.append((sel, reg))
            if reg in ('新联邦', '瑾珑·梦州', '索拉里斯之极·拉海洛'):
                raise DomainNotFoundException('前往')

        sim.teleport_into_domain = fake_sim_tp
        sim.farm_domain_with_recovery_loop = lambda must_use, fn, max_runs=0: fn()
        sim.tr = lambda s: s
        sim.log_info = lambda *a, **kw: None
        sim.log_warning = lambda *a, **kw: None
        sim.farm_simulation()
        self.assertEqual([r for _, r in tried], ['新联邦', '瑾珑·梦州', '索拉里斯之极·拉海洛', '黎那汐塔'])

        forg = ForgeryTask.__new__(ForgeryTask)
        forg.total_number = 20
        forg.config = {
            'Region Selection': '瑾珑·梦州',
            'Which Forgery Challenge to Farm': 1,
            'Weapon Type': '长刃',
            AUTO_LATEST_DOMAIN_KEY: True,
        }
        f_tried = []

        def fake_forg_tp(num, daily):
            f_tried.append(num)
            if num <= 10:
                raise DomainNotFoundException('map locked')

        forg.teleport_into_domain = fake_forg_tp
        forg.farm_domain_with_recovery_loop = lambda must_use, fn, max_runs=0: fn()
        forg.tr = lambda s: s
        forg.log_info = lambda *a, **kw: None
        forg.log_warning = lambda *a, **kw: None
        forg.farm_forgery()
        self.assertEqual(f_tried, [3, 8, 13])

    def test_tacet_and_weekly_auto_latest_config_wiring(self):
        tacet = _init_real_task(TacetTask)
        self.assertIn(catalog.AUTO_LATEST_OPTION, tacet.config_type['Tacet Suppression Selection']['options'])
        self.assertIn(AUTO_LATEST_DOMAIN_KEY, tacet.default_config)

        tacet_mock = TacetTask.__new__(TacetTask)
        tacet_mock.stamina_once = 60
        tacet_mock.config = {
            'Tacet Suppression Selection': catalog.BY_SERIAL_OPTION,
            'Which Tacet Suppression to Farm': 1,
            AUTO_LATEST_DOMAIN_KEY: True,
        }
        tacet_mock.openF2Book = Mock()
        tacet_mock.get_stamina = Mock(side_effect=[(240, 0, 240), (0, 0, 0)])
        tacet_mock.open_boss_book = Mock()
        tacet_mock.click_latest_direct_challenge_in_book = Mock(side_effect=DomainNotFoundException('none'))
        tacet_mock.info_incr = Mock()
        tacet_mock.sleep = Mock()
        with self.assertRaises(DomainNotFoundException):
            tacet_mock.farm_tacet(max_runs=1)
        tacet_mock.click_latest_direct_challenge_in_book.assert_called_once()

        echo = _init_real_task(FarmEchoTask)
        self.assertIn(catalog.AUTO_LATEST_OPTION, echo.config_type['Weekly Boss Selection']['options'])
        self.assertIn('Auto Select Latest Weekly Boss', echo.default_config)

        echo_mock = FarmEchoTask.__new__(FarmEchoTask)
        echo_mock._executor = None
        echo_mock.total_weekly_number = 9
        echo_mock.total_boss_number = 20
        echo_mock.nightmare_structure = [5, 10]
        echo_mock.tr = lambda s: s
        echo_mock.config = {
            'Teleport to Boss': 'Weekly Challenge',
            'Weekly Boss Selection': catalog.AUTO_LATEST_OPTION,
            'Auto Select Latest Weekly Boss': False,
        }
        echo_mock.ensure_main = Mock()
        echo_mock.info_set = Mock()
        echo_mock.openF2Book = Mock()
        echo_mock.open_boss_book = Mock()
        echo_mock._sync_weekly_claims_from_screen = Mock(return_value=(3, 3))
        echo_mock.click_latest_direct_challenge_in_book = Mock(side_effect=DomainNotFoundException('no weekly'))
        with self.assertRaises(DomainNotFoundException):
            echo_mock.teleport_to_configured_boss_and_prepare()

    def test_daily_routine_and_flow_expose_auto_and_switches(self):
        daily = _init_real_task(DailyTask)
        self.assertIn('Auto Select Latest Tacet', daily.default_config)
        self.assertIn('Auto Select Latest Forgery', daily.default_config)
        self.assertIn('Auto Select Latest Simulation', daily.default_config)
        self.assertIn('Auto Select Latest Tacet', daily.config_type['Which to Farm']['sub_configs']['Tacet Suppression'])
        self.assertIn('Forgery Region', daily.config_type['Which to Farm']['sub_configs']['Forgery Challenge'])
        self.assertIn('Auto Select Latest Simulation', daily.config_type['Which to Farm']['sub_configs']['Simulation Challenge'])
        self.assertIn('自动', daily.config_type['Region Selection']['options'])

        for eid in ('simulation', 'forgery', 'tacet', 'weekly_boss'):
            entry = ROUTINE_ENTRIES[eid]
            self.assertIn(AUTO_LATEST_STEP_KEY, entry.default_config)
            self.assertFalse(entry.default_config[AUTO_LATEST_STEP_KEY])

        rt_sub = FLOW_ENTRIES['run_task'].config_type['任务']['sub_configs']
        for name in (TACET_TASK_NAME, FORGERY_TASK_NAME, SIMULATION_TASK_NAME, WEEKLY_BOSS_TASK_NAME):
            self.assertIn(AUTO_LATEST_STEP_KEY, rt_sub[name])
        self.assertIn('自动', FLOW_ENTRIES['run_task'].config_type[TACET_ZONE_KEY]['options'])
        self.assertIn('自动', FLOW_ENTRIES['run_task'].config_type[DOMAIN_REGION_KEY]['options'])
        self.assertIn('自动', FLOW_ENTRIES['run_task'].config_type[WEEKLY_BOSS_NAME_KEY]['options'])

        sim_cfg = catalog.simulation_runtime_config('自动', 'Shell Credit', auto_latest=False)
        self.assertTrue(sim_cfg[AUTO_LATEST_DOMAIN_KEY])
        forg_cfg = catalog.forgery_runtime_config('瑾珑·今州', '长刃', auto_latest=True)
        self.assertTrue(forg_cfg[AUTO_LATEST_DOMAIN_KEY])
        tacet_cfg = catalog.tacet_runtime_config('自动', auto_latest=False)
        self.assertTrue(tacet_cfg[AUTO_LATEST_DOMAIN_KEY])
        weekly_cfg = catalog.weekly_runtime_config('赫卡忒', auto_latest=True)
        self.assertTrue(weekly_cfg['Auto Select Latest Weekly Boss'])

    def test_farm_and_claim_absorbs_echo_before_opening_claim_dialog(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task._executor = SimpleNamespace(
            method=SimpleNamespace(width=1280, height=720),
            get_task_by_class=lambda cls: SimpleNamespace(run=lambda: None),
        )
        task.config = {
            'Teleport to Boss': 'Boss Challenge',
            'Boss': 'Other',
            'Echo Pickup Method': 'Walk',
        }
        task.info = {}
        task._has_treasure = False
        task._in_realm = False
        task._just_entered_boss_realm = False
        task._claim_rewards = False
        task._weekly_claims_exhausted = False
        task._last_claim_completed_quota = False
        task.is_revived = False
        order = []
        task.tr = lambda s: s
        task.sleep = lambda *a, **kw: None
        task.log_info = lambda *a, **kw: None
        task.info_set = lambda *a, **kw: None
        task.info_incr = lambda *a, **kw: None
        task.ensure_main = lambda **kw: None
        task.incr_drop = lambda d: order.append(('incr_drop', d))
        task.init_parameters = lambda: None
        task.reset_combat_state = lambda *a, **kw: None
        task.reset_to_false = lambda *a, **kw: None
        task.openF2Book = lambda *a, **kw: None
        task.get_stamina = lambda: (180, 0, 180)
        task.back = lambda *a, **kw: None
        task._has_stamina_for_boss = lambda **kw: True
        task.teleport_to_configured_boss_and_prepare = lambda: None
        task.manage_boss_interactions = lambda: None
        task.go_to_boss_minimap = lambda: None
        task.check_boss_name = lambda: None
        task.in_combat = lambda: False
        task.combat_once = lambda **kw: order.append(('combat', None))
        task.pick_echo = lambda: (order.append(('pick_echo', None)), False)[1]
        task.middle_click = lambda **kw: order.append(('middle_click', None))
        task.walk_find_echo = lambda: (order.append(('walk_find_echo', None)), True)[1]
        task._open_boss_claim_dialog = lambda: order.append(('open_claim', None))
        task._confirm_boss_claim_dialog = lambda **kw: (60, 120)
        task._make_sure_in_world = lambda: order.append(('exit_world', None))

        task.farm_and_claim(max_runs=1, weekly=False)
        self.assertEqual(
            [item[0] for item in order],
            ['combat', 'pick_echo', 'middle_click', 'walk_find_echo', 'incr_drop', 'open_claim'],
        )

    def test_confirm_boss_claim_reads_result_screen_remaining_without_wait_ocr_timeout(self):
        task = _DummyResultScreenFarmEcho()
        used, remaining = task._confirm_boss_claim_dialog(force_single=True, weekly=True)
        self.assertEqual(used, 60)
        self.assertEqual(remaining, 164)
        self.assertEqual(task.stamina_calls, 1)

    def test_open_boss_claim_dialog_retries_walk_after_misplaced_f_prompt(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task._executor = None
        task.tr = lambda s: s
        task.sleep = lambda *a, **kw: None
        task.scroll_relative = lambda *a, **kw: None
        state = {'walks': 0, 'dialog': False}

        task._has_any_claim_dialog = lambda: state['dialog']
        task.find_treasure_icon = lambda: _box('treasure', 600, 300)
        task.find_f_with_claim_text = lambda: state['walks'] >= 2
        task.find_f_with_text = lambda: True

        def fake_walk(*a, **kw):
            state['walks'] += 1

        task.walk_to_box = Mock(side_effect=fake_walk)
        task.wait_until = lambda pred, **kw: pred()

        def fake_send_key(k, **kw):
            if k == 'f' and state['walks'] >= 2:
                state['dialog'] = True

        task.send_key = fake_send_key
        task._open_boss_claim_dialog()
        self.assertTrue(state['dialog'])
        self.assertEqual(task.walk_to_box.call_count, 2)

    def test_walk_to_treasure_raises_descriptive_error_and_tacet_skips_redundant_f2(self):
        tacet = TacetTask.__new__(TacetTask)
        tacet._executor = SimpleNamespace(config_folder='', get_task_by_class=lambda cls: None)
        tacet.stamina_once = 60
        tacet._routine_wait_stamina = True
        tacet._routine_stamina_gap = 10
        tacet._routine_stamina_single_run = True
        tacet.tr = lambda s: s
        tacet.log_info = Mock()
        tacet.find_challenge_failed_exit = lambda: None
        tacet.find_treasure_icon = lambda: None
        tacet.find_f_with_claim_text = lambda: None
        tacet.find_f_with_text = lambda: None
        tacet.in_combat = lambda: False
        tacet.walk_to_box = Mock(side_effect=WaitFailedException())
        with self.assertRaises(RuntimeError) as ctx:
            tacet.walk_to_treasure()
        self.assertIn('timed out', str(ctx.exception))

        # With real use_stamina leaving 47 stamina (short by 13 > 10+1), skip reopening F2.
        tacet.config = {'Which Tacet Suppression to Farm': 1}
        tacet.info_incr = Mock()
        tacet.report_stamina_used = Mock()
        tacet._record_profile_stamina = Mock()
        tacet.sleep = Mock()
        tacet.openF2Book = Mock()
        tacet.open_boss_book = Mock()
        tacet.teleport_to_tacet = Mock()
        tacet.click_team_challenge = Mock()
        tacet.wait_in_team_and_world = Mock()
        tacet.combat_once = Mock()
        tacet.walk_to_treasure = Mock()
        tacet.pick_f = Mock()
        tacet.has_claim_stamina = Mock(return_value=True)
        tacet.click_relative = Mock()
        tacet.click_dialog_left_button = Mock()
        tacet.click_dialog_right_button = Mock()
        tacet.wait_feature = Mock(return_value=False)
        tacet.back = Mock()
        readings = iter([(107, 0, 107), (107, 0, 107)])
        tacet.get_stamina = Mock(side_effect=lambda: next(readings, (47, 0, 47)))
        spent = tacet.farm_tacet(max_runs=0)
        self.assertEqual(spent, None)
        self.assertEqual(tacet.openF2Book.call_count, 1)

    def test_dual_main_dps_avoids_immediate_ping_pong_when_support_locked(self):
        combat = BaseCombatTask.__new__(BaseCombatTask)
        c1 = SimpleNamespace(
            index=0, is_main_dps=True, is_sub_dps=False, is_healer=False,
            buff_time=0, last_buff_time=-1, last_switch_in_time=10.0, last_switch_time=10.0,
            has_buff=lambda: False, healer_full_con_switch_locked=lambda: False,
            get_switch_priority=lambda **kw: SwitchPriority.NORMAL,
            time_elapsed_accounting_for_freeze=lambda t: 0.5,
            char_type=SimpleNamespace(value='MainDps'),
        )
        c2 = SimpleNamespace(
            index=1, is_main_dps=True, is_sub_dps=False, is_healer=False,
            buff_time=0, last_buff_time=-1, last_switch_in_time=5.0, last_switch_time=5.0,
            has_buff=lambda: False, healer_full_con_switch_locked=lambda: False,
            get_switch_priority=lambda **kw: SwitchPriority.NORMAL,
            time_elapsed_accounting_for_freeze=lambda t: 5.5,
            char_type=SimpleNamespace(value='MainDps'),
        )
        locked_healer = SimpleNamespace(
            index=2, is_main_dps=False, is_sub_dps=False, is_healer=True,
            buff_time=28, last_buff_time=1.0, last_switch_in_time=1.0, last_switch_time=1.0,
            last_full_con_switch_time=8.0, HEALER_FULL_CON_SWITCH_LOCKOUT=14,
            has_buff=lambda: True, healer_full_con_switch_locked=lambda: True,
            get_switch_priority=lambda **kw: SwitchPriority.NORMAL,
            time_elapsed_accounting_for_freeze=lambda t: 9.5 if t == 1.0 else 2.5,
            char_type=SimpleNamespace(value='Healer'),
        )
        combat.chars = [c1, c2, locked_healer]
        combat.support_chain_without_intro = 0
        chosen = combat._choose_switch_target(c1, has_intro=False)
        self.assertIs(chosen, c1)

    def test_farm_and_claim_resumes_combat_when_boss_still_in_combat_before_claim(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task._executor = SimpleNamespace(
            config_folder='',
            get_task_by_class=lambda cls: SimpleNamespace(run=lambda: None),
            method=SimpleNamespace(width=1280, height=720),
        )
        task.tr = lambda s: s
        task.config = {
            'Teleport to Boss': 'Weekly Challenge',
            'Which Boss Challenge to Teleport': 1,
            'Which Weekly Boss to Teleport': 1,
            'Boss': 'Other',
            'Use Liberation': True,
        }
        task.info = {}
        task.start_time = 0
        task._in_realm = True
        task._in_combat = False
        task.is_revived = False
        task._has_treasure = False
        task._claim_rewards = False
        task._known_weekly_remaining = 3
        task._known_weekly_cap = 3
        task._weekly_claims_exhausted = False
        task._last_claim_completed_quota = False
        task.scene = SimpleNamespace(reset_abyss_start=lambda: None, set_not_in_combat=lambda: None)
        task.reset_combat_state = lambda *a, **kw: None
        task.sleep = lambda *a, **kw: None
        task.info_incr = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.manage_boss_parameters = Mock()
        task.openF2Book = Mock()
        task._read_stamina_reliable = Mock(return_value=(120, 0, 120))
        task.teleport_to_configured_boss_and_prepare = Mock(
            side_effect=lambda: setattr(task, '_in_realm', True)
        )
        task.middle_click = Mock()
        task.go_to_boss_minimap = Mock()
        task.check_boss_name = Mock()

        combat_calls = []

        def fake_combat_once(**kw):
            combat_calls.append(kw)
            # Round 1 ends prematurely while boss is still alive; round 2 finishes it.
            task._in_combat = len(combat_calls) == 1

        task.combat_once = fake_combat_once
        task._pickup_boss_echo = Mock(return_value=False)
        task._has_any_claim_dialog = Mock(side_effect=lambda: len(combat_calls) >= 2)
        task.find_treasure_icon = Mock(return_value=None)
        task.find_f_with_claim_text = Mock(return_value=None)
        task.in_combat = Mock(side_effect=lambda: task._in_combat)
        task.wait_until = lambda pred, **kw: pred()
        task._confirm_boss_claim_dialog = Mock(return_value=(60, 60))
        task._boss_result_buttons = Mock(return_value=None)
        task.ensure_main = Mock()

        spent = task.farm_and_claim(max_runs=1, weekly=True)
        self.assertEqual(spent, 60)
        self.assertEqual(len(combat_calls), 2)
        self.assertEqual(combat_calls[1]['wait_combat_time'], 0)

    def test_walk_find_echo_skips_pick_f_when_combat_resumed(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task._in_combat = True
        task.absorb_echo_text = lambda: 'absorb'
        task.walk_until_f = Mock(return_value=True)
        task.pick_f = Mock(return_value=True)
        self.assertFalse(task.walk_find_echo())
        task.pick_f.assert_not_called()

    def test_click_liberation_stuck_retry_loop_aborts_and_switches_char(self):
        fake_task = SimpleNamespace(
            use_liberation=True,
            in_liberation=False,
            has_cd=lambda name: False,
            send_key=lambda *a, **kw: None,
            wait_until=lambda *a, **kw: False,
            next_frame=lambda: None,
            get_liberation_key=lambda: 'r',
            check_combat=Mock(),
        )
        char = BaseChar(fake_task, 0, char_name='Aemeath')
        char.liberation_available = lambda: False

        clock = {'t': 100.0}
        with patch('src.char.BaseChar.time.monotonic', side_effect=lambda: clock['t']):
            self.assertFalse(char.click_liberation())
            clock['t'] = 102.0
            with patch.object(char, '_lib_fail_streak_start', 100.0), patch.object(char, '_lib_fail_last', 101.8):
                # Still in combat at 2s; check_combat called cleanly, returns False.
                self.assertFalse(char.click_liberation())
                fake_task.check_combat.assert_called()
            clock['t'] = 108.5
            with patch.object(char, '_lib_fail_streak_start', 100.0), patch.object(char, '_lib_fail_last', 108.3):
                with self.assertRaises(StuckCharTurnException):
                    char.click_liberation()

        # Verify BaseCombatTask.combat_once catches StuckCharTurnException and switches char.
        combat = BaseCombatTask.__new__(BaseCombatTask)
        combat.switch_healer_enabled = lambda: False
        combat.wait_in_team_and_world = Mock()
        combat.combat_end = Mock()
        combat.find_one = lambda *a, **kw: None
        combat.in_team = lambda: (True, 0, 1)
        combat._revive_on_combat_exit = Mock()
        combat.info = {}
        turns = {'n': 0}

        def stuck_perform():
            turns['n'] += 1
            raise StuckCharTurnException('stuck')

        switched = {'ok': False}
        cur_char = SimpleNamespace(
            perform=stuck_perform,
            switch_next_char=lambda: switched.__setitem__('ok', True),
        )
        combat.chars = [cur_char]
        combat.get_current_char = lambda **kw: cur_char
        combat.in_combat = lambda **kw: turns['n'] < 1
        combat.combat_once(wait_combat_time=0, raise_if_not_found=False)
        self.assertTrue(switched['ok'])

    def test_liberation_fail_streak_survives_slow_check_combat(self):
        clock = {'t': 100.0}

        def slow_check_combat():
            clock['t'] += 0.9

        fake_task = SimpleNamespace(
            use_liberation=True,
            in_liberation=False,
            has_cd=lambda name: False,
            send_key=lambda *a, **kw: None,
            wait_until=lambda *a, **kw: False,
            next_frame=lambda: None,
            get_liberation_key=lambda: 'r',
            check_combat=slow_check_combat,
        )
        char = BaseChar(fake_task, 0, char_name='Aemeath')

        with patch('src.char.BaseChar.time.monotonic', side_effect=lambda: clock['t']):
            char._record_liberation_failure()
            self.assertEqual(char._lib_fail_streak_start, 100.0)
            clock['t'] = 102.0  # check_combat runs and advances clock by 0.9s -> 102.9
            char._record_liberation_failure()
            self.assertEqual(char._lib_fail_streak_start, 100.0)
            self.assertAlmostEqual(char._lib_fail_last, 102.9)
            # Next call arrives 0.2s later (103.1): must NOT reset streak!
            clock['t'] = 103.1
            char._record_liberation_failure()  # advances clock by 0.9s -> 104.0
            self.assertEqual(char._lib_fail_streak_start, 100.0)
            self.assertAlmostEqual(char._lib_fail_last, 104.0)
            clock['t'] = 105.5
            char._record_liberation_failure()  # -> 106.4
            clock['t'] = 107.5  # gap 1.1s <= 2.0s; slow check_combat pushes past 108.0 -> aborts turn
            with self.assertRaises(StuckCharTurnException):
                char._record_liberation_failure()

    def test_auto_combat_catches_stuck_char_turn_and_switches_char(self):
        from src.task.AutoCombatTask import AutoCombatTask

        task = AutoCombatTask.__new__(AutoCombatTask)
        task.config = {'Use Liberation': True}
        task.scene = SimpleNamespace(in_team=lambda *a, **kw: True)
        task.in_team_and_world = lambda: True
        task.in_world = lambda: True
        task.warm_up_char_features = Mock()
        task.switch_healer = Mock()
        task.combat_end = Mock()
        task.reset_auto_combat = Mock()
        task.NO_PROGRESS_SECONDS = 20.0

        switched = {'ok': False}
        turns = {'n': 0}

        def perform():
            turns['n'] += 1
            if turns['n'] == 1:
                raise StuckCharTurnException('stuck')

        cur_char = SimpleNamespace(
            perform=perform,
            switch_next_char=lambda: switched.__setitem__('ok', True),
            last_liberation=0,
            last_res=0,
            last_echo=0,
            is_current_char=True,
        )
        task.get_current_char = lambda **kw: cur_char
        task.in_combat = Mock(side_effect=[True, True, False])
        self.assertTrue(task.run_auto_combat())
        self.assertTrue(switched['ok'])
        self.assertEqual(turns['n'], 2)
        task.combat_end.assert_called_once()
        task.reset_auto_combat.assert_not_called()

    def test_nested_task_sleep_check_delegation_and_combat_once(self):
        from src.task.BaseCombatTask import NotInCombatException
        from src.task.BaseWWTask import delegate_sleep_check

        parent = BaseCombatTask.__new__(BaseCombatTask)
        parent._sleep_check_stack = []
        parent._delegating_sleep_check = False
        parent.sleep_check_interval = -1
        parent._in_combat = False
        parent.skip_combat_check = False

        child = BaseCombatTask.__new__(BaseCombatTask)
        child._sleep_check_stack = []
        child._delegating_sleep_check = False
        child.sleep_check_interval = 0.4
        child._in_combat = True
        child.skip_combat_check = False
        child.in_sleep_check = False
        child.next_frame = Mock()
        child.switch_healer_enabled = lambda: False
        child.wait_in_team_and_world = Mock()
        child.combat_end = Mock()
        child._revive_on_combat_exit = Mock()
        child.in_team = lambda: (True, 0, 1)
        child.find_one = lambda *a, **kw: None
        child.info = {}
        child._executor = SimpleNamespace(current_task=parent)

        # Simulated perform() triggers parent.sleep_check() (as TaskExecutor.sleep does).
        # Even though parent._in_combat is False, child's sleep_check runs, sees no combat,
        # and raises NotInCombatException out of perform() to end combat_once cleanly.
        child.in_combat = Mock(side_effect=[True, False])
        child.raise_not_in_combat = Mock(side_effect=NotInCombatException('sleep check not in combat'))

        def perform():
            self.assertEqual(parent.sleep_check_interval, 0.4)
            parent.sleep_check()

        cur_char = SimpleNamespace(perform=perform)
        child.chars = [cur_char]
        child.get_current_char = lambda **kw: cur_char

        child.combat_once(wait_combat_time=0, raise_if_not_found=False)
        child.raise_not_in_combat.assert_called_once_with('sleep check not in combat')
        child.combat_end.assert_called_once()
        self.assertEqual(parent.sleep_check_interval, -1)
        self.assertEqual(parent._sleep_check_stack, [])

        # Re-entrancy guard when child.in_sleep_check is True.
        child.sleep_check = Mock()
        child.in_sleep_check = True
        with delegate_sleep_check(parent, child):
            parent.sleep_check()
        child.sleep_check.assert_not_called()

    def test_named_tacet_zone_uses_ocr_lookup_instead_of_fixed_serial(self):
        from src.task.TacetTask import TacetTask, _tacet_target_names
        from src.task.routine import RoutineCatalog as catalog

        self.assertEqual(_tacet_target_names('沉心域无音区'), ('沉心域无音区', '沉心域'))
        self.assertEqual(_tacet_target_names('荒石高地无音区Ⅰ'), ('荒石高地无音区Ⅰ', '荒石高地Ⅰ'))

        tacet = TacetTask.__new__(TacetTask)
        tacet.stamina_once = 60
        tacet.info_incr = Mock()
        tacet.info_set = Mock()
        tacet.sleep = Mock()
        tacet.openF2Book = Mock()
        tacet.open_boss_book = Mock()
        tacet.get_stamina = Mock(return_value=(120, 0, 120))
        tacet._can_afford_with_backup = Mock(return_value=True)
        tacet._can_probe_attr = lambda name: name in ('ocr', 'scroll_relative')
        tacet.click_latest_direct_challenge_in_book = Mock(return_value='沉心域无音区')
        tacet.click_team_challenge = Mock(side_effect=RuntimeError('stop-after-select'))

        with self.assertRaises(RuntimeError) as ctx:
            tacet.farm_tacet(config={'Tacet Suppression Selection': '沉心域无音区'})
        self.assertEqual(str(ctx.exception), 'stop-after-select')
        tacet.click_latest_direct_challenge_in_book.assert_called_once_with(
            'wuyin',
            target_names=('沉心域无音区', '沉心域'),
            region_names=catalog.tacet_region_groups(),
        )
        tacet.info_set.assert_any_call('Teleport to Tacet Suppression', '沉心域无音区')

    def test_clear_tacet_nudges_forward_and_resumes_combat_on_treasure_timeout(self):
        tacet = TacetTask.__new__(TacetTask)
        tacet.combat_once = Mock()
        tacet.walk_to_treasure = Mock(side_effect=[RuntimeError('walk to treasure timed out'), None])
        tacet.find_challenge_failed_exit = Mock(return_value=None)
        tacet.in_realm = Mock(return_value=True)
        tacet.send_key = Mock()
        tacet.wait_combat = Mock(side_effect=[False, True])

        tacet.clear_tacet_and_reach_reward()

        tacet.send_key.assert_called_once_with('w', down_time=0.35)
        self.assertEqual(tacet.combat_once.call_count, 2)
        self.assertEqual(tacet.walk_to_treasure.call_count, 2)


if __name__ == '__main__':
    unittest.main()
