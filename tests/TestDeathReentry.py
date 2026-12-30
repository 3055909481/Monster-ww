import unittest
from unittest.mock import Mock, patch

from Mon.task.exceptions import TaskDisabledException

from src.task.BaseCombatTask import BaseCombatTask, CharDeadException, CharRevivedException
from src.task.DomainTask import DomainTask
from src.task.FarmEchoTask import FarmEchoTask
from src.task.SkipDialogTask import AutoDialogTask
from src.task.TacetTask import TacetTask


def combat_results(deaths):
    calls = []

    def combat_once(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) <= deaths:
            raise CharRevivedException('char dead')
        return True

    return combat_once, calls


def record_heal_point(task, name):
    flags = []
    original = getattr(task, name)

    def wrapper(*args, **kwargs):
        flags.append(task.realm_entry_at_heal_point)
        return original(*args, **kwargs)

    setattr(task, name, wrapper)
    return flags


class TestTacetDeathReentry(unittest.TestCase):

    def make_task(self, deaths):
        task = TacetTask.__new__(TacetTask)
        # Exercise the numeric F2 route on a non-Chinese client after revival.
        task._executor = Mock()
        task._executor.device_manager.hwnd_window.hwnd_title = 'Wuthering Waves'
        task.is_browser = Mock(return_value=False)
        task.find_challenge_failed_exit = lambda: None
        task.in_team_and_world = lambda: False
        task.dismiss_companion_milestone_popup = lambda: False
        task.ocr = Mock(return_value=[])
        task.tr = lambda message, **kwargs: message
        task.stamina_once = 60
        task.teleports = []
        task.logs = []
        task.combat_once, task.combat_calls = combat_results(deaths)
        noop = lambda *args, **kwargs: None
        for name in ('info_incr', 'sleep', 'openF2Book', 'click_relative', 'open_boss_book',
                     'click_team_challenge', 'wait_in_team_and_world', 'walk_to_treasure', 'pick_f',
                     'wait_click_skip_dialog_confirm', 'ensure_main', 'esc_cancel'):
            setattr(task, name, noop)
        task.get_stamina = lambda: (120, 0, 120)
        task.teleport_to_tacet = lambda index: task.teleports.append(index)
        task.has_claim_stamina = lambda: True
        # use_stamina 增加了 force_single 参数，mock 用 **kwargs 兼容旧/新调用
        task.use_stamina = lambda once, must_use, **kwargs: (False, once)
        task.log_info = lambda message, **kwargs: task.logs.append(message)
        task.log_warning = lambda message, **kwargs: task.logs.append(message)
        task.realm_entry_at_heal_point = False
        return task

    def test_reenter_from_f2_book_after_revive(self):
        task = self.make_task(deaths=1)

        task.farm_tacet(config={'Which Tacet Suppression to Farm': 1})

        self.assertEqual([0, 0], task.teleports)
        self.assertEqual(2, len(task.combat_calls))
        self.assertIn('farm_tacet: death recovered, re-enter from F2 book', task.logs)

    def test_revive_failure_reenters_instead_of_aborting(self):
        """复活失败(CharDeadException)也要退本重进, 不能让体力刷不完。"""
        from src.task.BaseCombatTask import CharDeadException as Dead

        task = self.make_task(deaths=0)
        task.combat_calls = []
        task.ensure_main_calls = []

        def combat_once(*args, **kwargs):
            task.combat_calls.append(kwargs)
            if len(task.combat_calls) == 1:
                raise Dead('revive failed: teleport timeout')
            return True

        task.combat_once = combat_once
        task.ensure_main = lambda **kwargs: task.ensure_main_calls.append(kwargs)
        task.log_warning = lambda message, **kwargs: task.logs.append(message)

        # 第一次死亡后应重进一次并继续刷, 而不是抛异常中断。
        task.farm_tacet(config={'Which Tacet Suppression to Farm': 1})

        self.assertEqual(2, len(task.teleports), '复活失败后应从 F2 重新进本')
        self.assertEqual(2, len(task.combat_calls))
        self.assertTrue(task.ensure_main_calls, '复活失败后应先退本回大世界')
        self.assertIn('farm_tacet: revive failed, re-enter from F2 book', task.logs)

    def test_stop_after_max_recovery_retries(self):
        task = self.make_task(deaths=99)

        self.assertIsNone(task.farm_tacet(config={'Which Tacet Suppression to Farm': 1}))

        self.assertEqual(3, len(task.teleports))
        self.assertEqual(3, len(task.combat_calls))
        self.assertIn('farm_tacet: exceeded recovery retries (3), stop farming', task.logs)

    def test_heal_point_set_only_after_recovery(self):
        task = self.make_task(deaths=2)
        task.realm_entry_at_heal_point = True  # 上一次运行的残留
        flags = record_heal_point(task, 'combat_once')

        task.farm_tacet(config={'Which Tacet Suppression to Farm': 1})

        self.assertEqual([False, True, True], flags)


