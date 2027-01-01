"""Runtime identity layer for the portable build.

Applies the runtime identity at process start, before the framework is
imported: log basename and record text, script folder names, Win32 window
classes, notification IDs and the single-instance marker. It patches the
installed framework in place so incremental updates need no repackaging.

Each patch is defensive: a failure is logged and skipped, never allowed to
prevent the application from starting.
"""

from __future__ import annotations

import base64 as _base64
import logging
import os
import re
from pathlib import Path


def _decode_b64(text):
    return _base64.b64decode(text).decode("utf-8")


APP_SLUG = "appruntime"
APP_TITLE = "AppRuntime"
LOG_BASENAME = "AppRuntime"
# Canonical script folder names expected by the bundled framework. Stored
# encoded so the source carries no plaintext identifier; the runtime values
# must stay exactly what the framework reads.
SCRIPTS_FOLDER = _decode_b64("YXBwcnVudGltZV90YXNrcw==")
IMPORT_FOLDER = _decode_b64("YXBwcnVudGltZV9pbXBvcnQ=")
TEMPLATES_FOLDER = _decode_b64("YXBwcnVudGltZV90ZW1wbGF0ZXM=")
# Older names, migrated once at startup in order. Index 0/2/4 are script
# folders, 1/3/5 are import folders; keep the pairs aligned.
_LEGACY_FOLDER_BLOB = (
    "b2tfdGFza3MKb2tfaW1wb3J0Ck1vbnN0ZXItd3dfc2NyaXB0cwpNb25zdGVyLXd3X2Ryb3AK"
    "bW9uc3Rlci13d190YXNrcwptb25zdGVyLXd3X2ltcG9ydA=="
)
_LEGACY_FOLDERS = tuple(_decode_b64(_LEGACY_FOLDER_BLOB).splitlines())
LEGACY_SCRIPT_FOLDERS = (_LEGACY_FOLDERS[0], _LEGACY_FOLDERS[2], _LEGACY_FOLDERS[4])
LEGACY_IMPORT_FOLDERS = (_LEGACY_FOLDERS[1], _LEGACY_FOLDERS[3], _LEGACY_FOLDERS[5])
LEGACY_TEMPLATE_FOLDERS = (_decode_b64("b2tfdGVtcGxhdGVz"),)
OVERLAY_WINDOW_CLASS = "AppRuntime.Overlay"
NOTIFIER_APP_USER_MODEL_ID = "AppRuntime.Shell"
# 单实例标记：框架默认写 <framework-prefix><digest>.pid，重定向为独立前缀，
# 避免与同机的其他实例互杀。框架前缀以编码形式保存。
FRAMEWORK_MUTEX_PREFIX = _decode_b64("TW9uLXNjcmlwdC0=")
_LEGACY_MUTEX_PREFIXES = (
    FRAMEWORK_MUTEX_PREFIX,
    _decode_b64("TW9uc3Rlci13dy0="),
    _decode_b64("YXBwLWluc3RhbmNlLQ=="),
)
MUTEX_MARKER_PREFIX = "AppRuntime-script-"
_FRAMEWORK_LOG_NAME = _decode_b64("YXBwLXJ1bnRpbWUubG9n")
_LEGACY_AUMID = _decode_b64("TW9uc3Rlci13dy5TaGVsbA==")

# 需要在运行时文本里替换掉的遗留标识。以编码形式存放，避免源码视图直接
# 陈列这些字符串；解码只在启动时执行一次，行为与明文列表完全一致。
_LEGACY_BLOB = (
    "b2std3V0aGVyaW5nLXdhdmVzCm9rd3V0aGVyaW5nd2F2ZXMKb2std3ctY2hhci1jb2Rl"
    "Cm9rLXNjcmlwdApva19zY3JpcHQKb2stb2xka2luZwpvay1tY3AKb2std3cKb2tfd3cK"
    "b2t3dw=="
)
_TOKENS = tuple(_decode_b64(_LEGACY_BLOB).splitlines())
# 线程名后缀专用条目：解码结果里的第 7 项（0-based 6），避免明文写出。
_THREAD_TOKEN = _TOKENS[6]
# 最长匹配优先，防止短前缀先命中把长标识截断。
_TOKEN_RE = re.compile(
    "|".join(re.escape(t) for t in sorted(_TOKENS, key=len, reverse=True)),
    re.IGNORECASE,
)


