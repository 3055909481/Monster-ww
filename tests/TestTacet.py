import os
import tempfile
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

from unittest.mock import Mock

from config import config
from Mon.test.TaskTestCase import TaskTestCase
from src.task.EchoBoxMixin import EchoBoxMixin
from src.task.TacetTask import TacetTask

config['debug'] = True


class TestTacetBookOrder(unittest.TestCase):
    def test_first_region_and_one_based_targets(self):
        task = TacetTask(Mock(), Mock())
        task.info_set = Mock()
        task.click_on_book_target = Mock()
        for number in (1, 15, 22):
            task.teleport_to_tacet(number - 1)
            task.click_on_book_target.assert_called_with(number, 22, [1, 4, 5, 5, 7])
        self.assertEqual(task.door_walk_method[9], [])
        self.assertEqual(task.door_walk_method[10], [['a', 0.3]])
        self.assertEqual(task.door_walk_method[11], [['d', 0.6]])
        self.assertEqual(task.door_walk_method[12][0], ['a', 1.5])

    def test_invalid_target_never_clicks(self):
        task = TacetTask(Mock(), Mock())
        task.tr = str
        task.info_set = Mock()
        task.click_on_book_target = Mock()
        for index in (-1, 22):
            with self.assertRaises(IndexError):
                task.teleport_to_tacet(index)
        task.click_on_book_target.assert_not_called()


class TestTacet(TaskTestCase):
    task_class = TacetTask
    config = config

    def test_find_treasure_icon(self):
        self.set_image('tests/images/treasure.png')
        treasure = self.task.find_treasure_icon()
        self.logger.info(f'find_treasure_icon1 {treasure}')
        self.assertIsNotNone(treasure)

        self.set_image('tests/images/treasure2.png')
        treasure = self.task.find_treasure_icon()
        self.logger.info(f'find_treasure_icon2 {treasure}')
        self.assertIsNotNone(treasure)

    def test_find_treasure_icon_at_every_pixel_phase(self):
        # Cropped from the 1440p frame in #1938: on odd pixels it scores only 0.79 after downscaling to 720p.
        icon = cv2.imread('tests/images/treasure_icon_1440p.png')
        for dx in (0, 1):
            for dy in (0, 1):
                with self.subTest(dx=dx, dy=dy), tempfile.TemporaryDirectory() as folder:
                    frame = np.full((1440, 2560, 3), 60, np.uint8)
                    frame[584 + dy:584 + dy + icon.shape[0], 1236 + dx:1236 + dx + icon.shape[1]] = icon
                    path = os.path.join(folder, 'frame.png')
                    cv2.imwrite(path, frame)
                    self.set_image(path)
                    self.assertIsNotNone(self.task.find_treasure_icon())


class TestEchoBoxBagTitle(unittest.TestCase):

    def test_english_bag_tab_titles(self):
        # The English client titles this tab "Valuables" (#1922).
        for title, expected in (('Valuables 54/1000', True), ('Special', True), ('Weapons 12/1000', False)):
            task = SimpleNamespace(game_lang='en_US', GAME_TEXT=EchoBoxMixin.GAME_TEXT,
                                   ocr=lambda *_, match: match.search(title))
            self.assertEqual(expected, EchoBoxMixin.is_special_inventory(task), title)


