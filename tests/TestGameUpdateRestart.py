"""守卫：游戏启动阶段「更新完成，游戏即将重启」弹窗的处理。

两个调用点必须覆盖：
1. BaseWWTask.wait_login —— 常规 ensure_main 登录检测；
2. CustomFlowTask._wait_for_login_or_main / _game_state —— 自定义工作流
   启动游戏后登录，否则该等待会超时并报「登录游戏失败」。
"""

import ast
import unittest
from pathlib import Path

BASE_SRC = Path('src/task/BaseWWTask.py').read_text(encoding='utf-8')
FLOW_SRC = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
BASE_TREE = ast.parse(BASE_SRC)
FLOW_TREE = ast.parse(FLOW_SRC)


def _method(tree, name):
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name)


def _method_src(source, tree, name):
    return ast.get_source_segment(source, _method(tree, name))


class TestGameUpdateRestart(unittest.TestCase):

    def test_handler_detects_both_traditional_and_simplified(self):
        cls = next(n for n in BASE_TREE.body
                   if isinstance(n, ast.ClassDef) and n.name == 'BaseWWTask')
        assign = next(n for n in cls.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name)
                              and t.id == '_GAME_UPDATE_RESTART_TEXT'
                              for t in n.targets))
        # two regexes: simplified + traditional
        self.assertEqual(len(assign.value.elts), 2)
        src = ast.get_source_segment(BASE_SRC, assign)
        self.assertIn('游戏即将重启', src)
        self.assertIn('遊戲即將重啟', src)

    def test_handler_confirms_with_fallback_and_guards_repeat(self):
        method = _method(BASE_TREE, 'handle_game_update_restart')
        src = ast.get_source_segment(BASE_SRC, method)
        self.assertIn('_update_restart_pending', src)   # anti-repeat guard
        self.assertIn('self.click(confirm', src)         # click found button
        self.assertIn('self.click(0.62, 0.62', src)      # coordinate fallback
        self.assertIn('start_device()', src)             # relaunch game

    def test_wait_login_uses_handler(self):
        src = _method_src(BASE_SRC, BASE_TREE, 'wait_login')
        self.assertIn('handle_game_update_restart', src)
        # marker cleared once back in world so a future update is handled again
        self.assertIn('_update_restart_pending = False', src)

    def test_custom_flow_launch_wait_uses_handler(self):
        src = _method_src(FLOW_SRC, FLOW_TREE, '_wait_for_login_or_main')
        self.assertIn('handle_game_update_restart(texts)', src)
        self.assertIn('return False', src)  # keep waiting after confirming

    def test_custom_flow_game_state_uses_handler(self):
        src = _method_src(FLOW_SRC, FLOW_TREE, '_game_state')
        self.assertIn('handle_game_update_restart(texts)', src)
        self.assertIn('_wait_for_login_or_main()', src)  # wait for restart


if __name__ == '__main__':
    unittest.main()
