import os
import re
from pathlib import Path

import pyappify

from adb_probe import adb_config
from Mon import Box, ConfigOption, Icon
from Mon.util.GlobalConfig import create_basic_options
from src.game_launcher import get_game_launch_arguments
from src.keybar import add_settings as add_key_bar_settings
from src.task.process_feature import process_feature
from src.task.redeem_codes import codes_active
from src.task.task_icons import task_icon

# The framework enables its update card when this launcher API is callable.
# Disable it so the portable build never probes the upstream update endpoint:
# updates are handled by the launcher itself (AppRuntime.exe reads
# pyappify.yml and incrementally fetches new release tags). The app's own
# "About -> update" card stays hidden.
pyappify.get_version_list = None

version = "dev"


# Neutral app data folder name. Kept stable across builds/launches (not tied to
# the product name or the randomized runtime identity) so user data survives
# full package replacement. Existing data under the legacy product folder is
# copied over once by src.config_migration.
APPDATA_APP_DIR = "AppRuntime"


def _appdata_config_folder():
    """User data lives under %APPDATA%/AppRuntime/configs so full package
    replacement never touches accounts, schedules or run history. Falls back to
    the legacy in-app "configs" folder on non-Windows or when APPDATA is
    unavailable."""
    try:
        base = os.environ.get("APPDATA")
        if not base:
            import tempfile
            base = tempfile.gettempdir()
        path = os.path.join(base, APPDATA_APP_DIR, "configs")
        os.makedirs(path, exist_ok=True)
        return path
    except (OSError, TypeError):
        return "configs"


CONFIG_FOLDER = _appdata_config_folder()


def _find_most_recently_run_pc_exe():
    try:
        import codecs
        import struct
        import winreg
    except ImportError:
        return None

    user_assist_key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist"
    candidates = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, user_assist_key) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                guid = winreg.EnumKey(root, index)
                try:
                    with winreg.OpenKey(root, fr"{guid}\Count") as count_key:
                        for value_index in range(winreg.QueryInfoKey(count_key)[1]):
                            encoded_path, data, _ = winreg.EnumValue(count_key, value_index)
                            path = os.path.expandvars(codecs.decode(encoded_path, "rot_13"))
                            if not path.casefold().endswith(r"\wuthering waves.exe"):
                                continue
                            if not Path(path).is_file():
                                continue
                            last_run = struct.unpack_from("<Q", data, 60)[0] if len(data) >= 68 else 0
                            candidates.append((last_run, path))
                except OSError:
                    continue
    except OSError:
        return None

    return max(candidates, default=(0, None))[1]


def _find_pc_exe_from_registry():
    try:
        import winreg
    except ImportError:
        return None

    uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    registry_views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in registry_views:
            try:
                with winreg.OpenKey(root, uninstall_key, 0, winreg.KEY_READ | view) as key:
                    subkey_count = winreg.QueryInfoKey(key)[0]
                    for index in range(subkey_count):
                        try:
                            subkey_name = winreg.EnumKey(key, index)
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                display_name = _read_registry_value(subkey, "DisplayName", winreg)
                                if not _is_wuthering_waves_registry_entry(subkey_name, display_name):
                                    continue
                                for value_name in (
                                        "InstallPath", "InstallLocation", "LauncherPath",
                                        "DisplayIcon", "UninstallString"):
                                    registered_path = _read_registry_value(subkey, value_name, winreg)
                                    if game_exe := _find_pc_exe_near_registered_path(registered_path):
                                        return game_exe
                        except OSError:
                            continue
            except OSError:
                continue
    return None


def _read_registry_value(key, name, winreg):
    try:
        return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ""


def _is_wuthering_waves_registry_entry(subkey_name, display_name):
    names = f"{subkey_name} {display_name}".casefold()
    return "wuthering waves" in names or "鸣潮" in names or "鳴潮" in names