class TestTreasureDiscoveryAndCloudFallback(unittest.TestCase):

    def test_find_treasure_icon_cloud_fallback_and_minimap_filter(self):
        from unittest.mock import PropertyMock, patch
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        captured_boxes = []

        def fake_box(*args, **kwargs):
            captured_boxes.append(args)
            return object()

        minimap_hit = Mock(confidence=0.66)
        minimap_hit.center.return_value = (120, 120)
        valid_hit = Mock(confidence=0.67)
        valid_hit.center.return_value = (1100, 560)

        task.box_of_screen = fake_box
        with patch('src.task.BaseWWTask._cloud_mode', return_value=True), \
                patch.object(BaseWWTask, 'width', new_callable=PropertyMock, return_value=1920), \
                patch.object(BaseWWTask, 'height', new_callable=PropertyMock, return_value=1080):
            # Fallback ignores top-left minimap false positive.
            task.find_one = Mock(side_effect=[None, None, minimap_hit])
            self.assertIsNone(task.find_treasure_icon())
            self.assertEqual(captured_boxes[0], (0.01, 0.06, 0.99, 0.92))
            self.assertEqual(task.find_one.call_args_list[2].kwargs['threshold'], 0.64)

            # Valid fallback hit outside minimap succeeds.
            task.find_one = Mock(side_effect=[None, None, valid_hit])
            self.assertIs(task.find_treasure_icon(), valid_hit)

    def test_walk_to_treasure_nudges_to_reveal_and_logs_probe_on_timeout(self):
        from Mon import WaitFailedException
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        task.log_info = Mock()
        task.log_warning = Mock()
        task.log_debug = Mock()
        task.tr = lambda s: s
        task.find_challenge_failed_exit = Mock(return_value=False)
        task.find_f_with_claim_text = Mock(return_value=False)
        task.find_f_with_text = Mock(return_value=False)
        task.wait_until = Mock(return_value=False)
        task.next_frame = Mock()
        task.sleep = Mock()
        task.walk_until_f = Mock()
        task.box_of_screen = Mock(return_value=object())

        # Reveal icon after second nudge.
        hits = [None, None, None, Mock()]
        task.find_treasure_icon = Mock(side_effect=hits)
        task.send_key = Mock()
        task.walk_to_box = Mock(return_value=True)
        task.walk_to_treasure(send_f=False)
        self.assertGreaterEqual(task.send_key.call_count, 1)
        self.assertEqual(task.send_key.call_args_list[0].args[0], 's')

        # Timeout preserves exact error message and logs diagnostic probe.
        probe = Mock(confidence=0.58)
        probe.center.return_value = (900, 480)
        task.find_treasure_icon = Mock(return_value=None)
        task.send_key = Mock()
        task.screenshot = Mock()
        task.walk_to_box = Mock(side_effect=WaitFailedException('timeout'))
        task.find_one = Mock(return_value=probe)
        with self.assertRaisesRegex(RuntimeError, 'walk to treasure timed out waiting for treasure icon'):
            task.walk_to_treasure(send_f=False)
        task.screenshot.assert_called_with('walk_to_treasure_timeout')
        task.log_warning.assert_called()
        self.assertIn('0.580', task.log_warning.call_args[0][0])


class TestBossBookCategoryOcrAndGuard(unittest.TestCase):

    def test_open_boss_book_uses_ocr_hit_then_falls_back(self):
        from src.task.BaseWWTask import BaseWWTask

        task = BaseWWTask.__new__(BaseWWTask)
        task.tr = lambda s: s
        task.log_info = Mock()
        task.log_debug = Mock()
        task.sleep = Mock()
        task._can_probe_attr = Mock(return_value=True)
        task.click = Mock()
        task.click_relative = Mock()
        task.scroll_relative = Mock()

        ocr_hit = Mock(name='无音清剿')
        task.ocr = Mock(return_value=[ocr_hit])
        task.open_boss_book('wuyin', after_sleep=1.5)
        task.click.assert_called_once_with(ocr_hit, after_sleep=1.5)
        task.click_relative.assert_not_called()

        # When OCR returns empty both before and after scroll, fall back to fixed (0.24, 0.73).
        task.click.reset_mock()
        task.ocr = Mock(return_value=[])
        task.open_boss_book('wuyin', after_sleep=1.0)
        self.assertEqual(
            [c.args for c in task.scroll_relative.call_args_list],
            [(0.24, 0.55, -3), (0.24, 0.55, 3)],
        )
        task.click.assert_not_called()
        task.click_relative.assert_called_once_with(0.24, 0.73, after_sleep=1.0, name='wuyin')

    def test_click_latest_direct_challenge_guards_wuyin_against_simulation_rows(self):
        from src.task.BaseWWTask import BaseWWTask
        from src.task.DomainTask import DomainNotFoundException

        task = BaseWWTask.__new__(BaseWWTask)
        task.tr = lambda s: s
        task.log_warning = Mock()
        task.sleep = Mock()
        task.next_frame = Mock()
        task.open_boss_book = Mock()
        task.screenshot = Mock()
        wrong_row = {'region': False, 'nest': False, 'name': '武器与技能素材', 'direct': True, 'btn': Mock()}
        task._scan_book_rows_with_actions = Mock(return_value=([wrong_row], [], []))

        with self.assertRaises(DomainNotFoundException):
            task.click_latest_direct_challenge_in_book('wuyin', max_pages=3)
        task.open_boss_book.assert_called_once_with('wuyin')
        task.screenshot.assert_called_with('boss_book_wrong_category_wuyin')


if __name__ == '__main__':
    unittest.main()
