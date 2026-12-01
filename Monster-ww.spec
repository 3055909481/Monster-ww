"""PyInstaller spec for the Monster-ww full-update portable build.

The GUI window belongs to this exe directly (unlike the old pyappify layout
where pythonw.exe hosted it), so Windows taskbar grouping reads our VERSIONINFO
(ProductName=Monster-ww) instead of "Python". This is the same approach xjtu-ww
uses; the difference is our framework package is ``Mon`` (a fork of ``ok``),
and we run elevated because we control the game window.

Build steps (see portable-release.yml):
  1. Cython-compile src/**/*.py + config.py into .pyd (source obfuscation).
  2. build_char_sources.py snapshots built-in character code.
  3. PyInstaller bundles everything into dist/Monster-ww/.
"""
from pathlib import Path
import os
import re

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

root = Path(SPECPATH)

# Static resources the runtime reads relative to the executable directory.
datas = [(str(root / name), name) for name in ('assets', 'icons', 'i18n', 'workshop_bundle')]
datas += [(str(root / name), '.') for name in ('LICENSE.txt', 'README.md')]

# Character-source snapshots for the workshop "edit built-in character" feature.
char_sources = root / 'build' / 'char_sources'
if not (char_sources / 'BaseChar.py').is_file():
    raise RuntimeError('Run .github/scripts/build_char_sources.py before packaging.')
datas.append((str(char_sources), 'char_sources'))

# Cython-compiled application modules ship as .pyd (no readable source).
compiled = sorted(root.glob('src/**/*.cp312-win_amd64.pyd'))
if not compiled:
    raise RuntimeError('Compiled src/*.pyd modules are missing; run build_ext first.')
for module in compiled:
    datas.append((str(module), str(module.parent.relative_to(root))))
if (root / 'config.cp312-win_amd64.pyd').is_file():
    datas.append((str(root / 'config.cp312-win_amd64.pyd'), '.'))
# Patch modules must stay as source (runtime monkeypatches need real descriptors).
# This list mirrors setup.py EXCLUDE_FILES so the offline build keeps exactly the
# same source modules the online slim build keeps.
for name in ('__init__.py', 'identity.py', 'schedule_patch.py', 'schedule_serials.py',
             'adaptive_interval.py', 'team_overlay.py', 'click_jitter.py', 'log_crypto.py',
             'humanize_patch.py', 'daily_report.py'):
    src = root / 'src' / name
    if src.is_file():
        datas.append((str(src), 'src'))
# Offline build has no PyAppify launcher and no in-app updater; src/updater.py is
# compiled to .pyd like other src modules and never installed at runtime.

# .pyd 模块由 datas 原样复制到 exe 同级 src/ 下，运行时靠 sys.path 加载
# （xjtu 同款模式）。patch 模块是源码，显式列出确保被记录。
hiddenimports = collect_submodules('src')
hiddenimports += ['src.identity', 'src.schedule_patch', 'src.schedule_serials',
                  'src.adaptive_interval', 'src.team_overlay', 'src.click_jitter',
                  'src.log_crypto', 'src.humanize_patch', 'src.daily_report']