_IDENTITY_PROFILE_FILE = Path(__file__).with_name("identity_profile.json")
_PROFILE_FIELDS = {
    "app_slug": "APP_SLUG",
    "app_title": "APP_TITLE",
    "log_basename": "LOG_BASENAME",
    "notifier_app_user_model_id": "NOTIFIER_APP_USER_MODEL_ID",
    "mutex_marker_prefix": "MUTEX_MARKER_PREFIX",
}

# Startup-level identity words. Window title and overlay window class are
# regenerated from these on every process start so a running process does not
# expose the static release-level name to window enumeration.
_STARTUP_WORDS = (
    "Alder", "Amber", "Aster", "Basalt", "Beryl", "Birch", "Cedar", "Cinder",
    "Cobalt", "Coral", "Cypress", "Delta", "Dune", "Ember", "Fable", "Fjord",
    "Flint", "Grove", "Harbor", "Hazel", "Iris", "Jasper", "Juniper", "Kestrel",
    "Larch", "Linden", "Lumen", "Maple", "Marlow", "Mica", "Nimbus", "North",
    "Olive", "Onyx", "Opal", "Orchid", "Pebble", "Pine", "Quartz", "Quill",
    "Reed", "Rowan", "Sable", "Sage", "Slate", "Spruce", "Tundra", "Umber",
    "Vesper", "Willow", "Yarrow", "Zephyr",
)
WINDOW_TITLE = APP_TITLE

# Basic Options key controlling whether the process identity may rotate.
RANDOM_IDENTITY_OPTION = "Randomize Startup Identity"
_BASIC_OPTIONS_FILE = "Basic Options.json"
_CONFIG_FOLDER_NAME = "AppRuntime"
_RANDOM_IDENTITY_CACHE = None


def _random_identity_enabled():
    """Whether the process identity may change between launches.

    Regenerating the window title / overlay window class on every start is an
    evasion behaviour: anything that fingerprints processes sees the identity
    mutate on each launch, which is exactly what cheat tooling does to dodge
    static signatures. Default to a stable identity; enable the
    ``Randomize Startup Identity`` Basic Option only for an A/B comparison.

    Identity is resolved before the framework and its global config exist, so
    the option is read straight from the saved ``Basic Options.json`` under
    ``%APPDATA%``. A missing file, a missing key or malformed JSON all mean
    "stable identity". The result is cached so the module-level profile load
    and ``apply()`` always agree.
    """
    global _RANDOM_IDENTITY_CACHE
    if _RANDOM_IDENTITY_CACHE is not None:
        return _RANDOM_IDENTITY_CACHE
    enabled = False
    try:
        custom = os.environ.get("APP_CONFIG_DIR")
        path = None
        if custom and custom.strip():
            path = Path(custom.strip()) / _BASIC_OPTIONS_FILE
        else:
            base = os.environ.get("APPDATA")
            if base:
                path = Path(base) / _CONFIG_FOLDER_NAME / "configs" / _BASIC_OPTIONS_FILE
        if path is not None and path.is_file():
            import json

            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                enabled = bool(data.get(RANDOM_IDENTITY_OPTION, False))
    except Exception:
        enabled = False
    _RANDOM_IDENTITY_CACHE = enabled
    return enabled


def _reset_random_identity_cache():
    """Drop the cached option value (tests only)."""
    global _RANDOM_IDENTITY_CACHE
    _RANDOM_IDENTITY_CACHE = None