def _find_pc_exe_near_registered_path(registered_path):
    if not registered_path:
        return None

    path_text = os.path.expandvars(registered_path.strip().strip('"'))
    exe_end = path_text.casefold().find(".exe")
    if exe_end >= 0:
        path_text = path_text[:exe_end + 4]

    registered = Path(path_text)
    install_folder = registered.parent if registered.suffix.casefold() == ".exe" else registered
    candidates = (
        install_folder / "Wuthering Waves.exe",
        install_folder / "Wuthering Waves Game" / "Wuthering Waves.exe",
        install_folder.parent / "Wuthering Waves Game" / "Wuthering Waves.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


# 客户端服选择：国服 / 国际服。两台客户端 exe 同名（游戏启动程序），
# 只是安装目录不同，因此用「服务器 → 完整路径」配置区分，空值回退自动探测。
SERVER_CN = '国服'
SERVER_GLOBAL = '国际服'
SERVER_OPTIONS = (SERVER_CN, SERVER_GLOBAL)
SERVER_KEY = 'Game Server'
SERVER_PATH_KEYS = {SERVER_CN: 'CN Client Path', SERVER_GLOBAL: 'Global Client Path'}

# 全局默认运行设备：启动/刷新设备时默认选 PC 客户端，不沿用上次任务切过的非默认窗口。
DEFAULT_DEVICE_KEY = 'Default Game Device'
DEFAULT_DEVICE_PC = 'PC 客户端'
DEFAULT_DEVICE_CLOUD = '云鸣潮'
DEFAULT_DEVICE_OPTIONS = (DEFAULT_DEVICE_PC, DEFAULT_DEVICE_CLOUD)


def get_default_device():
    """Return global default game device ('pc' or 'browser'); defaults to 'pc'."""
    try:
        from Mon import og
        value = og.global_config.get_config('Basic Options').get(DEFAULT_DEVICE_KEY, DEFAULT_DEVICE_PC)
    except Exception:
        value = DEFAULT_DEVICE_PC
    norm = str(value or '').strip().lower()
    if norm in ('云鸣潮', '云游戏', 'browser', 'cloud'):
        return 'browser'
    return 'pc'
# 多账号执行时按账号临时切换服；None 表示跟随全局配置。
_server_override = None


def set_server_override(server):
    """Temporarily select a server (used per-account); None restores global."""
    global _server_override
    _server_override = server if server in SERVER_OPTIONS else None


def server_override():
    """任务运行时显式选择的服务器；未选择返回 None（用于设备窗口选择的优先级判断）。"""
    return _server_override if _server_override in SERVER_OPTIONS else None


def get_current_server():
    """Resolve the active server: per-account override, schedule arg, then global."""
    if _server_override in SERVER_OPTIONS:
        return _server_override
    try:
        # Scheduled tasks pass --schedule-server before the game is launched,
        # so the right client path is used from the very first start_device().
        from src.schedule_runtime import scheduled_server
        scheduled = scheduled_server()
        if scheduled in SERVER_OPTIONS:
            return scheduled
    except Exception:
        pass
    try:
        from Mon import og
        value = og.global_config.get_config('Basic Options').get(SERVER_KEY)
        if value in SERVER_OPTIONS:
            return value
    except Exception:
        pass
    return SERVER_CN


def configured_client_path(server=None):
    """Return the user-configured launcher path for a server, if it still exists."""
    server = server or get_current_server()
    key = SERVER_PATH_KEYS.get(server)
    if not key:
        return None
    try:
        from Mon import og
        value = og.global_config.get_config('Basic Options').get(key)
    except Exception:
        return None
    if isinstance(value, str) and value.strip():
        path = Path(os.path.expandvars(value.strip().strip('"')))
        if path.is_file():
            return str(path)
    return None


AK_ACCEL_KEY = 'Auto Accelerate Global Server with AK'
AK_EXE_KEY = 'AK Accelerator Path'


def ak_accel_enabled():
    """国际服任务是否启用 AK 自动加速；未配置/异常一律返回 False。"""
    try:
        from Mon import og
        return bool(og.global_config.get_config('Basic Options').get(AK_ACCEL_KEY, False))
    except Exception:
        return False


def ak_exe_path():
    """AK.exe 配置路径；未配置或文件不存在时返回空串（由模块用默认位置兜底）。"""
    try:
        from Mon import og
        value = og.global_config.get_config('Basic Options').get(AK_EXE_KEY, '')
        if isinstance(value, str) and value.strip():
            path = Path(os.path.expandvars(value.strip().strip('"')))
            if path.is_file():
                return str(path)
    except Exception:
        pass
    return ''


def calculate_pc_exe_path(running_path=None):
    # An explicit per-server path always wins: it is the whole point of the
    # dual-client config. Resolve task-selected server first (e.g. MultiAccount
    # / CustomFlow) before falling back to get_current_server().
    server = None
    try:
        from src.device_selection_patch import _desired_server
        server = _desired_server()
    except Exception:
        server = None
    explicit = configured_client_path(server)
    if explicit:
        return explicit
    if running_path is None:
        return _find_most_recently_run_pc_exe() or _find_pc_exe_from_registry()
    game_exe_folder = Path(running_path).parents[3]
    return str(game_exe_folder / "Wuthering Waves.exe")


def blur_area(width, height):
    blur_width = int(0.12 * width)
    blur_height = int(0.024 * height)
    return Box(width * 0.879, height * 0.976, blur_width * 0.973, blur_height * 0.994)


basic_config_option = create_basic_options(enable_blur=True)
add_key_bar_settings(basic_config_option)

def _adb_support_enabled():
    """Read 'Enable ADB Emulator Support' from Basic Options.json (default False)."""
    import json
    try:
        path = Path(CONFIG_FOLDER) / 'Basic Options.json'
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return bool(data.get('Enable ADB Emulator Support', False))
    except (OSError, ValueError):
        pass
    return False


# 自适应触发间隔的五个键并入 Basic Options，和 Trigger Interval 同处 Tasks 分组。
# key 保持英文以兼容已有配置存储；界面显示由 i18n/zh_CN 提供中文翻译。
_ADAPTIVE_KEYS = {
    'Enable Adaptive Interval': True,
    'Combat Interval Min (ms)': 1,
    'Combat Interval Max (ms)': 1,
    'Idle Interval Min (ms)': 25,
    'Idle Interval Max (ms)': 35,
}
basic_config_option.default_config.update(_ADAPTIVE_KEYS)
_basic_type = basic_config_option.config_type or {}
for _k in _ADAPTIVE_KEYS:
    _basic_type[_k] = {'group': 'Tasks', **({'min': 0} if '(ms)' in _k else {})}
_basic_type['Enable Adaptive Interval']['sub_configs'] = {
    True: [k for k in _ADAPTIVE_KEYS if k != 'Enable Adaptive Interval'],
    False: [],
}
basic_config_option.config_type = _basic_type
_basic_desc = basic_config_option.config_description
_basic_desc.update({
    'Enable Adaptive Interval': '开启后按下面的范围轮询；关闭则完全恢复框架默认行为',
    'Combat Interval Min (ms)': '战斗轮询间隔下限（毫秒），默认 1ms 与框架原值一致，上下限相同即为固定值',
    'Combat Interval Max (ms)': '战斗轮询间隔上限（毫秒），默认与下限相同保持固定节奏，不建议改小',
    'Idle Interval Min (ms)': '空闲轮询间隔下限（毫秒），越大越省资源，但启动任务的响应稍慢',
    'Idle Interval Max (ms)': '空闲轮询间隔上限（毫秒），与下限拉开可打散CPU/GPU占用尖峰；填反会自动纠正',
})

# 点击坐标微抖动：提升按钮命中率（功能稳定性，非反检测）。并入 Basic Options。
_CLICK_JITTER_KEYS = {
    'Enable Click Jitter': True,
    'Click Jitter Radius (px)': 2,
}
basic_config_option.default_config.update(_CLICK_JITTER_KEYS)
_basic_type['Enable Click Jitter'] = {
    'group': 'Tasks',
    'sub_configs': {True: ['Click Jitter Radius (px)'], False: []},
}
_basic_type['Click Jitter Radius (px)'] = {'group': 'Tasks', 'min': 0, 'max': 8}
_basic_desc.update({
    'Enable Click Jitter': '开启后点击坐标在极小范围内抖动，提升按钮命中率；关闭则恢复固定坐标',
    'Click Jitter Radius (px)': '抖动半径（像素），默认 2，最大 8；中心仍是原坐标，不会系统性偏移',
})

# 输入时序微拟人化：只打散按键按住时长（8~25ms）与拖拽轨迹，
# 不动 after_sleep / sleep / 技能节奏，避免破坏连招与任务逻辑。默认关闭。
_HUMANIZE_KEYS = {
    'Enable Humanized Timing': False,
}
basic_config_option.default_config.update(_HUMANIZE_KEYS)
for _k in _HUMANIZE_KEYS:
    _basic_type[_k] = {'group': 'Tasks'}
_basic_desc.update({
    'Enable Humanized Timing': '开启后按键按住时长改为有界随机分布（8~25ms）、拖拽路径轻微拟人化；不改变等待与技能节奏，默认关闭',
})

# 自定义基础按键按压时长：单独开关、基础毫秒数与波动范围，默认关闭（50±10ms）。
_KEY_PRESS_KEYS = {
    'Enable Custom Key Press Duration': False,
    'Base Key Press Duration (ms)': 50,
    'Key Press Duration Jitter (ms)': 10,
}
basic_config_option.default_config.update(_KEY_PRESS_KEYS)
_basic_type['Enable Custom Key Press Duration'] = {
    'group': 'Tasks',
    'sub_configs': {True: ['Base Key Press Duration (ms)', 'Key Press Duration Jitter (ms)'], False: []},
}
_basic_type['Base Key Press Duration (ms)'] = {'group': 'Tasks', 'min': 10, 'max': 150}
_basic_type['Key Press Duration Jitter (ms)'] = {'group': 'Tasks', 'min': 0, 'max': 50}
_basic_desc.update({
    'Enable Custom Key Press Duration': '开启后将键盘短按按压时长替换为下方基础时长并按配置范围微幅波动（仅作用于键盘短按，不影响鼠标 UI 点击与长按/蓄力）；关闭则沿用默认短按时长',
    'Base Key Press Duration (ms)': '键盘短按的基础按压时长（毫秒），范围 10~150，默认 50ms；仅作用于键盘短按，不影响鼠标 UI 点击与长按/蓄力',
    'Key Press Duration Jitter (ms)': '按键按压时长的波动范围（±毫秒，0 表示固定时长，默认 ±10ms，最大 ±50ms）；实际按压时长在基础值上下波动并钳制在安全区间内',
})

# 死亡处理策略：开启后副本内阵亡一律先退出副本，再去大世界找锚点复活。
# 默认关闭以保持原有行为（优先原地/信标复活），避免改变存量打法。
_DEATH_OPTION_KEYS = {
    'Exit Realm on Death': False,
}
basic_config_option.default_config.update(_DEATH_OPTION_KEYS)
for _k in _DEATH_OPTION_KEYS:
    _basic_type[_k] = {'group': 'Tasks'}
_basic_desc.update({
    'Exit Realm on Death': '开启后：刷副本/日常时角色阵亡，若身处副本则先退出副本，再到大世界找传送锚点复活；关闭则沿用原地/信标复活',
})

# 副本地区回退：所选地区的模拟/凝素副本找不到时（例如地图未解锁），
# 自动尝试其它地区的同材料/同武器副本；默认关闭以保持原有行为。
_DOMAIN_FALLBACK_KEYS = {
    'Fallback Domain Region If Not Found': False,
}
basic_config_option.default_config.update(_DOMAIN_FALLBACK_KEYS)
for _k in _DOMAIN_FALLBACK_KEYS:
    _basic_type[_k] = {'group': 'Tasks'}
_basic_desc.update({
    'Fallback Domain Region If Not Found': '开启后，模拟领域/凝素领域在所选地区找不到副本（如地图未解锁）时，自动尝试其它地区的同材料/同武器副本；全部找不到才跳过该步骤继续下一步。默认关闭，原行为不变',
})

# F9 / 运行任务前是否自动启动游戏：与「程序启动时自动启动游戏」分开控制。
# 默认开启以保持原有行为；关闭后不再由框架预启动游戏，需要工作流 start_game
# 步骤或用户手动打开客户端。
_TASK_START_OPTION_KEYS = {
    'Auto Start Game When Task Starts': True,
}
basic_config_option.default_config.update(_TASK_START_OPTION_KEYS)
for _k in _TASK_START_OPTION_KEYS:
    _basic_type[_k] = {'group': 'Game'}
_basic_desc.update({
    'Auto Start Game When Task Starts': '开启后，按 F9 或点击运行任务时会先自动启动鸣潮（原有行为）；关闭后不再预启动游戏，需由工作流 start_game 步骤或手动打开客户端。此开关优先级高于「APP启动后自动启动游戏」，关闭时程序启动自动启动也会被跳过',
})

# 客户端服选择与路径：放在 Game 分组，紧邻「Auto Start Game When App Starts」。
# 留空则沿用原有的「最近运行 → 注册表」自动探测，老用户无需改动即可保持原行为。
_SERVER_OPTION_KEYS = (SERVER_KEY, *SERVER_PATH_KEYS.values())
basic_config_option.default_config.update({DEFAULT_DEVICE_KEY: DEFAULT_DEVICE_PC,
                                           SERVER_KEY: SERVER_CN,
                                           SERVER_PATH_KEYS[SERVER_CN]: '',
                                           SERVER_PATH_KEYS[SERVER_GLOBAL]: ''})
_basic_type[DEFAULT_DEVICE_KEY] = {
    'group': 'Game', 'type': 'drop_down', 'options': list(DEFAULT_DEVICE_OPTIONS),
}
basic_config_option.default_config['Enable ADB Emulator Support'] = False
_basic_type['Enable ADB Emulator Support'] = {'group': 'Game'}
_basic_desc['Enable ADB Emulator Support'] = (
    '开启后才注册安卓模拟器/ADB 设备探测与 ADB 诊断任务；默认关闭，纯 PC 或云鸣潮用户不会扫描模拟器或启动 adb.exe。修改后需重启应用生效。'
)
_basic_type[SERVER_KEY] = {'group': 'Game', 'type': 'drop_down', 'options': list(SERVER_OPTIONS)}
for _path_key in SERVER_PATH_KEYS.values():
    _basic_type[_path_key] = {'group': 'Game', 'type': 'file_selector', 'selector_type': 'file'}
_basic_desc.update({
    DEFAULT_DEVICE_KEY: '程序启动与刷新设备时默认选中的运行设备（默认 PC 客户端）；不会沿用上一次任务切过的非默认窗口。如需在单个任务中使用其他设备，请在自定义任务流或计划任务中单独指定。',
    SERVER_KEY: '选择要启动的鸣潮客户端服务器（国服/国际服）；多账号任务可按账号单独覆盖',
    SERVER_PATH_KEYS[SERVER_CN]: '国服客户端 Wuthering Waves.exe 完整路径；留空则自动探测',
    SERVER_PATH_KEYS[SERVER_GLOBAL]: '国际服客户端 Wuthering Waves.exe 完整路径；留空则自动探测',
})

# 多余客户端清理：任务启动前**优雅关闭**非本任务所选服务器的游戏客户端，
# 避免双客户端残留导致 WGC 抓错窗口、任务卡在等主界面。默认关闭，
# 行为完全不变；只有配置了目标服务器客户端路径时才敢动手，避免误关。
# 关闭方式固定为 PostMessage(WM_CLOSE)——等价用户点窗口 X，游戏走自己的正常
# 退出流程。不做进程枚举、不做 TerminateProcess。
_EXTRA_CLIENT_OPTION_KEYS = {
    'Close Extra Wuthering Waves Clients': False,
    'Extra Client Graceful Close Timeout (s)': 20,
    'Force Kill Extra Clients If Graceful Fails': False,
}
basic_config_option.default_config.update(_EXTRA_CLIENT_OPTION_KEYS)
for _k in _EXTRA_CLIENT_OPTION_KEYS:
    _basic_type[_k] = {'group': 'Game'}
_basic_type['Close Extra Wuthering Waves Clients'] = {
    'group': 'Game',
    'sub_configs': {
        True: ['Extra Client Graceful Close Timeout (s)', 'Force Kill Extra Clients If Graceful Fails'],
        False: [],
    },
}
_basic_type['Extra Client Graceful Close Timeout (s)'] = {
    'group': 'Game', 'min': 3, 'max': 120,
}
_basic_desc.update({
    'Close Extra Wuthering Waves Clients': '开启后，任务启动前自动关闭非本任务所选服务器的其他鸣潮客户端，避免多客户端残留导致截图捕获选错窗口；关闭方式为向游戏窗口发送 WM_CLOSE（等同点窗口右上角 X），游戏正常存盘退出；默认关闭，且未配置目标客户端路径时不会关闭任何客户端',
    'Extra Client Graceful Close Timeout (s)': '发送 WM_CLOSE 后等待客户端自行退出的最长秒数；超时即放弃，不做任何强制操作',
    'Force Kill Extra Clients If Graceful Fails': '仅在优雅关闭超时后生效：允许用 TerminateProcess 强制结束客户端。默认关闭——强杀会让游戏来不及正常收尾，风险显著高于正常关窗',
})

# 整点退避：整点前 N 分钟到整点后 M 分钟关闭游戏客户端，窗口结束后若
# 确实关闭过客户端则自动重启并登录。程序后台运行即生效，无需点击启动。
_HOURLY_BACKOFF_OPTION_KEYS = {
    'Hourly Backoff Enabled': False,
    'Hourly Backoff Server': '全部',
    'Hourly Backoff Before Minutes': 5,
    'Hourly Backoff After Minutes': 5,
}
basic_config_option.default_config.update(_HOURLY_BACKOFF_OPTION_KEYS)
_basic_type['Hourly Backoff Enabled'] = {
    'group': 'Game',
    'sub_configs': {
        True: ['Hourly Backoff Server', 'Hourly Backoff Before Minutes', 'Hourly Backoff After Minutes'],
        False: [],
    },
}
_basic_type['Hourly Backoff Server'] = {
    'group': 'Game',
    'type': 'drop_down',
    'options': ['全部', '国服', '国际服'],
}
_basic_type['Hourly Backoff Before Minutes'] = {'group': 'Game', 'min': 0, 'max': 59}
_basic_type['Hourly Backoff After Minutes'] = {'group': 'Game', 'min': 0, 'max': 59}
_basic_desc.update({
    'Hourly Backoff Enabled': '开启后，仅在任务运行中时，每个整点前 N 分钟到整点后 M 分钟自动关闭对应服务器的鸣潮客户端；窗口期间客户端再次出现也会被关闭，窗口结束后若确实关闭过客户端则自动重启并登录。程序空闲（无任务）时不会关闭或重启客户端。默认关闭',
    'Hourly Backoff Server': '限制整点退避生效的服务器范围：全部（国服与国际服均退避）、国服（仅国服退避）、国际服（仅国际服退避）。默认全部',
    'Hourly Backoff Before Minutes': '整点前多少分钟开始关闭客户端，默认 5（即 7:55 开始）；0 表示整点前不退避',
    'Hourly Backoff After Minutes': '整点后多少分钟结束退避，默认 5（即 8:05 结束）；0 表示整点后不退避',
})

# 国际服自动加速：开启后，运行国际服任务前用 AK 加速器一键加速游戏国际服，
# 任务结束后停止加速并退出 AK 客户端。默认关闭以保持原行为。
_AK_ACCEL_OPTION_KEYS = {
    'Auto Accelerate Global Server with AK': False,
    'AK Accelerator Path': '',
}
basic_config_option.default_config.update(_AK_ACCEL_OPTION_KEYS)
_basic_type['Auto Accelerate Global Server with AK'] = {
    'group': 'Game',
    'sub_configs': {True: ['AK Accelerator Path'], False: []},
}
_basic_type['AK Accelerator Path'] = {'group': 'Game', 'type': 'file_selector', 'selector_type': 'file'}
_basic_desc.update({
    'Auto Accelerate Global Server with AK': '开启后，运行国际服任务时自动用 AK 加速器一键加速鸣潮国际服（gameid 4642），任务结束后停止加速、停止计时并退出 AK；失败只记日志不影响任务。默认关闭',
    'AK Accelerator Path': 'AK 加速器 AK.exe 完整路径；留空则使用默认安装位置 D:\\Program Files\\AKPlatform\\AK.exe',
})

# 窗口轮询 / 空闲探测开关（P1）：默认值改为空闲安全（懒轮询、1000ms 轮询、overlay 仅同 pid、
# 空闲期跳过设备刷新），把「应用只开着但什么都不跑」时的游戏进程探测降到最低。
_WINDOW_POLL_KEYS = {
    'Window Poll Interval (ms)': 1000,
    'Lazy Window Polling': True,
    'Verify Overlay Process': False,
    'Skip Device Refresh When Idle': True,
}
basic_config_option.default_config.update(_WINDOW_POLL_KEYS)
_basic_type['Window Poll Interval (ms)'] = {'group': 'Game', 'min': 50, 'max': 5000}
_basic_type['Lazy Window Polling'] = {'group': 'Game'}
_basic_type['Verify Overlay Process'] = {'group': 'Game'}
_basic_type['Skip Device Refresh When Idle'] = {'group': 'Game'}
_basic_desc.update({
    'Window Poll Interval (ms)': '游戏窗口状态轮询间隔（毫秒），默认 1000（范围 50~5000）。调大可降低窗口枚举频率，但任务中窗口尺寸/最小化/分辨率变化的检测也会相应变慢',
    'Lazy Window Polling': '开启（默认）后仅在任务运行/排队/启动中才轮询游戏窗口，空闲时不枚举窗口也不做进程查询。关闭后空闲期窗口连接状态/分辨率变化会自动刷新，但会持续探测游戏进程',
    'Verify Overlay Process': '开启时用进程映像路径校验登录/协议弹窗属于游戏安装目录；关闭（默认）时仅按同进程 pid 判定（不查询进程映像），仍不会把其他程序的弹窗误判为游戏 overlay',
    'Skip Device Refresh When Idle': '开启（默认）后，程序空闲（无任务运行/排队/启动）时跳过周期性设备刷新：不搜索游戏窗口、不查询进程映像、不重建捕获对象；任务一开始就会立即刷新设备列表。手动刷新设备仍然生效',
})

# 进程身份稳定性：默认固定窗口标题 / overlay 窗口类 / AUMID / 日志名 / 互斥量前缀。
# 每次启动随机化这些标识属于规避行为（进程指纹在多次启动之间变化），默认关闭。
_IDENTITY_STABILITY_KEYS = {
    'Randomize Startup Identity': False,
}
basic_config_option.default_config.update(_IDENTITY_STABILITY_KEYS)
_basic_type['Randomize Startup Identity'] = {'group': 'Game'}
_basic_desc.update({
    'Randomize Startup Identity': '开启后每次启动随机生成窗口标题与 overlay 窗口类名（并加载构建级身份配置）；关闭（默认）时全程使用固定标识。进程身份在多次启动之间变化属于规避行为，仅在需要做对照排查时开启。修改后需重启应用生效',
})

# 影子运行时层（opt-in）：PEB 命令行/环境块清洗 + 模块链表摘链 + 线程名中性化。
# 改的是本进程元数据，且摘链后可被内核态枚举发现「链表与映射不一致」，
# 属于规避行为，默认关闭。
_PEB_STEALTH_KEYS = {
    'PEB Scrubbing And Module Unlinking': False,
}
basic_config_option.default_config.update(_PEB_STEALTH_KEYS)
_basic_type['PEB Scrubbing And Module Unlinking'] = {'group': 'Game'}
_basic_desc.update({
    'PEB Scrubbing And Module Unlinking': '开启后启动时清洗本进程 PEB 中的命令行与环境块，把 CPython 运行库从模块链表摘除，并把线程名中性化（进程内可回滚，不改任务逻辑）。默认关闭；该行为会改变进程元数据，仅在需要对照排查时开启。修改后需重启应用生效',
})

key_config_option = ConfigOption('Game Hotkey', {
    'Echo Key': 'q',
    'Liberation Key': 'r',
    'Resonance Key': 'e',
    'Tool Key': 't',
    'Jump Key': 'space',
    'Dodge Key': 'lshift',
    'Wheel Key': 'tab',
    'Guidebook Key': 'f2',
    'Bag Key': 'b',
}, description='In Game Hotkey for Skills', config_description={
    'Bag Key': 'In-game hotkey used to open the Bag.',
}, show_at_tab=True, icon=Icon.GAME)

char_config_option = ConfigOption('Character Config', {
    'Iuno C6': False,
    'Roccia C6': False,
    'Chisa DPS': False,
    'Suoming DPS': False,
}, description='Character Config', show_at_tab=True, icon=Icon.PEOPLE)
char_config_option.nav_section = 'combat'

monthly_card_config_option = ConfigOption('Monthly Card Config', {
    'Check Monthly Card': True,
    'Monthly Card Time': 4
}, description='Turn on to avoid interruption by monthly card when executing tasks', config_description={
    'Check Monthly Card': 'Check for monthly card to avoid interruption of tasks',
    'Monthly Card Time': 'Your computer\'s local time when the monthly card will popup, hour in (1-24)'
})

cloud_config_option = ConfigOption('Cloud Game', {
    'Enable Cloud Game': True,
    'Compat Mode': False,
    'Screen Resolution': '1920x1080',
    'Hide System Cursor': True,
    'Middle Click Without Moving': True,
    'Mouse Lock Mode': 'Fake Lock (legacy)',
    'Enable Combat Axis': False,
}, config_type={
    'Screen Resolution': {
        'type': 'drop_down',
        'options': ['1920x1080', '1600x900', '1280x720'],
    },
    'Mouse Lock Mode': {
        'type': 'drop_down',
        'options': ['Real Pointer Lock', 'Absolute Coordinates', 'Fake Lock (legacy)'],
    },
}, config_description={
    'Enable Cloud Game': 'Turn off to remove the browser from the device list. Restart to apply.',
    'Compat Mode': 'Limit cloud ESC presses to 5 per 10 seconds and 3 per 15 seconds while returning to the main screen.',
    'Screen Resolution': 'Browser viewport size. Restart to apply.',
    'Hide System Cursor': 'Hide the pointer over the cloud game until you switch devices or disable this option.',
    'Middle Click Without Moving': 'Keep the pointer in place when centering the camera in cloud games.',
    'Mouse Lock Mode': 'How the cloud game page is allowed to lock the mouse. Fake Lock (legacy) is the default and keeps the previous behaviour. Real Pointer Lock: let the page lock it, so the platform hides its in-game pointer and camera input is exact; the window must stay in the foreground. Absolute Coordinates: refuse the lock, the pointer always follows the page coordinates and the in-game pointer stays visible.',
    'Enable Combat Axis': 'Use fixed timeline combat rotation from configs/combat_axis.json (default off; automatically falls back to character scripts on error).',
})

config = {
    'debug': False,  # Optional, default: False
    'locale': 'zh_CN',
    'custom_tasks': True,
    "gui": {
        "type": "qt",
    },
    'task_category_icons': {
        'all': task_icon('category-all'),
        'onetime': task_icon('category-onetime'),
        'trigger': task_icon('category-trigger'),
    },
    'task_category_colors': {
        'all': {'light': '#526174', 'dark': '#B5BECF'},
        'onetime': {'light': '#087C70', 'dark': '#72D9CC'},
        'trigger': {'light': '#AC3652', 'dark': '#F09AA8'},
        'group:Daily Activities': {'light': '#2668AA', 'dark': '#8ABCF0'},
        'group:Echo Management': {'light': '#8C651A', 'dark': '#E8C27C'},
        'group:Multi-account': {'light': '#7650A5', 'dark': '#C2A3EA'},
        'group:Diagnostics': {'light': '#3F6C8C', 'dark': '#8EBAD6'},
        'group:版本活动': {'light': '#B4682A', 'dark': '#F0AE72'},
        'group:周期活动': {'light': '#9A4A7A', 'dark': '#E09AC2'},
    },
    'config_folder': CONFIG_FOLDER,
    'blur_area': blur_area,
    'gui_icon': 'icons/icon.png',
    'global_configs': [basic_config_option, key_config_option, char_config_option, monthly_card_config_option, cloud_config_option],
    # Team / character-code editor. Upstream unregistered this page (commits
    # 8979325e / aa543c43) but still ships its implementation, tests and i18n,
    # so re-enable it here for this build.
    'nav_sections': [
        ('run', 'Run'),
        ('automation', 'Automation'),
        ('combat', 'Combat'),
        ('game', 'Game'),
        ('develop', 'Develop'),
    ],
    'custom_tabs': [
        ["src.gui.CharacterCodeTab", "CharacterCodeTab"],
        ["src.gui.RoutineTab", "RoutineTab"],
        ["src.gui.CustomFlowTab", "CustomFlowTab"],
        ["src.gui.TaskMonitorTab", "TaskMonitorTab"],
        ["src.gui.DailyReportTab", "DailyReportTab"],
        ["src.gui.EndgameTab", "EndgameTab"],
        ["src.gui.UserDataTab", "UserDataTab"],
        ["src.gui.OtherTab", "OtherTab"],
        # 跑轴记录/复盘暂时移除：recorder.py 的嵌套 wrapper 无法 Cython 编译，
        # 保留源码会泄露实现。代码仍在仓库，需要时恢复这行和 src/recorder/。
    ],
    'ocr': {
        'lib': 'onnxocr',
        'auto_simplify': True,
        'params': {
            'use_openvino': True,
            'use_npu': True,
        }
    },
    'plugin':True,
    'my_app': ['src.globals', 'Globals'],
    'log_export': ['src.gui.LogExport', 'open_dialog'],
    'start_timeout': 120,  # default 60
    'update_only_game_exit': True,  # if startup skipped the update check, check 10s after the game exits
    'wait_until_settle_time': 0,
    # required if using feature detection
    'template_matching': {
        'template_folder': os.path.join('assets', 'templates'),
        'default_horizontal_variance': 0.002,
        'default_vertical_variance': 0.002,
        'default_threshold': 0.8,
        'feature_processor': process_feature,
        'vcenter_features': ['monthly_card', 'skip_dialog_check'],
        'hcenter_features': ['monthly_card', 'suisui_forte3', 'message_dialog', 'claim_stamina_sign',
                             'skip_dialog_check', 'skip_quest_confirm', 'skip_quest_confirm_new',
                             'login_close', 'garden_confirm', 'garden_continue_game',
                             'garden_unpause', 'garden_get_gold', 'garden_get_purple', 'garden_get_skip',
                             'garden_not_interested_confirm', 'garden_not_interested', 'a_garden_back',
                             'garden_get_confirm_gray', 'the_garden_max', 'garden_shop_close', 'garden_new_stage',
                             'a_garden_restart', 'suisui_forte2', 'e_forte', 'f_break_full']
    },
    'windows': {  # required  when supporting windows game
        # Keep these to PC client dialogs only. Browser-window class names
        # (CefBrowserWindow / Chrome_RenderWidgetHostHWND) used to be listed
        # here, which made find_hwnd() treat the cloud-game browser window as
        # the game and randomly jump to the cloud login screen.
        'top_hwnd_class': [re.compile('CAgreementDlg'), re.compile('CLoginDlg_P_'),
                           '#32770',
                           re.compile('CNativeLoginDlg'), 'Static', 'ComboBox', 'ComboLBox', 'Button'
                           ],
        'calculate_pc_exe_path': calculate_pc_exe_path,
        'launch_arguments': get_game_launch_arguments,
        'exe': 'Client-Win64-Shipping.exe',
        'hwnd_class': 'UnrealWindow',
        # The framework renders this list as the "Choose Interaction" selector and
        # persists the user's choice across restarts. Keep PostMessage first so the
        # default stays the background mode. Pynput / PyDirect are foreground modes
        # that send real OS-level input (mouse/keyboard events) instead of posting
        # window messages, which Unreal Engine games usually honour more reliably.
        # Foreground modes require the game window to stay in front and admin rights.
        'interaction': ['PostMessage', 'Pynput', 'PyDirect'],
        # Expose all supported Windows capture methods while keeping BitBlt_RenderFull
        # first as the default; DeviceManager remembers the user's last choice.
        'capture_method': ['BitBlt_RenderFull', 'WGC', 'WGC_HDR', 'BitBlt', 'DXGI'],
        'check_hdr': False,
        'force_no_hdr': False,
        'check_auto_hdr': True,
        'check_night_light': True,
        'force_no_night_light': False,
    },
    # 本地安卓模拟器 / ADB 设备入口。 frameworks enumerate emulators only when
    # this section exists. Default to the generic (slow) screencap channel;
    # MuMu12 users can switch to the small-case "ipc" value in the device
    # connection dialog for a much faster capture path.
    **({'adb': adb_config()} if _adb_support_enabled() else {}),
    # 云游戏（需要 Win11 并安装 Chrome 或 Edge）。
    # 注册为可选设备，默认不会自动选中：device_selection_patch 把默认设备锁定
    # 为 PC，只有用户在连接面板手动选择才会切到云游戏。设备顺序由该 patch
    # 固定为 PC → 云游戏 → 安卓。
    'browser': {
        'url': 'https://mc.kurogames.com/cloud/#/',
        'resolution': (1920, 1080),
        # Edge first: existing cloud-game users have Edge profiles in cache/playwright
        # (Chrome cannot decrypt Edge App-Bound cookies). Chrome stays as the fallback.
        'channels': ['msedge', 'chrome', 'chromium'],
        'args': ['--webrtc-ip-handling-policy=default', '--force-color-profile=srgb'],
        'nick': '云游戏(需要Win11并安装Chrome或Edge)',
    },
    'window_size': {
        'width': 1200,
        'height': 800,
        'min_width': 1200,
        'min_height': 800,
    },
    'supported_resolution': {
        'ratio': '16:9',
        'resize_to': [(2560, 1440), (1920, 1080), (1600, 900), (1280, 720)],
        'min_size': (1280, 720),
        'hint': '推荐在游戏设置里改成 1920x1080 窗口模式',
    },
    'links': {
        'default': {
            'github': 'https://github.com/3055909481/Monster-ww',
            'faq': 'https://github.com/3055909481/Monster-ww'
        },
        'zh_CN': {
            'github': 'https://github.com/3055909481/Monster-ww',
            'faq': 'https://github.com/3055909481/Monster-ww',
        },
    },
    'about': """
    <p style="color:red;">
    <strong>本软件是免费开源的。</strong> 如果你被收费，请立即退款。
    </p>
    <p style="color:red;">
        <strong>本软件仅供个人使用，用于学习Python编程、计算机视觉、UI自动化等。</strong> 请勿将其用于任何营利性或商业用途。
    </p>
    <p style="color:red;">
        <strong>使用本软件可能会导致账号被封。</strong> 请在了解风险后再使用。
    </p>
""",
    'screenshots_folder': "screenshots",
    'gui_title': 'AppRuntime',  # Optional
    'game_name': 'Wuthering Waves',
    # 'coco_feature_folder': get_path(__file__, 'assets/coco_feature'),  # required if using feature detection
    'log_file': 'logs/AppRuntime.log',  # Optional, auto rotating every day
    'error_log_file': 'logs/AppRuntime_error.log',
    'launcher_log_file': 'logs/launcher.log',
    'launcher_error_log_file': 'logs/launcher_error.log',
    'version': version,
    'onetime_tasks': [  # tasks to execute
        ["src.task.DailyTask", "DailyTask"],
        ["src.task.MainQuestTask", "MainQuestTask"],
        # Listed only until the hard-coded codes expire.
        *([["src.task.RedeemCodeTask", "RedeemCodeTask"]] if codes_active() else []),
        ["src.task.FarmEchoTask", "FarmEchoTask"],
        ["src.task.NightmareNestTask", "NightmareNestTask"],
        ["src.task.TacetTask", "TacetTask"],
        ["src.task.ForgeryTask", "ForgeryTask"],
        ["src.task.SimulationTask", "SimulationTask"],
        ["src.task.CultivationTask", "CultivationTask"],
        ["src.task.MultiAccountDailyTask", "MultiAccountDailyTask"],
        ["src.task.MultiAccountConfigTask", "MultiAccountConfigTask"],
        ["src.task.MergeEchoTask", "MergeEchoTask"],
        ["src.task.EnhanceEchoTask", "EnhanceEchoTask"],
        ["src.task.ChangeEchoTask", "ChangeEchoTask"],
        ["src.task.GardenTask", "GardenTask"],
        ["src.task.TacetEliminationTask", "TacetEliminationTask"],
        ["src.task.RoutineTask", "RoutineTask"],
        ["src.task.CustomFlowTask", "CustomFlowTask"],
        ["src.task.TrainingGuideTask", "TrainingGuideTask"],
        # 版本活动（3.8）：单列分组，不并入日常活动
        ["src.task.GalGameTask", "GalGameTask"],
        ["src.task.RahaiBlocksTask", "RahaiBlocksTask"],
        # 周期活动（自动打本）
        ["src.task.TowerTask", "TowerTask"],
        ["src.task.MatrixTask", "MatrixTask"],
        ["src.task.WastesTask", "WastesTask"],
        ["src.task.ScanRosterTask", "ScanRosterTask"],
        # ADB / Android-emulator technical validation (capture + OCR + tap only).
        *([["src.task.AdbDiagnosisTask", "AdbDiagnosisTask"]] if _adb_support_enabled() else []),
        # ["src.task.DiagnosisTask", "DiagnosisTask"],
    ], 'trigger_tasks': [
        ["src.task.AutoCombatTask", "AutoCombatTask"],
        ["src.task.AutoPickTask", "AutoPickTask"],
        ["src.task.AutoLoginTask", "AutoLoginTask"],
        ["src.task.SkipDialogTask", "AutoDialogTask"],
        ["src.task.FastTravelTask", "FastTravelTask"],
        ["src.task.MouseResetTask", "MouseResetTask"],
        ["src.combat.FKeyStart", "FStartCombatTask"],
        ["src.cube_duel.CubeDuelBattleTask", "CubeDuelBattleTask"],
        # AxisRecorderTask 暂时移除（同上方 tab 说明）。
    ], 'scene': ["src.scene.WWScene", "WWScene"],
    # No `update_pyappify`: the standalone exe is the launcher, and the
    # incremental updater replaces files itself. Keeping that legacy config
    # would make MainWindow call pyappify.upgrade() on every start.

}
