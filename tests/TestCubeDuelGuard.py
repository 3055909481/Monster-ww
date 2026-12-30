import unittest
from unittest.mock import Mock

from src.cube_duel.CubeDuelBattleTask import CubeDuelBattleTask
from src.cube_duel.engine.models import BattlePhase


class TestCubeDuelGuard(unittest.TestCase):

    def test_disabled_by_default_and_grouped(self):
        task = CubeDuelBattleTask(Mock(), Mock())
        self.assertFalse(task.default_config['_enabled'])
        self.assertEqual(task.group_name, '版本活动')

    def test_non_battle_settlement_never_clicks(self):
        task = CubeDuelBattleTask(Mock(), Mock())
        task.config = {}
        task.click = Mock()
        task.click_box = Mock()
        task._in_battle = False
        task._pending_auto_retry = False
        task._try_passive_challenge_scan = Mock()
        task._recognizer.detect_phase = Mock(return_value=BattlePhase.DEFEAT)
        self.assertFalse(task.run())
        task.click.assert_not_called()
        task.click_box.assert_not_called()


if __name__ == '__main__':
    unittest.main()