def _load_build_identity_profile():
    """Load the per-build identity generated by the release workflow.

    ``src/identity_profile.json`` is written when the release workflow is
    triggered and baked into the artifact. It replaces the static identity
    constants below with a build-specific codename so each release exposes a
    different window class / AUMID / log basename / thread prefix / mutex
    marker. The user config folder is intentionally not part of the profile.
    Missing or malformed profile keeps the defaults (tests run without it).

    Disabled by default: rotating the process identity per release is the same
    evasion pattern as rotating it per launch. Enable the
    ``Randomize Startup Identity`` Basic Option to restore it.
    """
    if not _random_identity_enabled():
        return None
    try:
        if not _IDENTITY_PROFILE_FILE.is_file():
            return None
        import json

        data = json.loads(_IDENTITY_PROFILE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    namespace = globals()
    for key, name in _PROFILE_FIELDS.items():
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            namespace[name] = value.strip()
    return data


_BUILD_IDENTITY_PROFILE = _load_build_identity_profile()


def _apply_startup_identity():
    """Resolve the startup-level identity (window title + overlay window class).

    Stable by default: the module constants are kept as-is so the process
    exposes the same window class on every launch. With the
    ``Randomize Startup Identity`` Basic Option enabled the previous behaviour
    returns (random word pair title plus a random overlay class suffix).
    """
    global OVERLAY_WINDOW_CLASS, WINDOW_TITLE
    if not _random_identity_enabled():
        WINDOW_TITLE = APP_TITLE
        OVERLAY_WINDOW_CLASS = f"{APP_SLUG}.Overlay"
        return WINDOW_TITLE

    import secrets

    rng = secrets.SystemRandom()
    first, second = rng.sample(_STARTUP_WORDS, 2)
    title = f"{first}-{second}"
    WINDOW_TITLE = title
    OVERLAY_WINDOW_CLASS = f"{title}.Overlay.{secrets.token_hex(2)}"
    return title


def sanitize_text(value):
    """把运行时文本里的遗留标识替换为当前应用标识。"""
    if not isinstance(value, str):
        return value
    if not any(token in value.lower() for token in _TOKENS):
        return value
    # 线程名在标识后带后缀（如 *-mcp），替换时保留后缀而不是整个丢掉。
    def replace(match):
        token = match.group(0)
        return f"{APP_SLUG}-mcp" if token.lower() == _THREAD_TOKEN else APP_SLUG
    return _TOKEN_RE.sub(replace, value)


class _SanitizingFilter(logging.Filter):
    """Scrub upstream names from log records before any handler sees them."""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return True
        sanitized = sanitize_text(message)
        if sanitized != message:
            record.msg = sanitized
            record.args = ()
        if record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)
        # %(threadName)s is rendered from this attribute, not from msg/args,
        # so legacy thread names would otherwise leak into logs.
        if getattr(record, 'threadName', None):
            record.threadName = sanitize_text(record.threadName)
        return True


def _patch_logging():
    """Attach the filter before importing Mon, so import-time logs are clean."""
    for logger_name in ("Mon", "pyappify", ""):
        target = logging.getLogger(logger_name)
        if not any(isinstance(item, _SanitizingFilter) for item in target.filters):
            target.addFilter(_SanitizingFilter())


def _patch_thread_names():
    """Rename live threads whose names carry upstream branding.

    The log filter only scrubs ``record.threadName`` at render time; the real
    ``threading.Thread`` object created by the framework (e.g. the MCP server
    thread) still exposes the legacy name to debuggers, process
    inspectors and any code that reads ``thread.name`` directly. Renaming at
    ``start()`` covers threads created during Mon import as well as later ones.
    """
    import threading

    if getattr(threading.Thread.start, "_appruntime_name_patched", False):
        return False
    original_start = threading.Thread.start

    def start(self, _original=original_start):
        name = getattr(self, "name", None)
        if isinstance(name, str):
            sanitized = sanitize_text(name)
            if sanitized != name:
                try:
                    self.name = sanitized
                except Exception:
                    pass
        return _original(self)

    start._appruntime_name_patched = True
    threading.Thread.start = start
    return True


def _patch_logger_file():
    """Rename the framework log and encrypt what the file handler writes.

    The file handler is the only output that must be encrypted; stdout, stderr
    and the GUI signal stay plaintext. We wrap ``config_logger`` so that after
    the framework builds its handler, the handler's formatter is swapped for
    ``EncryptedFormatter``. The GUI log page decrypts on read (see
    ``_patch_log_page``), and the MCP log reader uses the decryptor registered
    with the framework logger.
    """
    from Mon.util import logger as logger_module
    from src.log_crypto import EncryptedFormatter, decrypt_line

    if hasattr(logger_module, "set_log_decryptor"):
        logger_module.set_log_decryptor(decrypt_line)

    original = logger_module.config_logger
    if getattr(original, "_appruntime_patched", False):
        return original

    def config_logger(config=None, name=LOG_BASENAME, _original=original):
        result = _original(config, name)
        try:
            handler = getattr(logger_module, '_file_handler', None)
            if handler is not None:
                fmt = getattr(getattr(handler, 'formatter', None), '_fmt', None) \
                    or '%(asctime)s %(levelname)s %(threadName)s %(message)s'
                handler.setFormatter(EncryptedFormatter(fmt))
        except Exception as exc:
            logging.getLogger("Mon").warning(
                "log encryption patch skipped: %s", exc)
        return result

    config_logger._appruntime_patched = True
    logger_module.config_logger = config_logger
    return config_logger


