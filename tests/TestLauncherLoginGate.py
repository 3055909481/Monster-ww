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

    def test_switch_account_is_first_priority_without_combo(self):
        """确认找不到账号选择框(_login_combo)就先点「切换账号」, 不依赖页面文字。"""
        src = _src('_handle_launcher_login_gate')
        self.assertIn('if self._login_combo():\n            return False', src)
        self.assertIn('switch = self.find_one(Labels.switch_account', src)
        self.assertIn("self.click(switch, after_sleep=1)", src)
        # 模板分支必须在「页面文字判定」之前, 保证找不到账号框就能切换
        self.assertLess(src.index('Labels.switch_account'),
                        src.index('self._LAUNCHER_CONNECT_TEXT'),
                        '切换账号必须先于页面文字判定')

    def test_coordinate_fallbacks(self):
        """坐标只作最后兜底, 且取国服/国际服菜单中间值而非国际服固定值。"""
        src = _src('_handle_launcher_login_gate')
        self.assertIn('self.click(0.64, 0.63)', src)  # 确认登出弹窗
        self.assertNotIn('self.click(0.92, 0.20', src)  # 国际服「登入」硬编码已移除
        self.assertNotIn('self.click(0.92, 0.51', src)  # 国际服「账号」硬编码已移除
        self.assertIn('self.click(0.92, 0.54', src)   # 两服折中兜底

    def test_cn_global_both_located_by_ocr(self):
        """国服(CN_)/国际服(OS_)菜单位置不同, 按钮必须按 OCR 文本框定位。"""
        cls = next(n for n in TREE.body
                   if isinstance(n, ast.ClassDef) and n.name == 'CustomFlowTask')
        attrs = {t.id for n in cls.body if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
        self.assertIn('_LAUNCHER_ACCOUNT_TEXT', attrs, '国服「账号」文字定位')
        src = _src('_handle_launcher_login_gate')
        self.assertIn('self.click(login_boxes, after_sleep=2)', src)  # 登入不点固定坐标
        self.assertIn('self.click(account_boxes, after_sleep=1)', src)  # 账号模板未中时按 OCR
        # 「登录状态: 0」在两服底部常驻, 登入正则必须全匹配避免误点
        pattern_src = next(n.value.args[0].value for n in cls.body
                           if isinstance(n, ast.Assign)
                           and any(isinstance(t, ast.Name)
                                   and t.id == '_LAUNCHER_LOGIN_TEXT' for t in n.targets))
        self.assertIn('^\\s*(登入|登录)\\s*$', pattern_src)

    def test_login_step_waits_for_combo(self):
        # 更新重启重试重构后，账号框判定与 gate 推进统一在
        # _login_target_account 内完成，_login_step 只负责前置状态收敛。
        src = _src('_login_target_account')
        self.assertIn('_handle_launcher_login_gate()', src)
        self.assertIn('_login_combo()', src)
        self.assertIn('time_out=120', src)


if __name__ == '__main__':
    unittest.main()
