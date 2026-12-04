"""战斗无进展时的软复位守卫：不注入任何战斗操作，不改战斗轴。

日志现象：Linnai 解放后等协奏值 1.2s 超时，随后没有后续切人日志，
用户手动切角色才恢复。v1.1.38 用强制切人兜底，会改变战斗轴；
v1.1.39 改为观测层/输入层自愈 + 任务级软复位。
"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from src.char.BaseChar import BaseChar
from src.task.AutoCombatTask import AutoCombatTask

ROOT = Path(__file__).resolve().parents[1]


class TestCombatNoProgressSoftReset(unittest.TestCase):

    def test_auto_combat_soft_resets_without_switching(self):
        source = (ROOT / 'src/task/AutoCombatTask.py').read_text(encoding='utf-8')
        self.assertIn('NO_PROGRESS_SECONDS = 20.0', source)
        self.assertIn('def _soft_reset_on_no_progress(self, current):', source)
        self.assertIn("self._diag_screenshot('auto_combat_no_progress')", source)
        self.assertIn('self._release_stuck_inputs()', source)
        self.assertIn("self.reset_auto_combat('auto combat made no progress')", source)
        self.assertIn('elif now - last_progress > self.NO_PROGRESS_SECONDS:', source)
        # 旧版强制切人兜底必须彻底移除，避免影响战斗轴。
        self.assertNotIn('ROTATION_STALL_SECONDS', source)
        self.assertNotIn('def _recover_stalled_rotation', source)
        self.assertNotIn('forcing switch', source)

    def test_linnai_logs_timeout_but_keeps_rotation(self):
        source = (ROOT / 'src/char/Linnai.py').read_text(encoding='utf-8')
        self.assertIn("'Linnai con-full wait timed out after liberation; con={} lib_cd={}'", source)
        self.assertIn("self.task._diag_screenshot('linnai_con_full_timeout')", source)
        self.assertNotIn('_con_wait_timed_out', source)
        self.assertIn('if self.liberation_available():', source)

    def test_no_progress_soft_resets_task_and_skips_healer_switch(self):
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.config = {'Use Liberation': True}
        task.scene = Mock(in_team=Mock(return_value=True))
        task.in_team_and_world = Mock(return_value=True)
        task.in_team = Mock(return_value=(True, 0, 3))
        task.in_world = Mock(return_value=True)
        task.switch_healer = Mock()
        task.combat_end = Mock()
        task.warm_up_char_features = Mock()
        task.in_combat = Mock(side_effect=[True, False])
        task.in_liberation = False
        task._no_progress_stalls = 0
        task.release_held_inputs = Mock()
        task.reset_auto_combat = Mock()

        char = BaseChar(task, 0, char_name='stalled_team')
        char.is_current_char = True
        char.perform = Mock()
        char.get_current_con = Mock(return_value=0.94)
        task.get_current_char = Mock(return_value=char)
        task._diag_screenshot = Mock(return_value='stall.png')
        task.switch_next_char = Mock()

        task.NO_PROGRESS_SECONDS = -1  # 强制触发，避免依赖真实耗时
        self.assertFalse(task.run_auto_combat())

        task.reset_auto_combat.assert_called_once_with('auto combat made no progress')
        task.release_held_inputs.assert_called_once()
        # 进场前的治疗切换是原战斗轴的一部分；软复位后不再追加一次。
        task.switch_healer.assert_called_once()
        task.switch_next_char.assert_not_called()
        task.combat_end.assert_not_called()
        char.perform.assert_called_once()


if __name__ == '__main__':
    unittest.main()