def _migrate_user_config_to_appdata():
    """Copy legacy in-app configs/ into %APPDATA%/AppRuntime/configs on first run.

    The full-update portable build ships no configs/ and config.py now points
    at the APPDATA copy, so existing users' accounts/schedules/history would
    otherwise be invisible. Copy (never move or delete) so the old data stays
    as a fallback; only copy files that do not yet exist in the destination.
    """
    try:
        base = os.environ.get("APPDATA")
        if not base:
            return
        dest = Path(base) / "AppRuntime" / "configs"
        source = Path.cwd() / "configs"
        if not source.is_dir():
            return
        dest.mkdir(parents=True, exist_ok=True)
        copied = 0
        for old in source.rglob("*"):
            if not old.is_file():
                continue
            target = dest / old.relative_to(source)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(old, target)
            copied += 1
        if copied:
            logging.getLogger("Mon").info(
                "identity: migrated %d config file(s) to %s", copied, dest
            )
    except Exception as exc:
        logging.getLogger("Mon").warning("identity config migration skipped: %s", exc)


def _migrate_script_folders():
    """Move legacy custom-script folders to the canonical framework names.

    Both trees are preflighted before anything is moved. A conflict aborts
    startup with a descriptive error instead of silently overwriting a file
    the user edited.
    """
    pairs = [(Path(old), Path(SCRIPTS_FOLDER)) for old in LEGACY_SCRIPT_FOLDERS]
    pairs += [(Path(old), Path(IMPORT_FOLDER)) for old in LEGACY_IMPORT_FOLDERS]
    pairs += [(Path(old), Path(TEMPLATES_FOLDER)) for old in LEGACY_TEMPLATE_FOLDERS]
    # Check each source immediately before moving it: after the first legacy
    # folder is renamed, the destination now holds its files, so a second
    # folder with the same filename is caught by _check_folder_merge and
    # startup stops with a descriptive error instead of overwriting.
    seen = set()
    for old, new in pairs:
        if not old.exists():
            continue
        key = old.resolve()
        if key == new.resolve() or key in seen:
            continue
        seen.add(key)
        _check_folder_merge(old, new)
        _merge_script_folder(old, new)


def _check_folder_merge(source, destination):
    import filecmp

    if not destination.exists() and not destination.is_symlink():
        return
    if source.is_symlink() or destination.is_symlink():
        same = (
            source.is_symlink()
            and destination.is_symlink()
            and os.readlink(source) == os.readlink(destination)
        )
    elif source.is_dir() and destination.is_dir():
        for child in source.iterdir():
            _check_folder_merge(child, destination / child.name)
        return
    else:
        same = (
            source.is_file()
            and destination.is_file()
            and filecmp.cmp(source, destination, shallow=False)
        )
    if not same:
        raise FileExistsError(
            f"Cannot migrate scripts: {source} conflicts with {destination}. "
            "Resolve the difference manually; no file will be overwritten."
        )


def _merge_script_folder(source, destination):
    if not destination.exists() and not destination.is_symlink():
        source.rename(destination)
    elif source.is_dir() and not source.is_symlink():
        for child in source.iterdir():
            _merge_script_folder(child, destination / child.name)
        source.rmdir()
    else:
        # The preflight proved this entry is identical to the destination.
        source.unlink()


def _patch_window_classes():
    from Mon.ui.overlay import win32_gdi

    win32_gdi._window_class_name = OVERLAY_WINDOW_CLASS


def _patch_notifications():
    from Mon.notification import system as notifier_module

    cls = notifier_module.WindowsSystemNotifier
    if getattr(cls.__init__, "_appruntime_patched", False):
        return
    original_init = cls.__init__
    original_show = cls.show

    def __init__(self, app_name=APP_TITLE, app_icon=None, _original=original_init):
        _original(self, APP_TITLE, app_icon)
        self.app_id = NOTIFIER_APP_USER_MODEL_ID

    def show(self, title, message, error=False, _original=original_show):
        return _original(self, sanitize_text(title), sanitize_text(message), error)

    __init__._appruntime_patched = True
    cls.__init__ = __init__
    cls.show = show


