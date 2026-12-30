import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from src.combat import axis_settings
from src.task import BaseWWTask as bw
from src.task.BaseWWTask import BaseWWTask, invert_for_ocr
from src.task.FarmEchoTask import FarmEchoTask
from src import cloud_input, reward_dungeon_recovery


class TestCloudPointerLockAndOcr(unittest.TestCase):

    def test_invert_for_ocr(self):
        self.assertIsNone(invert_for_ocr(None))
        img = np.array([[[0, 100, 255]]], dtype=np.uint8)
        out = invert_for_ocr(img)
        np.testing.assert_array_equal(out, np.array([[[255, 155, 0]]], dtype=np.uint8))

    def test_ocr_match_with_invert_normal_hit_skips_second_pass(self):
        task = BaseWWTask.__new__(BaseWWTask)
        hit = [Mock(name='吸收')]
        task.ocr = Mock(return_value=hit)
        task.log_debug = Mock()
        res = task.ocr_match_with_invert(0, 0, 1, 1, match=['吸收'])
        self.assertEqual(res, hit)
        self.assertEqual(task.ocr.call_count, 1)

    def test_ocr_match_with_invert_falls_back_on_empty(self):
        task = BaseWWTask.__new__(BaseWWTask)
        hit = [Mock(name='吸收')]
        task.ocr = Mock(side_effect=[[], hit])
        task.log_debug = Mock()
        res = task.ocr_match_with_invert(0, 0, 1, 1, match=['吸收'])
        self.assertEqual(res, hit)
        self.assertEqual(task.ocr.call_count, 2)
        self.assertIs(task.ocr.call_args_list[1].kwargs['frame_processor'], invert_for_ocr)

    def test_combat_end_notice_matches_and_ignores_condition(self):
        self.assertIsNotNone(bw.COMBAT_END_NOTICE_RE.search('挑战成功'))
        self.assertIsNotNone(bw.COMBAT_END_NOTICE_RE.search('Challenge Complete'))
        self.assertIsNone(bw.COMBAT_END_NOTICE_RE.search('挑战完成条件'))

    def test_pickup_prompt_white_lines_present(self):
        task = BaseWWTask.__new__(BaseWWTask)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        # Draw two horizontal white lines inside PICKUP_PROMPT_BOX
        frame[400:402, 600:1200] = 250
        frame[560:562, 600:1200] = 250
        task._executor = Mock(frame=frame)
        self.assertTrue(task.pickup_prompt_white_lines_present())

    def test_browser_capture_pointer_lock_auto_downgrade(self):
        from Mon.device.capture_methods.browser import BrowserCaptureMethod
        cap = BrowserCaptureMethod.__new__(BrowserCaptureMethod)
        cap.config = {'pointer_lock_mode': 'real'}
        cap._automation_active = False
        cap.pointer_lock_mode = 'real'
        cap.pointer_lock_epoch = 0
        cap._last_point = (0.0, 0.0)
        cap.page = None
        cap.loop = Mock(is_running=Mock(return_value=False))
        self.assertEqual(cap._pointer_lock_mode(), 'real')
        self.assertTrue(cap.set_automation_active(True))
        self.assertEqual(cap._pointer_lock_mode(), 'off')
        self.assertEqual(cap.pointer_lock_mode, 'off')
        self.assertTrue(cap.set_automation_active(False))
        self.assertEqual(cap._pointer_lock_mode(), 'real')

    def test_browser_interaction_release_all_only_releases_pressed(self):
        from Mon.device.interaction_methods.browser import BrowserInteraction
        inter = BrowserInteraction.__new__(BrowserInteraction)
        inter._pressed_buttons = {'left'}
        released = []

        class FakeMouse:
            async def up(self, button='left'):
                released.append(button)

        class FakePage:
            mouse = FakeMouse()

        class FakeCapture:
            page = FakePage()

            def run_in_loop(self, coro):
                import asyncio
                return asyncio.run(coro)

        inter.capture = FakeCapture()
        inter.release_all()
        self.assertEqual(released, ['left'])
        self.assertNotIn('right', released)

    def test_skip_echo_absorb_in_farm_echo(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task.config = {'Skip Echo Absorb': True}
        task._claim_rewards = False
        task.pick_echo = Mock()
        self.assertFalse(task._pickup_boss_echo())
        task.pick_echo.assert_not_called()

    def test_esc_rechallenge_skipped_for_special_nightmare_and_claim_runs(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task._executor = Mock()
        task._in_realm = True
        task._claim_rewards = False
        task.treat_as_not_in_realm = False
        task._portrait_target = None
        task.config = {'Teleport to Boss': 'Special Nightmare'}
        self.assertFalse(task.should_esc_rechallenge_after_pickup())
        task.config = {'Teleport to Boss': 'Boss Challenge'}
        self.assertTrue(task.should_esc_rechallenge_after_pickup())
        task._claim_rewards = True
        self.assertFalse(task.should_esc_rechallenge_after_pickup())

    def test_reward_dungeon_recovery_skips_pc(self):
        task = Mock()
        task.is_browser.return_value = False
        self.assertFalse(reward_dungeon_recovery.in_reward_dungeon(task))

    def test_cloud_input_set_automation_active_delegates(self):
        capture = Mock()
        capture.set_automation_active.return_value = True
        dm = Mock(capture_method=capture)
        with patch('src.cloud_input.og', Mock(device_manager=dm)):
            self.assertTrue(cloud_input.set_automation_active(True))
        capture.set_automation_active.assert_called_once_with(True)


if __name__ == '__main__':
    unittest.main()
