"""守卫：GUI 里用到的 kit 图标名必须是 Mon-script 已注册的内置图标。

背景：v1.0.97/v1.0.98 因 DailyReportTab 的 Button(icon='save') 使用了未注册
图标名，打包后的 app 在启动时 kit_icon() 抛 KeyError 而崩溃，Smoke-test 红灯。
框架对未知图标名没有 fallback，本地裸 Python 环境（无 Mon kit icons 模块）
又无法发现，只能把白名单固化在这里，提交前静态校验。

白名单来源：Mon-script v3.0.17-mon1 的 Mon/ui/qt/kit/icons.py :: _PATHS。
新增图标时先从框架源码确认名字存在，再更新 KIT_ICONS。
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Mon-script v3.0.17-mon1 / Mon/ui/qt/kit/icons.py :: _PATHS 的全部键
KIT_ICONS = frozenset({
    'alert', 'bell', 'bolt', 'bug', 'calendar', 'camera', 'chat', 'check',
    'chevron-down', 'chevron-left', 'chevron-right', 'chevron-up', 'code',
    'download', 'export', 'file', 'folder', 'gamepad', 'gear', 'github',
    'globe', 'grid', 'heart', 'help', 'history', 'image', 'info', 'layers',
    'link', 'minus', 'monitor', 'palette', 'panel', 'pause', 'pen', 'play',
    'plus', 'power', 'pulse', 'refresh', 'reset', 'scan', 'search', 'share',
    'stop', 'tasks', 'terminal', 'text', 'timer', 'trash', 'users',
    'window-close', 'window-maximize', 'window-minimize', 'window-restore', 'x',
})


def _collect_icon_names():
    """扫描 src/ 下所有 icon='...' 关键字参数与类属性赋值。"""
    found = []
    for path in sorted((ROOT / 'src').rglob('*.py')):
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == 'icon' and isinstance(kw.value, ast.Constant) \
                            and isinstance(kw.value.value, str):
                        found.append((rel, node.lineno, kw.value.value))
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == 'icon' \
                            and isinstance(node.value, ast.Constant) \
                            and isinstance(node.value.value, str):
                        found.append((rel, node.lineno, node.value.value))
    return found


class TestGuiIcons(unittest.TestCase):
    def test_all_icon_names_registered(self):
        bad = [(f, line, name) for f, line, name in _collect_icon_names()
               if name not in KIT_ICONS]
        self.assertEqual(bad, [], '存在未注册的 kit 图标名，打包启动会崩溃')

    def test_every_custom_tab_has_distinct_icon(self):
        """每个已注册的 CustomTab 显式声明图标，避免多个 Tab 回退成同一个 grid。"""
        config = (ROOT / 'config.py').read_text(encoding='utf-8')
        tree = ast.parse(config)
        tabs = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == 'custom_tabs' \
                            and isinstance(value, ast.List):
                        for item in value.elts:
                            if isinstance(item, (ast.List, ast.Tuple)) and len(item.elts) >= 2 \
                                    and isinstance(item.elts[1], ast.Constant):
                                tabs.append((item.elts[0].value, item.elts[1].value))
        self.assertTrue(tabs, 'config.py 未找到 custom_tabs 注册')

        icons = []
        for module_path, class_name in tabs:
            path = ROOT / (module_path.replace('.', '/') + '.py')
            src = path.read_text(encoding='utf-8')
            cls = ast.parse(src)
            found = None
            for node in ast.walk(cls):
                if isinstance(node, ast.ClassDef) and node.name == class_name:
                    for stmt in node.body:
                        if isinstance(stmt, ast.Assign):
                            for target in stmt.targets:
                                if isinstance(target, ast.Name) and target.id == 'icon' \
                                        and isinstance(stmt.value, ast.Constant):
                                    found = stmt.value.value
            self.assertIsNotNone(found, f'{class_name} 未显式声明 icon，会回退成默认 grid')
            self.assertIn(found, KIT_ICONS, f'{class_name} 的图标 {found!r} 未注册')
            icons.append(found)
        self.assertEqual(len(icons), len(set(icons)),
                         f'存在重复图标：{icons}')


if __name__ == '__main__':
    unittest.main()
