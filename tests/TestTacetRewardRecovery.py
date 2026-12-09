"""无音区领奖恢复与重新挑战识别（来自 xjtu-ww fork d1fe350）。"""

import unittest
from unittest.mock import Mock

from Mon.task.exceptions import WaitFailedException
from src.task.BaseCombatTask import ClaimRewardException
from src.task.TacetTask import TacetTask


def make_task():
    task = TacetTask.__new__(TacetTask)
    task.combat_once = Mock()
    task.walk_to_treasure = Mock()
    task.in_realm = Mock(return_value=True)
    task.wait_combat = Mock(return_value=True)
    return task


class TestClearTacetAndReachReward(unittest.TestCase):
    def test_walks_to_treasure_after_combat(self):
        task = make_task()
        task.clear_tacet_and_reach_reward()
        task.combat_once.assert_called_once_with(target=True)
        task.walk_to_treasure.assert_called_once_with()

    def test_resumes_combat_when_reward_timeout_but_arena_active(self):
        task = make_task()
        task.walk_to_treasure.side_effect = [WaitFailedException(), None]
        task.clear_tacet_and_reach_reward()
        # 一次常规 + 一次续战
        self.assertEqual(2, task.combat_once.call_count)
        self.assertEqual(2, task.walk_to_treasure.call_count)
        task.wait_combat.assert_called_once_with(target=True, time_out=5, raise_if_not_found=False)

    def test_raises_claim_reward_when_reward_missing_and_arena_inactive(self):
        task = make_task()
        task.walk_to_treasure.side_effect = WaitFailedException()
        task.wait_combat.return_value = False
        # 领奖识别失败转成可恢复异常，交给 farm_tacet 退本重进。
        with self.assertRaises(ClaimRewardException):
            task.clear_tacet_and_reach_reward()
        self.assertEqual(1, task.combat_once.call_count)

    def test_raises_claim_reward_when_not_in_realm(self):
        task = make_task()
        task.walk_to_treasure.side_effect = WaitFailedException()
        task.in_realm.return_value = False
        with self.assertRaises(ClaimRewardException):
            task.clear_tacet_and_reach_reward()
        task.wait_combat.assert_not_called()

    def test_raises_claim_reward_after_one_resume_still_fails(self):
        task = make_task()
        # 续战一次后再次找不到领奖点 → 可恢复异常，不再无限重试。
        task.walk_to_treasure.side_effect = [WaitFailedException(), WaitFailedException()]
        with self.assertRaises(ClaimRewardException):
            task.clear_tacet_and_reach_reward()
        self.assertEqual(2, task.combat_once.call_count)
        self.assertEqual(2, task.walk_to_treasure.call_count)


class TestRechallengeTacet(unittest.TestCase):
    def test_clicks_ocr_detected_button(self):
        task = make_task()
        button = Mock()
        task.ocr = Mock(return_value=[button])
        task.wait_until = lambda condition, **kwargs: condition()
        task.click = Mock()
        task.click_relative = Mock()
        task.wait_click_skip_dialog_confirm = Mock()

        task.rechallenge_tacet()

        task.click.assert_called_once_with(button, after_sleep=0.2)
        task.click_relative.assert_not_called()
        task.wait_click_skip_dialog_confirm.assert_called_once()

    def test_falls_back_to_fixed_coordinate_when_no_ocr_match(self):
        task = make_task()
        task.ocr = Mock(return_value=[])
        task.wait_until = lambda condition, **kwargs: None
        task.click = Mock()
        task.click_relative = Mock()
        task.wait_click_skip_dialog_confirm = Mock()

        task.rechallenge_tacet()

        task.click.assert_not_called()
        task.click_relative.assert_called_once_with(0.640, 0.851, hcenter=True, after_sleep=0.2)
        task.wait_click_skip_dialog_confirm.assert_called_once()


class TestExitTacetRewardScreen(unittest.TestCase):
    def _make_exit_task(self):
        task = TacetTask.__new__(TacetTask)
        task.in_team_and_world = Mock(return_value=False)
        task.dismiss_companion_milestone_popup = Mock(return_value=False)
        task.ocr = Mock(return_value=[])
        task.click = Mock()
        task.click_relative = Mock()
        task.wait_in_team_and_world = Mock(return_value=True)
        task.ensure_main = Mock()
        return task

    def test_exit_clicks_ocr_exit_button_and_returns(self):
        task = self._make_exit_task()
        btn = Mock()
        task.ocr.return_value = [btn]

        task._exit_tacet_reward_screen()

        task.click.assert_called_once_with(btn, after_sleep=0.5)
        task.click_relative.assert_not_called()
        task.ensure_main.assert_not_called()

    def test_exit_retries_when_first_click_misses_then_succeeds(self):
        task = self._make_exit_task()
        task.wait_in_team_and_world.side_effect = [False, True]

        task._exit_tacet_reward_screen()

        self.assertEqual(task.click_relative.call_count, 2)
        task.ensure_main.assert_not_called()

    def test_exit_dismisses_companion_popup_and_returns(self):
        task = self._make_exit_task()
        task.dismiss_companion_milestone_popup.return_value = True
        task.wait_in_team_and_world.return_value = True

        task._exit_tacet_reward_screen()

        task.dismiss_companion_milestone_popup.assert_called_once()
        task.click.assert_not_called()
        task.click_relative.assert_not_called()

    def test_exit_falls_back_to_ensure_main_after_three_failures(self):
        task = self._make_exit_task()
        task.wait_in_team_and_world.return_value = False

        task._exit_tacet_reward_screen()

        self.assertEqual(task.click_relative.call_count, 3)
        task.ensure_main.assert_called_once_with(time_out=120)


class TestCompanionMilestonePopup(unittest.TestCase):
    def _make_base_task(self):
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        task.tr = str
        task.log_info = Mock()
        task.click = Mock()
        task.click_relative = Mock()
        task.back = Mock()
        task.ocr = Mock(return_value=[])
        return task

    def test_dismisses_gift_popup_and_closes_companion_page(self):
        task = self._make_base_task()
        gift_btn = Mock()
        header = Mock()
        task.ocr.side_effect = [[gift_btn], [header], []]

        self.assertTrue(task.dismiss_companion_milestone_popup())
        task.click.assert_called_once_with(gift_btn, after_sleep=1.5)
        task.back.assert_called_once_with(after_sleep=1.5)
        task.click_relative.assert_not_called()

    def test_closes_companion_page_with_close_button_fallback_when_back_fails(self):
        task = self._make_base_task()
        header = Mock()
        task.ocr.side_effect = [[], [header], [header]]

        self.assertTrue(task.dismiss_companion_milestone_popup())
        task.back.assert_called_once_with(after_sleep=1.5)
        task.click_relative.assert_called_once_with(0.945, 0.095, after_sleep=1.5)

    def test_returns_false_when_no_companion_popup(self):
        task = self._make_base_task()

        self.assertFalse(task.dismiss_companion_milestone_popup())
        task.click.assert_not_called()
        task.back.assert_not_called()
        task.click_relative.assert_not_called()


if __name__ == '__main__':
    unittest.main()
