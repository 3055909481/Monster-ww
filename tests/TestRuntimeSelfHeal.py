"""运行期自愈守卫：观测层刷新捕获 + 输入层释放残留，不改战斗轴。"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH_SRC = (ROOT / 'src/runtime_diagnostics_patch.py').read_text(encoding='utf-8')
COMBAT_SRC = (ROOT / 'src/task/AutoCombatTask.py').read_text(encoding='utf-8')


def _function_source(source, name):
    tree = ast.parse(source)
    node = next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(source, node)


class RuntimeSelfHealTest(unittest.TestCase):

    def test_patch_has_bounded_stale_frame_detection(self):
        self.assertIn('_RECENT_INPUT_SECONDS = 2.0', PATCH_SRC)
        self.assertIn('_STALE_FRAME_SECONDS = 5.0', PATCH_SRC)
        self.assertIn('_RECOVERY_COOLDOWN_SECONDS = 30.0', PATCH_SRC)
        self.assertIn('def _observe_frame(self, frame):', PATCH_SRC)
        self.assertIn('def _recover_from_stall(self, reason):', PATCH_SRC)
        self.assertIn('hash(frame[::40, ::40].tobytes())', PATCH_SRC)
        self.assertIn('_recover_from_stall(self, \'frame unchanged', PATCH_SRC)

    def test_stall_recovery_rebuilds_capture_without_releasing_inputs(self):
        recover = _function_source(PATCH_SRC, '_recover_from_stall')
        self.assertIn('self.close()', recover)
        self.assertIn('self.start_or_stop()', recover)
        self.assertIn('window.bring_to_front()', recover)
        # 画面卡住时不能松开蓄力键，否则会改变战斗轴。
        self.assertNotIn('release_all_inputs()', recover)

    def test_release_all_inputs_uses_original_methods(self):
        release = _function_source(PATCH_SRC, 'release_all_inputs')
        self.assertIn("_ORIGINALS.get(name)", release)
        self.assertIn("('send_key_up', _INPUT_STATE['held_keys'])", release)
        self.assertIn("('mouse_up', _INPUT_STATE['held_buttons'])", release)
        self.assertIn('keys.clear()', release)

    def test_combat_task_uses_soft_reset_and_input_release(self):
        self.assertIn('def _release_stuck_inputs(self):', COMBAT_SRC)
        self.assertIn("getattr(self, 'release_held_inputs', None)", COMBAT_SRC)
        self.assertIn('runtime_diagnostics_patch.release_all_inputs()', COMBAT_SRC)
        self.assertNotIn('self.switch_next_char(current)', COMBAT_SRC)


if __name__ == '__main__':
    unittest.main()