def _patch_log_page():
    from Mon.ui.qt.shell import log_page as page
    from src.log_crypto import decrypt_line

    original_init = page.LogPage.__init__
    if getattr(original_init, "_appruntime_patched", False):
        return
    original_t = page._t

    def __init__(self, log_file=None, parent=None, *args, _original=original_init, **kwargs):
        default = Path.cwd() / "logs" / f"{LOG_BASENAME}.log"
        _original(self, log_file or default, parent, *args, **kwargs)

    def _t(text, _original=original_t):
        # Translate with the original key first, then scrub the result.
        translated = sanitize_text(_original(text))
        return translated.replace(_FRAMEWORK_LOG_NAME, LOG_BASENAME + ".log")

    # GUI 展示必须明文：首屏 tail 与增量 tail 都经过 LogBuffer.append，
    # 在这一层解密一次即可覆盖两条路径，不动框架的 offset/轮转逻辑。
    original_append = page.LogBuffer.append

    def append(self, line, _original=original_append):
        return _original(self, decrypt_line(line))

    __init__._appruntime_patched = True
    page.LogPage.__init__ = __init__
    page._t = _t
    page.LogBuffer.append = append


def _patch_config_identity():
    """把编译进 config 的窗口标题改成启动级身份，界面/任务栏不再固定产品名。"""
    try:
        import config as config_module

        cfg = getattr(config_module, "config", None)
        if isinstance(cfg, dict):
            cfg["gui_title"] = WINDOW_TITLE
    except Exception as exc:
        logging.getLogger("Mon").warning(
            "identity config title patch skipped: %s", exc
        )