# config.py (compiled to config.pyd) imports this pure helper; PyInstaller
# cannot see through the .pyd, so name it explicitly.
hiddenimports += ['adb_probe']
# pywin32 的 PyTime.__str__ 在运行时动态 import win32timezone（纯 Python 模块，
# PyInstaller 静态分析看不到）。漏收会让计划任务 COM 解析整体失败：界面显示
# 「未知」、下次运行为空、任务删不掉。显式收集，并在 TestSourceWhitelist 守卫。
hiddenimports += ['win32timezone']
binaries = collect_dynamic_libs('openvino')
# Offline build ships no updater; update_core.py is not part of this package.
# config.py still imports pyappify for the version string, so keep it bundled.
hiddenimports += ['pyappify']
# Our framework fork is named Mon (upstream is ok). Workshop character code
# still imports "ok"; identity.py aliases ok -> Mon at runtime, so we only
# need to bundle Mon here.
# adbutils ships adb.exe as package data; collect_all keeps the binary next to
# the frozen app so ADB device discovery works without an Android SDK.
# pynput resolves its platform backend via importlib at runtime, so PyInstaller
# cannot see pynput.keyboard._win32 / pynput.mouse._win32 / pynput._util.win32
# through static analysis. Without collect_all the frozen app fails on first
# PynputInteraction use with "'builtin_function_or_method' object has no
# attribute 'argtypes'" (the win32 backend's ctypes setup never runs).
for package in ('Mon', 'onnxocr', 'adbutils', 'pynput'):
    package_data, package_binaries, package_imports = collect_all(package)
    datas += package_data
    binaries += package_binaries
    # Mon.gui is a compatibility namespace: its __init__ extends __path__ to
    # Mon.ui.qt, so collect_submodules() lists 98 alias names that do not exist
    # on disk (Mon.gui.MainWindow -> Mon.ui.qt.MainWindow). The real modules are
    # collected under Mon.ui.qt.*; asking PyInstaller for the aliases only adds
    # noise and can break the frozen import graph.
    hiddenimports += [name for name in package_imports
                      if not (package == 'Mon' and name.startswith('Mon.gui.'))]

# PySide6 plugins (platforms/styles/imageformats) are found by PyInstaller's hook.
# OpenCV and Playwright need their runtime data.
try:
    cv_data, cv_bin, cv_imports = collect_all('cv2')
    datas += cv_data
    binaries += cv_bin
    hiddenimports += list(cv_imports)
except Exception:
    pass
try:
    pw_data, pw_bin, pw_imports = collect_all('playwright')
    datas += pw_data
    binaries += pw_bin
    hiddenimports += list(pw_imports)
except Exception:
    pass
# 日志加密用 cryptography 的 Fernet；50.x 带 Rust 扩展二进制，显式收集避免
# 离线包运行时报 "No module named cryptography.hazmat.bindings._rust"。
try:
    cg_data, cg_bin, cg_imports = collect_all('cryptography')
    datas += cg_data
    binaries += cg_bin
    hiddenimports += list(cg_imports)
except Exception:
    pass

# Qt uses the ICU ABI supplied by Windows, not a third-party copy on PATH.
app_version = os.environ.get('APP_VERSION', 'dev')
version_file = root / 'build' / 'version.txt'
version_file.parent.mkdir(parents=True, exist_ok=True)
version_file.write_text(app_version, encoding='utf-8')
datas.append((str(version_file), '.'))

match = re.match(r'^v?(\d+)\.(\d+)\.(\d+)(?:-|$)', app_version)
file_version = tuple(map(int, match.groups())) + (0,) if match else (0, 0, 0, 0)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=file_version, prodvers=file_version),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'Monster-ww'),
            StringStruct('FileVersion', app_version),
            StringStruct('InternalName', 'monsterww'),
            StringStruct('OriginalFilename', 'Monster-ww.exe'),
            StringStruct('ProductName', 'Monster-ww'),
            StringStruct('ProductVersion', app_version),
            StringStruct('Comments', 'Monster-ww portable build.'),
        ])]),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ],
)

analysis = Analysis(
    [str(root / 'main.py')],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
)
analysis.binaries = [entry for entry in analysis.binaries
                     if Path(entry[0]).name.lower() != 'icuuc.dll'
                     and not Path(entry[0]).name.lower().startswith('icudt')]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    # Keep Chinese logs readable on Windows installations using other code pages.
    [('X utf8', None, 'OPTION')],
    exclude_binaries=True,
    name='Monster-ww',
    console=False,
    icon=str(root / 'icons' / 'icon.ico') if (root / 'icons' / 'icon.ico').is_file()
         else str(root / 'icons' / 'icon.png'),
    version=version_info,
    # No forced elevation: users who need to control an elevated game window
    # must right-click -> Run as administrator themselves. PyInstaller defaults
    # to asInvoker when no manifest/uac_admin is given.
    contents_directory='.',
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    name='Monster-ww',
)
