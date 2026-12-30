import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.cube_duel.CubeDuelBattleTask import BattleDecision, CubeDuelBattleTask
from src.cube_duel.engine.dp_solver import DpTableBank
from src.cube_duel.engine.models import BattlePhase
from src.cube_duel.vision.battle_recognizer import BattleRecognizer


class TestCubeDuelGuard(unittest.TestCase):

    def test_disabled_by_default_grouped_and_lazy(self):
        task = CubeDuelBattleTask(Mock(), Mock())
        self.assertFalse(task.default_config['_enabled'])
        self.assertEqual(task.group_name, '版本活动')
        self.assertIsNone(task._rules)
        self.assertIsNone(task._scoring)
        self.assertIsNone(task._recognizer)
        self.assertIsNotNone(BattleDecision)

    def test_dp_table_bank_loads(self):
        self.assertTrue(DpTableBank().loaded)

    def test_non_battle_settlement_never_clicks(self):
        task = CubeDuelBattleTask(Mock(), Mock())
        task.config = {}
        task.click = Mock()
        task.click_box = Mock()
        task._in_battle = False
        task._pending_auto_retry = False
        task._try_passive_challenge_scan = Mock()
        task._rules = Mock()
        task._scoring = Mock()
        task._recognizer = Mock(detect_phase=Mock(return_value=BattlePhase.DEFEAT))
        self.assertFalse(task.run())
        task.click.assert_not_called()
        task.click_box.assert_not_called()

    def test_detect_phase_skips_generic_popups_and_bare_x_when_out_of_battle(self):
        rec = BattleRecognizer.__new__(BattleRecognizer)
        task = Mock(_in_battle=False)
        calls = []

        def fake_ocr(_task, roi):
            calls.append(roi)
            # Return noisy non-Cube-Duel text including bare 'X', '点击空白', '玩法说明'
            return '点击任意空白处继续 玩法说明 X 再次挑战'

        with patch('src.cube_duel.vision.battle_recognizer._ocr_text', side_effect=fake_ocr):
            phase = rec.detect_phase(task)
        self.assertEqual(phase, BattlePhase.OUT_OF_BATTLE)
        # Must NOT OCR popup/tutorial/result settlement regions when out of battle.
        self.assertLessEqual(len(calls), 7)

        # Strict 2.0X speed text still enters battle.
        with patch('src.cube_duel.vision.battle_recognizer._ocr_text', return_value='2.0X'):
            self.assertEqual(rec.detect_phase(Mock(_in_battle=False)), BattlePhase.ANIMATION_WAIT)


if __name__ == '__main__':
    unittest.main()