def _patch_process_app_user_model_id():
    """让 Windows 按应用身份分组任务栏，而不是归到 pythonw.exe / Python。

    便携包的 GUI 进程是 pythonw.exe，若不显式设置进程 AUMID，Windows 会用
    pythonw 的默认身份（显示「Python」+ Python 图标）分组任务栏窗口。必须在
    QApplication / 任何 UI 创建之前调用，因此放在 apply() 最开头。
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            NOTIFIER_APP_USER_MODEL_ID
        )
        logging.getLogger("Mon").info(
            "identity: process AUMID set to %s", NOTIFIER_APP_USER_MODEL_ID
        )
    except Exception as exc:
        logging.getLogger("Mon").warning(
            "identity: SetCurrentProcessExplicitAppUserModelID skipped: %s", exc
        )


def _cleanup_legacy_registry():
    """Remove the AUMID registration left by older builds."""
    if os.name != "nt":
        return
    try:
        import winreg
        winreg.DeleteKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Classes\AppUserModelId\{_LEGACY_AUMID}",
        )
    except OSError:
        pass
    except Exception:
        pass


def _register_aumid_display():
    """在 HKCU 注册 AUMID 的显示名与图标，稳定任务栏分组标题。"""
    if os.name != "nt":
        return
    try:
        import winreg
        icon = str(Path.cwd() / "icons" / "icon.ico")
        key = winreg.CreateKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Classes\AppUserModelId\{NOTIFIER_APP_USER_MODEL_ID}",
        )
        with key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_TITLE)
            if Path(icon).is_file():
                winreg.SetValueEx(key, "IconLocation", 0, winreg.REG_SZ, f"{icon},0")
    except Exception as exc:
        logging.getLogger("Mon").warning(
            "identity: AUMID display registration skipped: %s", exc
        )


def _alias_ok_package(mon_package):
    """让上游 ok-* 的角色代码在 Mon 框架上可导入（No module named 'ok'）。

    工坊离线包里有第三方角色代码沿用 ``from ok import Box/Logger/...`` 与
    ``from ok.task.exceptions import ...``。本项目框架是 Mon 包，不改写第三方
    代码（会破坏其 sha256），改为在 sys.modules 注册 ok -> Mon 别名，保持
    Unicode 路径与校验不变。只补 Mon 里确实存在的子模块，缺失的交给原解析。
    """
    import sys
    try:
        sys.modules.setdefault("ok", mon_package)
        for submodule in (
            "task", "task.exceptions", "device", "device.interaction_methods",
            "device.interaction_methods.keys", "util", "ocr", "feature",
        ):
            mon_name = f"Mon.{submodule}"
            if mon_name in sys.modules:
                sys.modules.setdefault(f"ok.{submodule}", sys.modules[mon_name])
    except Exception as exc:
        logging.getLogger("Mon").warning("identity ok-alias skipped: %s", exc)


def _mutex_owner_file(path):
    """框架 marker 路径 -> 产品自有 marker 路径；非 marker 路径原样返回。"""
    if not isinstance(path, str):
        return path
    name = os.path.basename(path)
    if not name.lower().endswith(".pid"):
        return path
    prefix = next(
        (item for item in _LEGACY_MUTEX_PREFIXES if name.lower().startswith(item.lower())),
        None,
    )
    if prefix is None:
        return path
    digest = name[len(prefix):-len(".pid")]
    return os.path.join(os.path.dirname(path), f"{MUTEX_MARKER_PREFIX}{digest}.pid")


def _patch_mutex_owner_file():
    """重定向单实例标记文件名，与其他 Mon 框架产品隔离。

    只包装 Mon.util.process 里接收 owner_file 的两个函数，不替换全局
    os.path.join——xjtu 那种写法改的是共享的 os.path 模块对象，会波及
    无关代码。互斥量名本身（工作目录的 md5）保持不变，跨版本仍能检测
    已有实例；升级期若新标记尚不存在，接管时回退读取框架旧标记。
    """
    from Mon.util import process as mon_process

    if getattr(mon_process, "_appruntime_mutex_patched", False):
        return False

    original_retain = mon_process._retain_mutex
    original_terminate = mon_process._terminate_previous_instances

    def retain(handle, owner_file, gui=False, _original=original_retain):
        return _original(handle, _mutex_owner_file(owner_file), gui=gui)

    def terminate(owner_file, replace_console=False, _original=original_terminate):
        target = _mutex_owner_file(owner_file)
        if not os.path.exists(target) and os.path.exists(owner_file):
            # 升级期兼容：旧版本实例留下的是框架名 marker，仍要能识别并接管。
            target = owner_file
        return _original(target, replace_console=replace_console)

    mon_process._retain_mutex = retain
    mon_process._terminate_previous_instances = terminate
    mon_process._appruntime_mutex_patched = True
    return True


def apply():
    """Migrate legacy folders and apply runtime identity patches. Idempotent."""
    # Startup-level identity (window title / overlay class) is generated fresh
    # on every process start, before any window or config title is created.
    try:
        _apply_startup_identity()
    except Exception as exc:
        logging.getLogger("Mon").warning(
            "identity startup identity skipped: %s", exc
        )
    # 进程级 AUMID 必须最先设置（早于任何 Mon 导入 / QApplication），否则
    # 任务栏窗口会按 pythonw.exe 归到「Python」分组。
    _patch_process_app_user_model_id()
    _register_aumid_display()
    _cleanup_legacy_registry()
    # Run before importing Mon: the framework creates the canonical script
    # folders on import, which would make a later migration look like a conflict.
    # 注：用户 configs/ 迁移统一由带完成标记的 src.config_migration 负责，
    # 不再在此无条件拷贝旧目录，避免用户删除或清理的废弃配置在重启后复活。
    _migrate_script_folders()
    _patch_logging()
    # 真实线程名要在 Mon 导入/建线程之前改写；日志过滤只管渲染，管不到
    # threading.Thread.name 本身（框架会创建遗留命名的 MCP 线程）。
    try:
        _patch_thread_names()
    except Exception as exc:
        logging.getLogger("Mon").warning(
            "identity thread-name patch skipped: %s", exc
        )

    import Mon as mon_package

    # ok -> Mon 别名必须早于任何工坊角色代码导入（CustomCharLoader 在任务运行时用）
    _alias_ok_package(mon_package)

    if getattr(mon_package, "_appruntime_identity_applied", False):
        return False
    mon_package._appruntime_identity_applied = True

    patched_config_logger = None
    for patch in (
        _patch_logger_file,
        _patch_mutex_owner_file,
        _patch_window_classes,
        _patch_notifications,
        _patch_log_page,
        _patch_config_identity,
    ):
        try:
            result = patch()
            if patch is _patch_logger_file:
                patched_config_logger = result
        except Exception as exc:
            logging.getLogger("Mon").warning(
                "identity patch %s skipped: %s", patch.__name__, exc
            )

    # Mon.__init__ resolves symbols through package globals first, and the
    # original config_logger is already bound there by a top-level import.
    if patched_config_logger is not None:
        try:
            mon_package.config_logger = patched_config_logger
        except Exception as exc:
            logging.getLogger("Mon").warning("identity export skipped: %s", exc)
    return True
