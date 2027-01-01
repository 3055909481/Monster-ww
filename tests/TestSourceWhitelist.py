"""守卫：保持源码的 patch 模块在所有发布白名单里同步。

新增 patch 模块（必须保留 .py 不能编译成 .pyd）时，要同时更新：
  * setup.py 的 EXCLUDE_FILES（不编译）
  * AppRuntime.spec 的源码名单 + hiddenimports（离线包带源码）
  * portable-release.yml 的 $keepSource / $required / mustHave / $sourceLeak
  * offline-release.yml 的 $keep / Verify 名单

漏掉任何一处，在线发布会在 "Create slim release tag" 步骤报
"No compiled module for ...; refusing to ship an uncompiled source." 红灯，
或离线包 strip 步骤把必需源码删掉。
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = (ROOT / 'setup.py').read_text(encoding='utf-8')
SPEC = (ROOT / 'AppRuntime.spec').read_text(encoding='utf-8')
ONLINE = (ROOT / '.github' / 'workflows' / 'portable-release.yml').read_text(encoding='utf-8')
OFFLINE = (ROOT / '.github' / 'workflows' / 'offline-release.yml').read_text(encoding='utf-8')
SMOKE = (ROOT / '.github' / 'scripts' / 'test_portable.ps1').read_text(encoding='utf-8')

# 单一权威清单：PyInstaller/pyappify 静态分析看不到的运行时动态导入依赖。
# value = 打包收集方式：'explicit' 表示必须写进 spec 的 hiddenimports；
# 'collect_all' 表示由 collect_all(<根包>) 覆盖，只需在 smoke 校验能 import。
# 新增此类依赖只改这里，守卫会强制 spec / smoke 同步，避免「打包成功但用户
# 现场才崩」的回归（历史：humanize_patch、pynput、win32timezone 都漏出去过）。
DYNAMIC_IMPORTS = {
    'win32timezone': 'explicit',
    'pynput.keyboard._win32': 'collect_all',
    'pynput.mouse._win32': 'collect_all',
    'pynput._util.win32': 'collect_all',
}

# 所有必须保持源码的 patch 模块（Cython 编译后 cyfunction 不绑定 self）
SOURCE_MODULES = ('identity.py', 'schedule_patch.py', 'schedule_serials.py',
                  'adaptive_interval.py', 'team_overlay.py', 'click_jitter.py',
                  'log_crypto.py', 'humanize_patch.py', 'daily_report.py',
                  'runtime_hardening.py', 'peb_stealth.py', 'peb_stealth_native.py',
                  'ocr_frame_patch.py', '__init__.py')
# 需要随包发布并显式校验存在的模块（根目录 __init__.py 除外）
SHIPPED = tuple(name for name in SOURCE_MODULES if name != '__init__.py')


def _rel(name, sep):
    return 'src' + sep + name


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
            self.assertIn(name, block, f'.spec 源码名单缺 {name}')
        for name in SOURCE_MODULES:
            if name == '__init__.py':
                continue
            self.assertIn(f"'src.{name[:-3]}'", SPEC, f'.spec hiddenimports 缺 {name}')

    def test_dynamic_imports_collected_in_spec(self):
        """需显式收集的动态依赖必须进入离线包 hiddenimports。"""
        for name, mode in DYNAMIC_IMPORTS.items():
            if mode == 'explicit':
                self.assertIn(f"'{name}'", SPEC,
                              f'AppRuntime.spec hiddenimports 缺动态依赖 {name}')

    def test_collect_all_roots_cover_collect_all_deps(self):
        """collect_all 覆盖的依赖，其根包必须在 spec 的 collect_all 列表里。

        spec 用 ``for package in ('Mon', ..., 'pynput'):`` 循环调用 collect_all，
        因此根包来自这个元组，而非 collect_all(package) 的变量名。
        """
        loop = re.search(r"for\s+package\s+in\s+\((.*?)\):\s*\n\s*package_data.*?collect_all",
                         SPEC, re.S)
        roots = set(re.findall(r"'(\w+)'", loop.group(1))) if loop else set()
        for name, mode in DYNAMIC_IMPORTS.items():
            if mode == 'collect_all':
                self.assertIn(name.split('.')[0], roots,
                              f'spec collect_all 循环未包含 {name.split(".")[0]}，无法覆盖 {name}')

    def test_dynamic_imports_checked_in_smoke(self):
        """动态依赖必须进入在线包 smoke preflight，打包后即可发现缺失。"""
        for name in DYNAMIC_IMPORTS:
            self.assertIn(f'"{name}"', SMOKE,
                          f'test_portable.ps1 动态依赖校验缺 {name}')

    def test_axis_recorder_fully_removed(self):
        """跑轴记录/复盘已移除，任何发布配置都不应再引用它。"""
        self.assertFalse((ROOT / 'src' / 'recorder').exists(), 'src/recorder 应已删除')
        for text, label in ((SETUP, 'setup.py'), (SPEC, '.spec'),
                            (ONLINE, 'portable-release.yml'), (OFFLINE, 'offline-release.yml')):
            self.assertNotIn('recorder.py', text, f'{label} 仍有 recorder.py 白名单残留')
        cfg = (ROOT / 'config.py').read_text(encoding='utf-8')
        # 注释里保留恢复提示，只校验没有实际的注册行
        self.assertNotIn('["src.recorder.', cfg, 'config.py 仍注册了跑轴任务/tab')

    def test_legacy_updater_fully_removed(self):
        """旧版独立全量更新栈（MonsterUpdate.exe）已移除，统一由 PyAppify 负责更新。"""
        for rel in ('update_core.py', 'updater_app.py', 'src/updater.py',
                    'MonsterUpdate.spec', '.github/scripts/MonsterUpdater.manifest.xml'):
            self.assertFalse((ROOT / rel).exists(), f'{rel} 应已删除')
        reqs = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
        self.assertNotIn('py7zr', reqs, 'requirements.txt 不应再残留 py7zr')

    def test_online_keep_source(self):
        block = re.search(r'\$keepSource\s*=\s*@\((.*?)\)', ONLINE, re.S).group(1)
        for name in SOURCE_MODULES:
            self.assertIn(f"'{name}'", block, f'在线 $keepSource 缺 {name}')

    def test_online_required_files(self):
        block = _slice(ONLINE, '$required = @(', ')')
        for name in SHIPPED:
            path = _rel(name, '\\')
            self.assertIn(f"'{path}'", block, f'在线 $required 缺 {path}')

    def test_online_slim_must_have(self):
        block = _slice(ONLINE, '$mustHave = @(', ')')
        for name in SHIPPED:
            path = _rel(name, '/')
            self.assertIn(f"'{path}'", block, f'在线 slim mustHave 缺 {path}')

    def test_online_source_leak_whitelist(self):
        block = _slice(ONLINE, '$sourceLeak = @(', '})')
        for name in SOURCE_MODULES:
            # workflow 里写的是单引号 PowerShell 字符串 '\\identity\.py\s*$'
            needle = "'\\\\" + name[:-3] + r"\.py"
            self.assertIn(needle, block,
                          f'在线 $sourceLeak 白名单缺 {name}')

    def test_offline_keep_and_verify(self):
        keep = re.search(r'\$keep\s*=\s*@\((.*?)\)', OFFLINE, re.S).group(1)
        for name in SOURCE_MODULES:
            self.assertIn(f"'{name}'", keep, f'离线 $keep 缺 {name}')
        # 用注释锚点定位 identity 校验，避开前面编译产物校验的同名 foreach
        verify = _slice(OFFLINE, 'Verify identity isolation sources kept', 'Build offline portable app')
        for name in SHIPPED:
            path = _rel(name, '/')
            self.assertIn(f"'{path}'", verify, f'离线 Verify 缺 {path}')


if __name__ == '__main__':
    unittest.main()
