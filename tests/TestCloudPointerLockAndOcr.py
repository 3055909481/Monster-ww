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

    def test_pointer_lock_bridge_js_restores_html_prototype(self):
        from Mon.device.capture_methods.browser import POINTER_LOCK_BRIDGE_JS
        self.assertIn('hasHtmlOwn', POINTER_LOCK_BRIDGE_JS)
        self.assertIn('delete HTMLElement.prototype.requestPointerLock', POINTER_LOCK_BRIDGE_JS)

    def test_invert_and_white_lines_preserve_bgra_alpha(self):
        bgra = np.array([[[10, 20, 30, 255]]], dtype=np.uint8)
        out = invert_for_ocr(bgra)
        np.testing.assert_array_equal(out, np.array([[[245, 235, 225, 255]]], dtype=np.uint8))

    def test_reward_dungeon_recovery_reraises_stop_and_fails_closed(self):
        from Mon import TaskDisabledException
        task = Mock()
        task.sleep.side_effect = TaskDisabledException('stopped')
        with self.assertRaises(TaskDisabledException):
            reward_dungeon_recovery._call(task, 'sleep', 1)
        # Task without is_browser() must fail closed (False).
        self.assertFalse(reward_dungeon_recovery.is_browser(object()))

    def test_esc_rechallenge_skips_lady_of_sea_and_closes_menu_on_miss(self):
        task = FarmEchoTask.__new__(FarmEchoTask)
        task._executor = Mock()
        task._in_realm = True
        task._claim_rewards = False
        task.treat_as_not_in_realm = False
        task._boss_profile = Mock(return_value='Lady of the Sea')
        task._teleport_mode = Mock(return_value='Boss Challenge')
        self.assertFalse(task.should_esc_rechallenge_after_pickup())

        task._boss_profile = Mock(return_value='Other')
        task.in_combat = Mock(return_value=False)
        task._find_rechallenge_text = Mock(return_value=None)
        task.wait_until = Mock(return_value=None)
        task.send_key = Mock()
        task.sleep = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        self.assertFalse(task.esc_rechallenge_after_pickup())
        # First ESC opens menu, second ESC closes menu on miss.
        self.assertEqual(task.send_key.call_count, 2)
        self.assertEqual(task.send_key.call_args_list[0].args[0], 'esc')
        self.assertEqual(task.send_key.call_args_list[1].args[0], 'esc')

    def test_combat_check_resets_notice_cache_and_checks_after_target(self):
        from src.combat.CombatCheck import CombatCheck
        task = CombatCheck.__new__(CombatCheck)
        task.scene = Mock()
        task._combat_end_notice_at = 123.0
        task._combat_end_notice_hit = True
        task.do_reset_to_false()
        self.assertEqual(task._combat_end_notice_at, -999.0)
        self.assertFalse(task._combat_end_notice_hit)

        task._in_combat = True
        task.in_liberation = False
        task._is_game_window_disconnected = Mock(return_value=False)
        task.should_start_combat_by_key = Mock(return_value=False)
        task.scene.in_combat.return_value = None
        task.check_f_break = Mock()
        task.get_current_char = Mock(return_value=None)
        task.on_combat_check = Mock(return_value=True)
        task.has_target = Mock(return_value=True)
        task.is_browser_safe = Mock(return_value=True)
        task.check_combat_end_notice = Mock(return_value=True)
        task.scene.set_in_combat.return_value = True
        self.assertTrue(task.do_check_in_combat(target=True))
        task.check_combat_end_notice.assert_not_called()

    def test_cloud_restart_allows_inline_and_preserves_capture_config(self):
        from src import cloud_restart
        parent = Mock(enabled=True)
        sub = Mock(enabled=False)
        sub.executor = Mock(current_task=parent, exit_event=Mock(is_set=Mock(return_value=False)))
        self.assertFalse(cloud_restart._is_stopped(sub))
        parent.enabled = False
        self.assertTrue(cloud_restart._is_stopped(sub))

        # Check restart_browser reads capture.config['user_data_dir'] & manager.browser_config
        capture = Mock()
        type(capture).__name__ = 'BrowserCaptureMethod'
        capture.config = {'user_data_dir': 'C:/profiles/acct1'}
        capture.user_data_dir = None
        capture.connected.return_value = True
        browser_cfg = {}
        manager = Mock(capture_method=capture, browser_config=browser_cfg, config={})
        t = Mock()
        t.enabled = True
        t.is_browser.return_value = True
        t.executor = Mock(current_task=t, exit_event=Mock(is_set=Mock(return_value=False)), device_manager=manager)
        def _fake_start(notify=False):
            manager.capture_method = capture
        manager.do_start.side_effect = _fake_start
        self.assertTrue(cloud_restart.restart_browser(t))
        self.assertEqual(browser_cfg['user_data_dir'], 'C:/profiles/acct1')

    def test_mcp_list_and_read_screenshots(self):
        import os
        import tempfile
        from PIL import Image as PILImage
        from Mon.core.mcp_runner import McpTaskRunner

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'screenshots'
            (root / 'sub').mkdir(parents=True)
            old_img = root / 'walk_to_treasure_timeout_old.png'
            new_img = root / 'sub' / 'tacet_claim_fail_1.png'
            txt_file = root / 'notes.txt'
            PILImage.new('RGB', (1920, 1080), (20, 40, 60)).save(old_img)
            PILImage.new('RGB', (1920, 1080), (100, 120, 140)).save(new_img)
            txt_file.write_text('not an image', encoding='utf-8')
            os.utime(old_img, (1000, 1000))
            os.utime(new_img, (2000, 2000))

            runner = McpTaskRunner.__new__(McpTaskRunner)
            runner.screenshot_service = Mock(screenshot_folder=str(root))

            listing = runner.list_screenshots(limit=10)
            self.assertEqual(listing['total_matched'], 2)
            self.assertEqual(listing['files'][0]['file'], 'sub/tacet_claim_fail_1.png')
            self.assertEqual(listing['files'][1]['file'], 'walk_to_treasure_timeout_old.png')

            filtered = runner.list_screenshots(contains='tacet_claim')
            self.assertEqual(filtered['returned'], 1)
            self.assertEqual(filtered['files'][0]['file'], 'sub/tacet_claim_fail_1.png')

            with self.assertRaises(ValueError):
                runner.list_screenshots(subdir='../outside')

            data_jpg, fmt_jpg = runner.read_screenshot('sub/tacet_claim_fail_1.png', max_width=640, format='jpeg')
            self.assertEqual(fmt_jpg, 'jpeg')
            self.assertTrue(data_jpg.startswith(b'\xff\xd8'))
            import io
            with PILImage.open(io.BytesIO(data_jpg)) as decoded:
                self.assertEqual(decoded.width, 640)
                self.assertEqual(decoded.height, 360)

            data_png, fmt_png = runner.read_screenshot('walk_to_treasure_timeout_old.png', max_width=0, format='png')
            self.assertEqual(fmt_png, 'png')
            self.assertTrue(data_png.startswith(b'\x89PNG'))

            with self.assertRaises(ValueError):
                runner.read_screenshot('../outside.png')
            with self.assertRaises(ValueError):
                runner.read_screenshot('notes.txt')

    def test_browser_cdp_page_on_load_and_reload(self):
        from Mon.device.browser_cdp import Page

        page = Page.__new__(Page)
        page._event_handlers = {}
        page._loaded = set()
        page._main_frame = Mock(id='main')
        page._notify = Mock()
        seen = []
        page.on('load', lambda p: seen.append(p))
        page._on_lifecycle({'name': 'load', 'frameId': 'main', 'loaderId': 'L1'})
        self.assertEqual(seen, [page])
        self.assertIn('L1', page._loaded)
        self.assertTrue(hasattr(Page, 'reload'))

    def test_open_boss_book_no_double_click_mengyan_and_scrolls_back_wuyin(self):
        from src.task.BaseWWTask import BaseWWTask

        # mengyan: OCR miss twice must only click entry (0.356, 0.882) once.
        task_m = BaseWWTask.__new__(BaseWWTask)
        task_m.log_info = Mock()
        task_m.log_debug = Mock()
        task_m.tr = lambda s, **kw: s
        task_m.sleep = Mock()
        task_m._can_probe_attr = lambda name: name == 'ocr'
        task_m.ocr = Mock(return_value=[])
        task_m.click_relative = Mock()
        task_m.click = Mock()
        task_m.open_boss_book('mengyan', after_sleep=0)
        entry_clicks = [c for c in task_m.click_relative.call_args_list if c.args[:2] == (0.356, 0.882)]
        self.assertEqual(len(entry_clicks), 1)
        self.assertEqual(task_m.click_relative.call_args_list[-1].args[:2], (0.24, 0.86))

        # wuyin: scroll down on first miss; if still missed, scroll back up before fixed fallback.
        task_w = BaseWWTask.__new__(BaseWWTask)
        task_w.log_info = Mock()
        task_w.log_debug = Mock()
        task_w.tr = lambda s, **kw: s
        task_w.sleep = Mock()
        task_w._can_probe_attr = lambda name: name == 'ocr'
        task_w.ocr = Mock(return_value=[])
        task_w.scroll_relative = Mock()
        task_w.click_relative = Mock()
        task_w.click = Mock()
        task_w.open_boss_book('wuyin', after_sleep=0)
        self.assertEqual(
            [c.args for c in task_w.scroll_relative.call_args_list],
            [(0.24, 0.55, -3), (0.24, 0.55, 3)],
        )
        task_w.click_relative.assert_called_once_with(0.24, 0.73, after_sleep=0, name='wuyin')


if __name__ == '__main__':
    unittest.main()
