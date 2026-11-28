"""守卫：保持源码的 patch 模块在四个发布白名单里同步。

新增 patch 模块（必须保留 .py 不能编译成 .pyd）时，要同时更新：
  * setup.py 的 EXCLUDE_FILES（不编译）
  * Monster-ww.spec 的源码名单 + hiddenimports（离线包带源码）
  * portable-release.yml 的 $keepSource / $required / $sourceLeak（在线 slim tag）

漏掉任何一处，在线发布会在 "Create slim release tag" 步骤报
"No compiled module for ...; refusing to ship an uncompiled source." 红灯。
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = (ROOT / 'setup.py').read_text(encoding='utf-8')
SPEC = (ROOT / 'Monster-ww.spec').read_text(encoding='utf-8')
WORKFLOW = (ROOT / '.github' / 'workflows' / 'portable-release.yml').read_text(encoding='utf-8')

# 所有必须保持源码的 patch 模块（Cython 编译后 cyfunction 不绑定 self）
SOURCE_MODULES = ('identity.py', 'schedule_patch.py', 'adaptive_interval.py',
                  'team_overlay.py', 'click_jitter.py', 'log_crypto.py',
                  '__init__.py', 'recorder.py')


def _slice(text, start_marker, end_marker):
    begin = text.index(start_marker)
    end = text.index(end_marker, begin) if end_marker else len(text)
    return text[begin:end]


class TestSourceWhitelist(unittest.TestCase):

    def test_setup_excludes_all_patch_modules(self):
        block = re.search(r'EXCLUDE_FILES\s*=\s*\{(.*?)\}', SETUP, re.S).group(1)
        for name in SOURCE_MODULES:
            self.assertIn(name, block, f'setup.py 未排除 {name}')

    def test_spec_keeps_all_patch_modules_as_source(self):
        block = re.search(r"# Patch modules must stay as source.*?for name in \((.*?)\):",
                          SPEC, re.S).group(1)
        for name in SOURCE_MODULES:
            if name == 'recorder.py':
                continue  # spec 用单独的 recorder_source 变量处理
            self.assertIn(name, block, f'.spec 源码名单缺 {name}')
        self.assertIn("root / 'src' / 'recorder' / 'recorder.py'", SPEC)
        for name in SOURCE_MODULES:
            if name in ('__init__.py', 'recorder.py'):
                continue
            self.assertIn(f"'src.{name[:-3]}'", SPEC, f'.spec hiddenimports 缺 {name}')

    def test_workflow_keep_source(self):
        block = re.search(r'\$keepSource\s*=\s*@\((.*?)\)', WORKFLOW, re.S).group(1)
        for name in SOURCE_MODULES:
            self.assertIn(f"'{name}'", block, f'workflow $keepSource 缺 {name}')

    def test_workflow_required_files(self):
        block = _slice(WORKFLOW, '$required = @(', ')')
        for name in SOURCE_MODULES:
            if name in ('__init__.py', 'recorder.py'):
                continue  # 包内不需要显式校验这两个
            self.assertIn(f"'src\\{name}'", block, f'workflow $required 缺 src\\{name}')

    def test_workflow_source_leak_whitelist(self):
        block = _slice(WORKFLOW, '$sourceLeak = @(', '})')
        for name in SOURCE_MODULES:
            # workflow 里写的是单引号 PowerShell 字符串 '\\identity\.py\s*$'
            needle = "'\\\\" + name[:-3] + r"\.py"
            self.assertIn(needle, block,
                          f'workflow $sourceLeak 白名单缺 {name}')


if __name__ == '__main__':
    unittest.main()
