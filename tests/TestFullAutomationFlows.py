"""Full-automation end-to-end regression tests.

Covers the critical unattended pipelines audited against upstream
``ok-oldking/ok-wuthering-waves``:
1. AK accelerator pre-launch ordering, server-specific client matching, and auto-exit suppression.
2. Login state machine (sidebar-only launcher gate, multi-step gate wait, update restart
   propagation, EN/TW/CN feature-code extraction, multi-account segment isolation).
3. Combat, death & revive flows (normal-exit late death popup, all-dead immediate revive,
   in_realm/in_world tuple guard, DomainTask overworld guard, Pynput focus-loss key release,
   AutoCombatTask active-DPS progress tracking, custom team __init__ preservation).
4. Stamina OCR safety, unlock-run wait planning, Monday 04:00 weekly completion tracking,
   GardenTask 0/6000 guard, TacetTask stamina return + F2 wait, and DailyReport failure preservation.
"""

import tempfile
import time
import types
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from Mon import Box
from src import ak_accel_patch
from src import bootstrap
from src import device_selection_patch as dsp
from src import runtime_diagnostics_patch as rdp
from src.daily_report import DailyReportStore
from src.task.AutoCombatTask import AutoCombatTask
from src.task.BaseCombatTask import (
    BaseCombatTask, CharDeadException, CharRevivedException, NotInCombatException,
)
from src.task.BaseWWTask import BaseWWTask, LOGIN_TEXTS, LoginRestartedException
from src.task.CustomFlowTask import CustomFlowTask
from src.task.DomainTask import DomainTask
from src.task.GardenTask import GardenTask
from src.task.RoutineTask import RoutineTask
from src.task.TacetTask import TacetTask
from src.task.account.FeatureCodeStore import extract_feature_code
from src.task.routine.AKStep import AK_START
from src.task.routine.StaminaBudget import WeeklyCompletionStore, plan_stamina_wait


