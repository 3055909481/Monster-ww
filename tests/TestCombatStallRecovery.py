"""战斗轮换卡住时的诊断与强制切人守卫。

日志现象：Linnai 解放后等协奏值 1.2s 超时，随后没有后续切人日志，
用户手动切角色才恢复。这里锁住「记录现场 + 强制切人」的兜底链路。
"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from src.char.BaseChar import BaseChar
from src.task.AutoCombatTask import AutoCombatTask

ROOT = Path(__file__).resolve().parents[1]


class TestCombatStallRecovery(unittest.TestCase):

    def test_auto_combat_has_bounded_stall_watchdog(self):
        source = (ROOT / 'src/task/AutoCombatTask.py').read_text(encoding='utf-8')
        self.assertIn('ROTATION_STALL_SECONDS = 15.0', source)
        self.assertIn('def _recover_stalled_rotation(self, current):', source)
        self.assertIn("self._diag_screenshot('auto_combat_stalled_rotation')", source)
        self.assertIn('self.switch_next_char(current)', source)
        self.assertIn('elif now - rotation_stall_start > self.ROTATION_STALL_SECONDS:', source)

    def test_linnai_logs_con_wait_timeout_and_skips_second_liberation(self):
        source = (ROOT / 'src/char/Linnai.py').read_text(encoding='utf-8')
        self.assertIn("'Linnai con-full wait timed out after liberation; con={} lib_cd={}'", source)
        self.assertIn("self.task._diag_screenshot('linnai_con_full_timeout')", source)
        self.assertIn('self._con_wait_timed_out = True', source)
        self.assertIn('not getattr(self, \'_con_wait_timed_out\', False)', source)

    def test_stalled_rotation_forces_recovery(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.config = {'Use Liberation': True}
        task.scene = Mock(in_team=Mock(return_value=True))
        task.in_team_and_world = Mock(return_value=True)
        task.in_world = Mock(return_value=True)
        task.switch_healer = Mock()
        task.combat_end = Mock()
        task.warm_up_char_features = Mock()
        task.in_combat = Mock(side_effect=[True, False])
        task.in_liberation = False
        task.get_current_char = Mock(return_value=None)
        task._recover_stalled_rotation = Mock()

        char = BaseChar(task, 0, char_name='stalled_team')
        char.is_current_char = True
        char.perform = Mock()
        task.get_current_char.return_value = char

        task.ROTATION_STALL_SECONDS = -1  # 强制触发，避免依赖真实耗时
        task.run_auto_combat()

        task._recover_stalled_rotation.assert_called_once_with(char)
        char.perform.assert_called_once()
        task.combat_end.assert_called_once()


if __name__ == '__main__':
    unittest.main()
