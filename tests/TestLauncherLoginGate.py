"""守卫：国际服启动器「记住账号」直达页 -> 账号选择框的处理。

CustomFlowTask 登录步骤必须能把停在「点击连接」的启动器页，经
「账号 -> 确认登出 -> 登入」三步推进到原生登录框，否则会出现
「账号列表中未找到 xxx」的 WaitFailedException。
"""

import ast
import unittest
from pathlib import Path

SOURCE = Path('src/task/CustomFlowTask.py').read_text(encoding='utf-8')
TREE = ast.parse(SOURCE)


def _method(name):
    return next(n for n in ast.walk(TREE)
                if isinstance(n, ast.FunctionDef) and n.name == name)


def _src(name):
    return ast.get_source_segment(SOURCE, _method(name))


class TestLauncherLoginGate(unittest.TestCase):

    def test_three_steps_present(self):
        src = _src('_handle_launcher_login_gate')
        self.assertIn('_LOGOUT_CONFIRM_TEXT', src, '确认登出弹窗分支')
        self.assertIn('确认登出', src)
        self.assertIn('_LAUNCHER_LOGIN_TEXT', src, '登出后点「登入」分支')
        self.assertIn('Labels.switch_account', src, '点右侧「账号」按钮')

    def test_connect_text_ocr_miss_fallback(self):
        """「点击连接」OCR 漏识时用右侧菜单兜底判定。"""
        cls = next(n for n in TREE.body
                   if isinstance(n, ast.ClassDef) and n.name == 'CustomFlowTask')
        attrs = {t.id for n in cls.body if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
        self.assertIn('_LAUNCHER_CONNECT_TEXT', attrs)
        self.assertIn('_LAUNCHER_MENU_TEXT', attrs)
        src = _src('_handle_launcher_login_gate')
        self.assertIn('self.find_boxes(texts, match=self._LAUNCHER_MENU_TEXT)', src)

    def test_coordinate_fallbacks(self):
        src = _src('_handle_launcher_login_gate')
        self.assertIn('self.click(0.64, 0.63)', src)  # 确认登出
        self.assertIn('self.click(0.92, 0.20', src)   # 登入
        self.assertIn('self.click(0.92, 0.51', src)   # 账号

    def test_login_step_waits_for_combo(self):
        src = _src('_login_step')
        self.assertIn('_handle_launcher_login_gate()', src)
        self.assertIn('_login_combo()', src)
        self.assertIn('time_out=120', src)


if __name__ == '__main__':
    unittest.main()