class TestAKAndClientLaunchFixes(unittest.TestCase):
    def test_client_dir_matches_all_supported_path_shapes(self):
        client = r'D:\Games\WuWa\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe'
        self.assertTrue(dsp._client_dir_matches_target(client, r'D:\Games\WuWa\Wuthering Waves Game\Wuthering Waves.exe'))
        self.assertTrue(dsp._client_dir_matches_target(client, client))
        self.assertTrue(dsp._client_dir_matches_target(client, r'D:\Games\WuWa\launcher.exe'))
        self.assertFalse(dsp._client_dir_matches_target(client, r'D:\Games\Other\Wuthering Waves Game\Wuthering Waves.exe'))

    def test_update_pc_device_rejects_wrong_server_attachment(self):
        pc_dev = {
            'connected': True,
            'real_hwnd': 111,
            'full_path': r'D:\CN\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe',
        }
        mgr = SimpleNamespace(
            config={'selected_hwnd': 111, 'pc_full_path': r'D:\Global\prev.exe'},
            device_dict={'pc': pc_dev},
        )
        orig = dsp._original_update_pc_device
        dsp._original_update_pc_device = lambda self, *a, **kw: 'pc'
        try:
            with patch.object(dsp, '_desired_server', return_value='国际服'), \
                    patch.object(dsp, '_window_hwnd_for_server', return_value=None), \
                    patch('config.configured_client_path', return_value=r'D:\Global\Wuthering Waves Game\Wuthering Waves.exe'):
                dsp._update_pc_device(mgr)
        finally:
            dsp._original_update_pc_device = orig
        self.assertFalse(pc_dev['connected'])
        self.assertEqual(pc_dev['real_hwnd'], 0)
        self.assertEqual(pc_dev['full_path'], '')
        self.assertEqual(mgr.config['selected_hwnd'], 0)
        self.assertEqual(mgr.config['pc_full_path'], r'D:\Global\prev.exe')

    def test_ak_before_start_runs_for_global_task_before_device_launch(self):
        task = SimpleNamespace(log_info=Mock())
        with patch('src.flow_start_patch._should_skip_start_device', return_value=False), \
                patch.object(ak_accel_patch, '_should_accelerate', return_value=True), \
                patch.object(ak_accel_patch, '_start_accel', return_value=True) as start_mock:
            ak_accel_patch._on_before_start(object(), task)
        start_mock.assert_called_once_with(task=task)

    def test_ak_flow_step_looks_ahead_to_upcoming_start_game_server(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._executor = SimpleNamespace(config_folder='configs')
        flow.current_server = None
        flow._remaining_steps = [
            {'id': 'start_game', 'params': {'服务器': '国际服'}, 'enabled': True},
        ]
        flow.log_info = Mock()
        flow.log_warning = Mock()
        with patch('src.task.CustomFlowTask.run_ak_step') as run_ak:
            flow._ak_flow_step(AK_START, {'适用服务器': '国际服'})
        run_ak.assert_called_once()
        self.assertEqual(run_ak.call_args.kwargs['server'], '国际服')

    def test_suppress_auto_exit_context_manager_is_nested_and_restores(self):
        self.assertFalse(bootstrap.is_auto_exit_suppressed())
        self.assertTrue(bootstrap._on_should_exit_on_game_exit())
        with bootstrap.suppress_auto_exit():
            self.assertTrue(bootstrap.is_auto_exit_suppressed())
            self.assertFalse(bootstrap._on_should_exit_on_game_exit())
            with bootstrap.suppress_auto_exit():
                self.assertTrue(bootstrap.is_auto_exit_suppressed())
            self.assertTrue(bootstrap.is_auto_exit_suppressed())
        self.assertFalse(bootstrap.is_auto_exit_suppressed())
        self.assertTrue(bootstrap._on_should_exit_on_game_exit())


class TestLoginAndMultiAccountFixes(unittest.TestCase):
    def test_feature_code_supports_cn_tw_and_en_uid(self):
        self.assertEqual(extract_feature_code('特征码: 109506193'), '109506193')
        self.assertEqual(extract_feature_code('特徵碼：901234567'), '901234567')
        self.assertEqual(extract_feature_code('UID: 500123456'), '500123456')

    def test_launcher_gate_ignores_centered_cn_login_submit_button(self):
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow.log_info = Mock()
        flow.tr = lambda s: s
        flow.click = Mock()
        flow.sleep = Mock()
        flow.find_one = Mock(return_value=None)
        flow._login_combo = Mock(return_value=None)
        flow.check_update_restart_during_login = Mock(return_value=False)
        # Centered CN "登录" button at x=0.5 should NOT match right-sidebar boundary (0.82..1.0)
        centered_login = Box(500, 500, 120, 40, name='登录')
        flow.ocr = Mock(return_value=[centered_login])
        flow.box_of_screen = lambda x1, y1, x2, y2: Box(int(x1 * 1000), int(y1 * 1000), int((x2 - x1) * 1000), int((y2 - y1) * 1000))

        def fake_find_boxes(texts, boundary=None, match=None):
            hits = []
            for box in texts:
                if boundary is not None and not (boundary.x <= box.x <= boundary.x + boundary.width):
                    continue
                patterns = match if isinstance(match, list) else [match]
                for pat in patterns:
                    if hasattr(pat, 'search') and pat.search(box.name):
                        hits.append(box)
                        break
            return hits

        flow.find_boxes = fake_find_boxes
        acted = flow._handle_launcher_login_gate()
        self.assertFalse(acted)
        flow.click.assert_not_called()

    def test_login_target_account_does_not_exit_wait_until_before_combo_opens(self):
        """Intermediate gate clicks (确认登出 -> 登入) must keep wait_until polling until combo opens."""
        flow = CustomFlowTask.__new__(CustomFlowTask)
        flow._login_restart_detected = False
        flow.log_info = Mock()
        flow.log_warning = Mock()
        flow.tr = lambda s: s
        flow._ensure_account_list_visible = Mock()
        flow._learn_feature_code = Mock()
        flow._at_login_screen = Mock(return_value=None)
        stage = {'n': 0}

        def combo():
            return 12345 if stage['n'] >= 2 else None

        def gate():
            stage['n'] += 1
            return True

        flow._login_combo = Mock(side_effect=combo)
        flow._handle_launcher_login_gate = Mock(side_effect=gate)

        def fake_wait_until(cond, **kwargs):
            for _ in range(5):
                if cond():
                    return True
            return False

        flow.wait_until = fake_wait_until
        with patch.object(RoutineTask, '_login_target_account', return_value=None):
            flow._login_target_account('user@example.com')
        # Gate must have run twice (e.g., 确认登出 then 登入) until combo opened!
        self.assertEqual(flow._handle_launcher_login_gate.call_count, 2)

    def test_routine_propagates_restart_to_custom_flow_outer_loop(self):
        task = SimpleNamespace(
            _outer_handles_login_restart=True,
            _login_target_account_once=Mock(side_effect=LoginRestartedException('restarted')),
            recover_login_after_update=Mock(),
            log_warning=Mock(),
            tr=lambda s: s,
        )
        with self.assertRaises(LoginRestartedException):
            RoutineTask._login_target_account(task, 'user@example.com')
        task.recover_login_after_update.assert_not_called()

    def test_wait_login_handles_update_restart_before_login_text_and_ignores_status_footer(self):
        from Mon import og
        task = BaseWWTask.__new__(BaseWWTask)
        task._executor = SimpleNamespace(debug=False)
        task.in_team_and_world = Mock(return_value=False)
        task.handle_monthly_card = Mock(return_value=False)
        task.find_one = Mock(return_value=None)
        task.ocr = Mock(return_value=[Box(100, 100, 80, 20, name='登录状态: 0')])
        task.handle_game_update_restart = Mock(return_value=True)
        task.box_of_screen = Mock()
        task.find_boxes = Mock()
        task.click = Mock()
        with patch.object(og, 'my_app', SimpleNamespace(logged_in=False), create=True):
            self.assertFalse(task.wait_login())
        task.handle_game_update_restart.assert_called_once()
        self.assertTrue(task.login_screen_visible)
        task.click.assert_not_called()


class TestCombatAndReviveFixes(unittest.TestCase):
    def test_in_realm_and_in_world_respect_in_team_bool_not_tuple(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.treat_as_not_in_realm = False
        task.in_team = Mock(return_value=(False, -1, 1))
        task.find_one = Mock(side_effect=lambda name, **kw: name == 'illusive_realm_exit')
        self.assertFalse(task.in_realm())
        task.find_one = Mock(side_effect=lambda name, **kw: name == 'world_earth_icon')
        self.assertFalse(task.in_world())

    def test_combat_once_normal_exit_triggers_immediate_revive_on_all_dead(self):
        task = BaseCombatTask.__new__(BaseCombatTask)
        task.info = {}
        task.chars = []
        task.wait_combat = Mock(return_value=True)
        task.in_combat = Mock(side_effect=[True, False])
        task.get_current_char = Mock()
        task.get_current_char.return_value.perform = Mock()
        task.switch_healer_enabled = Mock(return_value=False)
        task.in_team = Mock(return_value=(False, -1, 3))
        task.find_one = Mock(return_value=None)
        task.wait_feature = Mock(return_value=None)
        task.next_frame = Mock()
        task.ocr = Mock(return_value=[Box(400, 600, 100, 30, name='立即复活')])
        task.find_boxes = lambda texts, match=None: [b for b in texts if match.search(b.name)]
        task.click = Mock()
        task.wait_in_team_and_world = Mock(return_value=True)
        task.log_info = Mock()
        task.tr = lambda s: s
        task.info_set = Mock()
        task.combat_end = Mock()

        with self.assertRaises(CharRevivedException):
            task.combat_once()
        task.click.assert_called_once()
        task.combat_end.assert_not_called()

    def test_domain_revive_skips_esc_when_already_in_overworld_and_catches_errors(self):
        task = DomainTask.__new__(DomainTask)
        task.teleport_timeout = 30
        task.realm_entry_at_heal_point = True
        task.close_revive_popup = Mock()
        task.in_world = Mock(return_value=True)
        task.send_key = Mock()
        task.sleep = Mock()
        task.wait_in_team_and_world = Mock(return_value=True)
        task.revive_at_tower_and_heal = Mock(side_effect=RuntimeError('no waypoint'))

        # Must NOT press ESC in overworld, and must catch RuntimeError -> return False
        self.assertFalse(task.revive_action())
        task.send_key.assert_not_called()
        task.revive_at_tower_and_heal.assert_called_once()

    def test_runtime_diagnostics_releases_pynput_key_even_when_unfocused(self):
        released = []

        class FakePynput:
            def __init__(self):
                self.check_clickable = True

            def clickable(self):
                return not self.check_clickable

            def send_key_up(self, key):
                if not self.clickable():
                    return
                released.append(('key', key))

            def mouse_up(self, key='left'):
                if not self.clickable():
                    return
                released.append(('mouse', key))

        fake = FakePynput()
        orig_state = dict(rdp._INPUT_STATE)
        orig_fns = dict(rdp._ORIGINALS)
        try:
            rdp._ORIGINALS['send_key_up'] = FakePynput.send_key_up
            rdp._ORIGINALS['mouse_up'] = FakePynput.mouse_up
            rdp._INPUT_STATE['instance'] = fake
            rdp._INPUT_STATE['held_keys'] = {'w'}
            rdp._INPUT_STATE['held_buttons'] = {'right'}
            self.assertEqual(rdp._action_key('mouse_up', ('right',), {}), 'right')
            self.assertTrue(rdp.release_all_inputs())
            self.assertEqual(released, [('key', 'w'), ('mouse', 'right')])
            self.assertTrue(fake.check_clickable)
        finally:
            rdp._INPUT_STATE.clear()
            rdp._INPUT_STATE.update(orig_state)
            rdp._ORIGINALS.clear()
            rdp._ORIGINALS.update(orig_fns)

    def test_observe_frame_ignores_black_loading_screen(self):
        black = np.zeros((400, 400, 3), dtype=np.uint8)
        orig_state = dict(rdp._INPUT_STATE)
        try:
            rdp._INPUT_STATE['last_input'] = time.monotonic()
            rdp._INPUT_STATE['signature'] = 999
            rdp._INPUT_STATE['unchanged_since'] = time.monotonic() - 20.0
            with patch.object(rdp, '_recover_from_stall') as recover:
                rdp._observe_frame(object(), black)
            recover.assert_not_called()
            self.assertIsNone(rdp._INPUT_STATE['signature'])
        finally:
            rdp._INPUT_STATE.clear()
            rdp._INPUT_STATE.update(orig_state)

    def test_auto_combat_active_dps_skill_use_prevents_false_stall_reset(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.config = {'Use Liberation': True}
        task.scene = Mock(in_team=Mock(return_value=True))
        task.in_team_and_world = Mock(return_value=True)
        task.in_world = Mock(return_value=True)
        task.switch_healer = Mock()
        task.combat_end = Mock()
        task.warm_up_char_features = Mock()
        task.in_combat = Mock(side_effect=[True, False])
        task._in_liberation = False
        task._no_progress_stalls = 0
        task._soft_reset_on_no_progress = Mock()
        task.NO_PROGRESS_SECONDS = -1

        char = SimpleNamespace(is_current_char=True, last_liberation=0, last_res=0, last_echo=0)

        def active_perform():
            char.last_res = 123.0  # Actively cast resonance skill

        char.perform = active_perform
        task.get_current_char = Mock(return_value=char)

        self.assertTrue(task.run_auto_combat())
        task._soft_reset_on_no_progress.assert_not_called()


class TestStaminaResetAndGardenFixes(unittest.TestCase):
    def test_get_stamina_returns_minus_one_when_only_stray_digits_found(self):
        task = BaseWWTask.__new__(BaseWWTask)
        task.wait_ocr = Mock(return_value=[Box(600, 10, 40, 20, name='32')])
        task.screenshot = Mock()
        task.info_set = Mock()
        self.assertEqual(task.get_stamina(), (-1, -1, -1))
        task.screenshot.assert_called_once_with('stamina_error')

    def test_plan_stamina_wait_unlocks_single_run_on_small_gap(self):
        self.assertEqual(plan_stamina_wait(55, 60, 240, need=60), (True, 60))
        self.assertEqual(plan_stamina_wait(155, 160, 240, need=60), (False, 155))
        self.assertEqual(plan_stamina_wait(35, 40, 240, need=40), (True, 40))

    def test_weekly_completion_store_resets_at_monday_4am_and_isolates_accounts(self):
        with tempfile.TemporaryDirectory() as folder:
            store = WeeklyCompletionStore(folder)
            sun_night = datetime(2026, 11, 29, 23, 0)  # Sunday W48
            mon_3am = datetime(2026, 11, 30, 3, 59)    # Still W48 before 04:00
            mon_4am = datetime(2026, 11, 30, 4, 0)     # Rolls over to W49
            store.mark_done('weekly_boss', now=sun_night, account='acc_a')
            self.assertTrue(store.is_done('weekly_boss', now=mon_3am, account='acc_a'))
            self.assertFalse(store.is_done('weekly_boss', now=mon_3am, account='acc_b'))
            self.assertFalse(store.is_done('weekly_boss', now=mon_4am, account='acc_a'))

    def test_garden_weekly_completed_rejects_partial_progress(self):
        task = GardenTask.__new__(GardenTask)
        task.log_info = Mock()
        task.tr = lambda s: s
        task.ocr = Mock(return_value=[Box(100, 800, 80, 20, name='0/6000')])
        self.assertFalse(task.is_weekly_garden_completed())
        task.ocr = Mock(return_value=[Box(100, 800, 80, 20, name='6000/6000')])
        self.assertTrue(task.is_weekly_garden_completed())

    def test_tacet_daily_returns_stamina_spent_and_opens_f2_before_wait(self):
        task = TacetTask.__new__(TacetTask)
        task.stamina_once = 60
        task._routine_wait_stamina = True
        task._routine_stamina_gap = 10
        task._routine_stamina_single_run = True
        task.config = {'Which Tacet Suppression to Farm': 1}
        task.log_info = Mock()
        task.tr = lambda s, **kw: s
        task.info_incr = Mock()
        task.report_stamina_used = Mock()
        task.sleep = Mock()
        task.openF2Book = Mock()
        task.open_boss_book = Mock()
        task.teleport_to_tacet = Mock()
        task.click_team_challenge = Mock()
        task.wait_in_team_and_world = Mock()
        task.clear_tacet_and_reach_reward = Mock()
        task.pick_f = Mock()
        task.has_claim_stamina = Mock(return_value=True)
        task.click_relative = Mock()
        task.use_stamina = Mock(side_effect=[(False, 60)])
        task.get_stamina = Mock(return_value=(115, 0, 115))
        task.wait_for_stamina_enough = Mock(return_value=False)

        spent = task.farm_tacet(daily=True, used_stamina=0)
        self.assertEqual(spent, 60)
        # Must open F2 once on entry AND once again before wait_for_stamina_enough in open world!
        self.assertEqual(task.openF2Book.call_count, 2)

    def test_daily_report_record_step_preserves_failure_status(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DailyReportStore(folder)
            store.record_step('tacet', {}, 60, account='acc', status='failed')
            store.record_step('claim_daily', {}, 0, account='acc', status='success')
            data = store.load()
            self.assertEqual(data['accounts']['acc']['status'], 'failed')

    def test_domain_task_handles_char_revived_and_dead_without_name_error(self):
        for exc_cls, expected_heal in ((CharRevivedException, False), (CharDeadException, True)):
            task = DomainTask.__new__(DomainTask)
            task.stamina_once = 40
            task._domain_runs_done = 2
            task.info_incr = Mock()
            task.log_info = Mock()
            task.tr = lambda s, **kw: s
            task.walk_until_f = Mock()
            task.pick_f = Mock()
            task.combat_once = Mock(side_effect=exc_cls('wiped'))
            task.make_sure_in_world = Mock()
            task.revive_at_tower_and_heal = Mock()

            ok, remaining = task.farm_in_domain(must_use=160, max_runs=4)
            self.assertFalse(ok)
            self.assertEqual(remaining, 160)
            self.assertEqual(task._domain_runs_done, 2)
            self.assertEqual(task._last_recovery_reason, 'death')
            self.assertEqual(task.revive_at_tower_and_heal.called, expected_heal)


if __name__ == '__main__':
    unittest.main()