class TestFarmEchoDeathReentry(unittest.TestCase):

    def make_task(self, deaths, teleport_enabled=True, repeat=2):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task.tr = lambda message, **kwargs: message
        task.config = {'Repeat Farm Count': repeat}
        task.combat_wait_time = 0
        task.bypass_end_wait = True
        task._just_entered_boss_realm = False
        task.teleports = []
        task.logs = []
        task.combat_once, task.combat_calls = combat_results(deaths)
        noop = lambda *args, **kwargs: None
        for name in ('manage_boss_parameters', 'log_debug', 'log_error', 'init_parameters', 'in_realm_check',
                     'manage_boss_interactions', 'sleep', 'check_boss_name', 'incr_drop'):
            setattr(task, name, noop)
        task.in_realm = lambda: True
        task.in_combat = lambda *args, **kwargs: True
        task.pick_echo = lambda: True
        task.teleport_to_boss_enabled = lambda: teleport_enabled

        def teleport():
            task.teleports.append(True)
            task._just_entered_boss_realm = True

        task.teleport_to_configured_boss_and_prepare = teleport
        task.log_info = lambda message, **kwargs: task.logs.append(message)
        return task

    def test_realm_revive_exits_and_heals_only_when_teleport_enabled(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task.tr = lambda message, **kwargs: message
        task._in_realm = True
        with patch.object(BaseCombatTask, 'revive_action', return_value=True) as base_revive:
            task.teleport_to_boss_enabled = lambda: False
            self.assertFalse(task.revive_action())
            base_revive.assert_not_called()

            task.teleport_to_boss_enabled = lambda: True
            self.assertTrue(task.revive_action())
            base_revive.assert_called_once()

    def test_teleport_again_and_do_not_count_death_round(self):
        task = self.make_task(deaths=1, repeat=2)

        task.do_run()

        self.assertEqual(2, len(task.teleports))
        self.assertEqual(3, len(task.combat_calls))
        self.assertIn('farm 4c: death recovered, teleport to boss again', task.logs)

    def test_stop_after_max_recovery_retries(self):
        task = self.make_task(deaths=99, repeat=10)

        task.do_run()

        self.assertEqual(3, len(task.teleports))
        self.assertEqual(3, len(task.combat_calls))
        self.assertIn('farm 4c: exceeded recovery retries (3), stop farming', task.logs)

    def test_revive_without_teleport_still_stops_task(self):
        task = self.make_task(deaths=1, teleport_enabled=False)

        with self.assertRaises(CharRevivedException):
            task.do_run()
        self.assertEqual([], task.teleports)

    def test_heal_point_set_only_after_recovery(self):
        task = self.make_task(deaths=2, repeat=1)
        task.realm_entry_at_heal_point = True  # 上一次运行的残留
        flags = record_heal_point(task, 'combat_once')

        task.do_run()

        self.assertEqual([False, True, True], flags)

    def test_walk_in_boss_entry_clears_heal_point(self):
        for is_team, expected in ((True, True), (False, False)):
            with self.subTest(is_team=is_team):
                task = FarmEchoTask.__new__(FarmEchoTask)
                task.tr = lambda message, **kwargs: message
                task.config = {'Teleport to Boss': 'Boss Challenge', 'Which Boss Challenge to Teleport': 1}
                task.total_boss_number = 20
                task.realm_entry_at_heal_point = True
                noop = lambda *args, **kwargs: None
                for name in ('ensure_main', 'info_set', 'openF2Book', 'open_boss_book', 'click_team_challenge',
                             'wait_click_travel', 'wait_in_team_and_world', 'sleep'):
                    setattr(task, name, noop)
                # Boss Challenge now uses name-based row lookup instead of click_on_book_target.
                task.click_book_target_by_name = lambda *args, **kwargs: 'mock-boss'
                task.wait_after_book_click = lambda: is_team

                task.teleport_to_configured_boss()

                self.assertEqual(expected, task.realm_entry_at_heal_point)

    def test_world_revive_resumes_at_boss_and_counts_only_completed_rounds(self):
        for teleport_enabled in (False, True):
            for deaths, attempts, pickups in ((1, 3, 2), (3, 3, 0)):
                with self.subTest(teleport_enabled=teleport_enabled, deaths=deaths):
                    task = self.make_task(deaths, teleport_enabled)
                    task.in_realm = lambda: False
                    task.pick_echo = Mock(return_value=True)
                    task.manage_boss_interactions = Mock()
                    fight = task.combat_once

                    def combat_once(**kwargs):
                        try:
                            return fight(**kwargs)
                        except CharRevivedException:
                            task.is_revived = True  # Open-world recovery already returned to the boss.
                            raise

                    task.combat_once = combat_once
                    task.do_run()
                    self.assertEqual(attempts, len(task.combat_calls))
                    self.assertEqual(pickups, task.pick_echo.call_count)
                    self.assertEqual(int(teleport_enabled), len(task.teleports))
                    self.assertEqual(max(1, pickups), task.manage_boss_interactions.call_count)

    def test_world_recovery_closes_popup_before_healing_and_preserves_cancellation(self):
        task = self.make_task(deaths=0)
        task._in_realm = task.is_revived = False
        actions = Mock()
        task.close_revive_popup = actions.close
        task.teleport_to_heal = actions.heal
        task.run_until = Mock()
        task.teleport_to_nearest_boss = actions.return_to_boss
        task.execute_treasure_hunt = Mock()
        actions.heal.side_effect = [RuntimeError('no waypoint'), TaskDisabledException(), None]
        self.assertFalse(task.revive_action())
        self.assertFalse(task.is_revived)
        with self.assertRaises(TaskDisabledException):
            task.revive_action()
        actions.return_to_boss.assert_not_called()
        self.assertTrue(task.revive_action())
        self.assertTrue(task.is_revived)
        self.assertEqual(['close', 'heal'] * 3 + ['return_to_boss'],
                         [call[0] for call in actions.mock_calls])

    def test_failed_recovery_after_walking_to_boss_stops(self):
        task = self.make_task(deaths=0)
        task._teleport_walk_result = 'combat'
        task.combat_once = Mock(side_effect=CharDeadException)
        with self.assertRaises(CharDeadException):
            task.do_run()
        self.assertEqual(1, len(task.teleports))


class TestDomainHealPoint(unittest.TestCase):

    def test_heal_point_set_only_after_recovery(self):
        task = DomainTask.__new__(DomainTask)
        task.tr = lambda message, **kwargs: message
        task.stamina_once = 40
        task.realm_entry_at_heal_point = True  # 上一次运行的残留
        task.open_F2_book_and_get_stamina = lambda: (120, 0, 120)
        task.sleep = task.log_info = lambda *args, **kwargs: None
        results = iter([(False, 0), (False, 0), (True, 0)])
        task.farm_in_domain = lambda must_use, max_runs=0: next(results)
        flags = record_heal_point(task, 'farm_in_domain')

        task.farm_domain_with_recovery_loop(0, lambda: None)

        self.assertEqual([False, True, True], flags)


class TestReviveAtHealPoint(unittest.TestCase):

    def make_task(self, cls, heal_point, in_realm=True):
        task = cls.__new__(cls)
        task.tr = lambda message, **kwargs: message
        task.realm_entry_at_heal_point = heal_point
        task.teleport_timeout = 100
        task.exits = []
        task.teleports = []
        noop = lambda *args, **kwargs: True
        for name in ('close_revive_popup', 'send_key', 'sleep', 'wait_click_feature', 'wait_in_team_and_world'):
            setattr(task, name, noop)
        task.in_realm = lambda: in_realm
        task.ensure_main = lambda *args, **kwargs: task.exits.append(True)
        task.revive_at_tower_and_heal = lambda: task.teleports.append(True)
        return task

    def test_base_revive_skips_teleport_when_realm_entry_at_heal_point(self):
        for heal_point, in_realm, teleports in ((True, True, 0), (False, True, 1), (True, False, 1)):
            with self.subTest(heal_point=heal_point, in_realm=in_realm):
                task = self.make_task(TacetTask, heal_point, in_realm)

                self.assertTrue(task.revive_action())

                self.assertEqual(teleports, len(task.teleports))
                self.assertEqual(1 - teleports, len(task.exits))  # 跳过传送时仍要退本

    def test_domain_revive_skips_teleport_when_realm_entry_at_heal_point(self):
        for heal_point, teleports in ((True, 0), (False, 1)):
            with self.subTest(heal_point=heal_point):
                task = self.make_task(DomainTask, heal_point)

                self.assertTrue(task.revive_action())

                self.assertEqual(teleports, len(task.teleports))


@unittest.skip('upstream-aligned combat: fork-specific exit-realm-on-death option removed')
class TestExitRealmOnDeathOption(unittest.TestCase):

    def make_task(self, enabled, heal_point=True, in_realm=True):
        task = TacetTask.__new__(TacetTask)
        # Exercise the numeric F2 route on a non-Chinese client after revival.
        task._executor = Mock()
        task._executor.device_manager.hwnd_window.hwnd_title = 'Wuthering Waves'
        task.is_browser = Mock(return_value=False)
        task.find_challenge_failed_exit = lambda: None
        task.in_team_and_world = lambda: False
        task.dismiss_companion_milestone_popup = lambda: False
        task.ocr = Mock(return_value=[])
        task.tr = lambda message, **kwargs: message
        task.realm_entry_at_heal_point = heal_point
        task.exits = []
        task.teleports = []
        noop = lambda *args, **kwargs: True
        for name in ('close_revive_popup', 'send_key', 'sleep', 'wait_click_feature'):
            setattr(task, name, noop)
        task.in_realm = lambda: in_realm
        task.ensure_main = lambda *args, **kwargs: task.exits.append(True)
        task.revive_at_tower_and_heal = lambda: task.teleports.append(True)
        task.get_global_config = lambda name: (
            {'Exit Realm on Death': enabled} if name == 'Basic Options' else {})
        return task

    def test_option_on_exits_realm_and_revives_at_anchor(self):
        # 开关开启 + 在信标附近 + 副本内：必须退本并到大世界找锚点复活，
        # 而不是沿用「信标原地回血」跳过传送。
        task = self.make_task(enabled=True, heal_point=True, in_realm=True)

        self.assertTrue(task.revive_action())

        self.assertEqual(1, len(task.exits), '应先退出副本')
        self.assertEqual(1, len(task.teleports), '应到大世界找锚点复活')

    def test_option_off_keeps_legacy_heal_point_behavior(self):
        # 开关关闭：信标附近仍跳过传送，仅退本回血。
        task = self.make_task(enabled=False, heal_point=True, in_realm=True)

        self.assertTrue(task.revive_action())

        self.assertEqual(1, len(task.exits))
        self.assertEqual(0, len(task.teleports))

    def test_option_on_outside_realm_still_revives_at_anchor(self):
        # 已在大世界时无需再退本，但仍走锚点复活。
        task = self.make_task(enabled=True, heal_point=True, in_realm=False)

        self.assertTrue(task.revive_action())

        self.assertEqual(0, len(task.exits), '不在副本内无需退本')
        self.assertEqual(1, len(task.teleports))


class TestQuestDialogRevivePrompt(unittest.TestCase):
    def test_quest_dialog_trigger_leaves_revive_prompt_alone(self):
        task = AutoDialogTask.__new__(AutoDialogTask)
        task.scene = Mock()
        task.scene.in_team.return_value = False
        task.find_one = Mock(return_value=object())
        task.check_skip = Mock()

        task.run()

        task.find_one.assert_called_once_with('revive_confirm_hcenter_vcenter', threshold=0.8)
        task.check_skip.assert_not_called()


class TestChallengeFailedScreenRecovery(unittest.TestCase):

    def test_is_main_clicks_exit_domain_on_challenge_failed_screen(self):
        from types import SimpleNamespace
        from Mon import Box, og
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        task.tr = lambda msg, **kw: msg
        task.login_screen_visible = False
        world_ready = {'done': False}
        task.in_team_and_world = lambda: world_ready['done']
        task.wait_login = lambda: False
        task.handle_monthly_card = lambda: False
        task.handle_cloud_disconnect = lambda: False
        task._handle_disconnect_popup = lambda: False
        task.find_one = lambda *a, **kw: None
        task.back = Mock()
        task.log_warning = Mock()
        exit_btn = Box(420, 600, 120, 36, name='退出副本')

        def fake_ocr(*args, **kwargs):
            name = kwargs.get('name')
            if name == 'challenge_failed_exit':
                return [exit_btn] if not world_ready['done'] else []
            if name == 'challenge_failed_title':
                return [Box(550, 220, 140, 40, name='挑战失败')]
            return []

        task.ocr = fake_ocr
        clicked = []

        def fake_click(target, **kwargs):
            clicked.append(target)
            if target is exit_btn:
                world_ready['done'] = True

        task.click = fake_click

        with patch.object(og, 'my_app', SimpleNamespace(logged_in=True)):
            self.assertTrue(task.is_main(esc=True))
        self.assertEqual([exit_btn], clicked)
        task.back.assert_not_called()

    def test_tacet_clear_detects_challenge_failed_without_30s_walk(self):
        from src.task.BaseCombatTask import ClaimRewardException

        task = TacetTask.__new__(TacetTask)
        task.combat_once = Mock()
        task.walk_to_treasure = Mock()
        task.find_challenge_failed_exit = Mock(return_value=object())
        task.in_realm = lambda: False

        with self.assertRaises(ClaimRewardException):
            task.clear_tacet_and_reach_reward()

        task.walk_to_treasure.assert_not_called()


if __name__ == '__main__':
    unittest.main()
