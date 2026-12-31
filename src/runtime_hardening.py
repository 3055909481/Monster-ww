"""Runtime compatibility patches for the bundled framework.

Applied from ``src.bootstrap.bootstrap()`` before ``OK(config)`` creates the
device manager, so every device/capture path sees the patched functions.
Kept as source (see ``setup.py EXCLUDE_FILES`` and the release whitelists)
because the patches replace framework functions with Python closures.

Patches:
  * process metadata cache: avoid repeated process queries from the window poll;
  * BitBlt capture: create/release the window DC and bitmaps per frame instead
    of holding a game window DC for the whole session;
  * capture method guard: restrict capture selection to BitBlt_RenderFull;
  * schedule root: keep the Windows Task Scheduler folder fixed at the
    neutral ``\\AppRuntime``, migrate tasks from the legacy product folder on
    first launch, and normalize the XML author field;
  * legacy cleanup: remove old log files left by earlier identities.
"""

from __future__ import annotations

import base64 as _base64
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

logger = logging.getLogger("Mon")


def _decode_b64(text):
    return _base64.b64decode(text).decode("utf-8")


WGC_METHOD_NAMES = ("WGC", "WGC_HDR")
# Windows Task Scheduler folder name. Deliberately neutral (not the product
# name) and stable across builds/launches so existing scheduled tasks remain
# visible; it is decoupled from the randomized startup-level gui_title.
SCHEDULE_ROOT_NAME = "AppRuntime"
SCHEDULE_ROOT_PATH = "\\" + SCHEDULE_ROOT_NAME
# Legacy product folder, encoded so the source carries no product name.
LEGACY_SCHEDULE_ROOT_PATH = "\\" + _decode_b64("TW9uc3Rlci13dw==")
SCHEDULE_SYNC_MARKER = ".schedule_root_synced"
NEUTRAL_TASK_AUTHOR = "AppRuntime"
_LEGACY_LOG_PREFIX_BLOB = (
    "TW9uc3Rlci13dwpNb24tc2NyaXB0Cm9rLXNjcmlwdApvay13dwpva193dw=="
)
_LEGACY_LOG_PREFIXES = tuple(
    prefix.lower() for prefix in _decode_b64(_LEGACY_LOG_PREFIX_BLOB).splitlines()
)
PROCESS_CACHE_TTL = 300.0
PROCESS_CACHE_NEGATIVE_TTL = 5.0
PROCESS_CACHE_MAX = 512
EMPTY_PROCESS = ("", "", "")


def _query_image_name_limited(pid):
    """Return the process image path via QUERY_LIMITED only (no PEB/VM_READ)."""
    try:
        import ctypes
        import ctypes.wintypes as wt

        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.OpenProcess.restype = wt.HANDLE
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.QueryFullProcessImageNameW.restype = wt.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD),
        ]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wt.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return buf.value
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ""


def _patch_process_lookup_cache():
    """Cache and harden ``get_exe_by_hwnd`` per pid.

    ``HwndWindow.update_window_size()`` runs periodically (1000 ms lazy polling by default) and ``find_hwnd``
    calls ``get_exe_by_hwnd`` for every visible window, which repeats process
    metadata queries for the whole session even when no task is running.

    The framework implementation also calls ``psutil.Process.cmdline()`` (which
    prefers the PEB path requiring PROCESS_VM_READ) on every lookup. A VM_READ
    handle on the protected game process is a cheat/script signature, so this
    patch replaces the lookup with QUERY_LIMITED + QueryFullProcessImageNameW
    and keeps the command line empty. Cache positive results for 5 minutes and
    negative results for 5 seconds.
    """
    try:
        from Mon.util import win32_window
    except Exception as exc:
        logger.warning("hardening: win32_window import skipped: %s", exc)
        return False
    if getattr(win32_window, "_appruntime_lookup_cache", False):
        return False
    try:
        import win32process
    except Exception as exc:
        logger.warning("hardening: win32process unavailable: %s", exc)
        return False

    cache = {}

    def cached_get_exe_by_hwnd(hwnd, _cache=cache):
        try:
            if not win32_window.win32gui.IsWindow(hwnd):
                return EMPTY_PROCESS
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return EMPTY_PROCESS
        if pid <= 0:
            return EMPTY_PROCESS
        now = time.monotonic()
        hit = _cache.get(pid)
        if hit is not None:
            ttl = PROCESS_CACHE_TTL if any(hit[1]) else PROCESS_CACHE_NEGATIVE_TTL
            if now - hit[0] < ttl:
                return hit[1]
        exe = _query_image_name_limited(pid)
        result = (exe.rsplit("\\", 1)[-1], exe, "") if exe else EMPTY_PROCESS
        if len(_cache) >= PROCESS_CACHE_MAX:
            _cache.clear()
        _cache[pid] = (now, result)
        return result

    win32_window.get_exe_by_hwnd = cached_get_exe_by_hwnd
    win32_window._appruntime_lookup_cache = True
    logger.info("hardening: process lookup cache installed (limited image query only)")
    return True


def _capture_by_bitblt_fixed(context, hwnd, width, height, x, y, render_full_content):
    """Per-frame DC/bitmap BitBlt capture (does not retain the game window DC)."""
    import ctypes

    import numpy as np
    import win32con
    import win32gui
    import win32ui

    from Mon.device.capture_methods import bitblt_utils as utils

    if hwnd <= 0 or width <= 0 or height <= 0:
        utils.logger.error(
            f"capture_by_bitblt invalid params: hwnd={hwnd}, w={width}, h={height}"
        )
        return None

    window_dc = None
    release_dc_hwnd = None
    dc_object = None
    render_dc = None
    render_bitmap = None
    compatible_dc = None
    bitmap = None

    try:
        if render_full_content:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            win_w = right - left
            win_h = bottom - top
            if win_w <= 0 or win_h <= 0:
                utils.logger.warning(
                    f"capture_by_bitblt invalid window rect: hwnd={hwnd}, {win_w}x{win_h}"
                )
                return None
            window_dc = win32gui.GetDC(0)
            release_dc_hwnd = 0
            dc_object = win32ui.CreateDCFromHandle(window_dc)
            render_dc = dc_object.CreateCompatibleDC()
            render_bitmap = win32ui.CreateBitmap()
            render_bitmap.CreateCompatibleBitmap(dc_object, win_w, win_h)
            render_dc.SelectObject(render_bitmap)
            ok = ctypes.windll.user32.PrintWindow(
                hwnd, render_dc.GetSafeHdc(), utils.PW_RENDERFULLCONTENT
            )
            if not ok:
                utils.logger.warning(
                    f"capture_by_bitblt PrintWindow failed: hwnd={hwnd}, {win_w}x{win_h}"
                )
                return None
            source_dc = render_dc
        else:
            window_dc = win32gui.GetWindowDC(hwnd)
            release_dc_hwnd = hwnd
            dc_object = win32ui.CreateDCFromHandle(window_dc)
            source_dc = dc_object

        compatible_dc = dc_object.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(dc_object, width, height)
        compatible_dc.SelectObject(bitmap)
        compatible_dc.BitBlt(
            (0, 0),
            (width, height),
            source_dc,
            (x, y),
            win32con.SRCCOPY,
        )
        image = np.frombuffer(bitmap.GetBitmapBits(True), dtype=np.uint8).copy()
    except Exception as e:
        utils.logger.warning(f"capture_by_bitblt exception: {e}")
        return None
    finally:
        for dc in (compatible_dc, render_dc, dc_object):
            if dc is not None:
                try:
                    dc.DeleteDC()
                except Exception:
                    pass
        for bmp in (bitmap, render_bitmap):
            if bmp is not None:
                try:
                    win32gui.DeleteObject(bmp.GetHandle())
                except Exception:
                    pass
        if window_dc:
            try:
                win32gui.ReleaseDC(release_dc_hwnd, window_dc)
            except Exception:
                pass

    image.shape = (height, width, utils.BGRA_CHANNEL_COUNT)
    return image


def _patch_bitblt_capture():
    """Replace the framework's BitBlt capture with the per-frame DC version."""
    try:
        from Mon.device.capture_methods import bitblt_utils
    except Exception as exc:
        logger.warning("hardening: bitblt_utils import skipped: %s", exc)
        return False
    if getattr(bitblt_utils, "_appruntime_capture_fixed", False):
        return False
    original = bitblt_utils.capture_by_bitblt
    bitblt_utils.capture_by_bitblt = _capture_by_bitblt_fixed
    bitblt_utils._appruntime_capture_fixed = True
    for name, module in list(sys.modules.items()):
        if module is None or not name.startswith("Mon.device.capture"):
            continue
        try:
            if getattr(module, "capture_by_bitblt", None) is original:
                setattr(module, "capture_by_bitblt", _capture_by_bitblt_fixed)
        except Exception:
            pass
    logger.info("hardening: BitBlt capture patched (per-frame DC, no retained window DC)")
    return True


def _patch_wgc_guard():
    """Filter WGC/WGC_HDR out of capture preferences before selection."""
    try:
        from Mon.device.capture_methods import update as update_module
    except Exception as exc:
        logger.warning("hardening: capture update module import skipped: %s", exc)
        return False
    if getattr(update_module, "_appruntime_wgc_guard", False):
        return False
    original = update_module.update_capture_method

    def guarded_update_capture_method(
        config,
        capture_method,
        hwnd,
        exit_event=None,
        selected_method=None,
        _original=original,
    ):
        if selected_method in WGC_METHOD_NAMES:
            selected_method = None
        preferences = None
        try:
            preferences = list(config.get("capture_method", []) or [])
        except Exception:
            preferences = None
        if preferences is not None:
            filtered = [name for name in preferences if name not in WGC_METHOD_NAMES]
            if not filtered:
                filtered = ["BitBlt_RenderFull"]
            if filtered != preferences:
                logger.warning(
                    "hardening: WGC capture disabled by guard, using %s", filtered
                )
                try:
                    config = dict(config)
                    config["capture_method"] = filtered
                except Exception:
                    pass
        return _original(config, capture_method, hwnd, exit_event, selected_method)

    update_module.update_capture_method = guarded_update_capture_method
    update_module._appruntime_wgc_guard = True
    for name, module in list(sys.modules.items()):
        if module is None or not name.startswith("Mon.device"):
            continue
        try:
            if getattr(module, "update_capture_method", None) is original:
                setattr(module, "update_capture_method", guarded_update_capture_method)
        except Exception:
            pass
    logger.info("hardening: WGC capture guard installed")
    return True


_LEGACY_NAME_TAG = "[" + _decode_b64("b2stb3JpZ2luYWwtbmFtZQ==") + "]"
_NEUTRAL_NAME_TAG = "[appruntime-original-name]"


def _neutralize_task_xml_author(xml):
    """Replace the task XML ``<Author>`` value with a neutral label."""
    text = str(xml or "")
    if not text:
        return xml
    text = re.sub(
        r"<Author>[^<]*</Author>",
        f"<Author>{NEUTRAL_TASK_AUTHOR}</Author>",
        text,
        count=1,
    )
    return text.replace(_LEGACY_NAME_TAG, _NEUTRAL_NAME_TAG)


def _rewrite_task_xml_paths(xml):
    """Point a migrated task at the current interpreter and working directory."""
    text = str(xml or "")
    if not text:
        return xml
    from xml.sax.saxutils import escape as _xml_escape

    python_exe = _xml_escape(str(Path(sys.executable).resolve()))
    working = _xml_escape(os.getcwd())
    text = re.sub(
        r"<Command>[^<]*</Command>",
        lambda _match: f"<Command>{python_exe}</Command>",
        text,
        count=1,
    )
    text = re.sub(
        r"<WorkingDirectory>[^<]*</WorkingDirectory>",
        lambda _match: f"<WorkingDirectory>{working}</WorkingDirectory>",
        text,
        count=1,
    )
    if getattr(sys, "frozen", False):
        text = re.sub(
            r"<Arguments>\s*main\.py\s+",
            "<Arguments>",
            text,
            count=1,
        )
    else:
        def _ensure_main_py(match):
            inner = match.group(1).lstrip()
            if inner.startswith("-"):
                return f"<Arguments>main.py {inner}</Arguments>"
            return match.group(0)
        text = re.sub(
            r"<Arguments>(.*?)</Arguments>",
            _ensure_main_py,
            text,
            count=1,
            flags=re.S,
        )
    return text


def _patch_schedule_author():
    """Neutralize the author written into newly created scheduled tasks."""
    try:
        from Mon.util import windows_schedule
    except Exception as exc:
        logger.warning("hardening: windows_schedule import skipped: %s", exc)
        return False
    manager_cls = getattr(windows_schedule, "WindowsScheduleManager", None)
    if manager_cls is None:
        return False
    original = getattr(manager_cls, "_generate_task_xml", None)
    if original is None or getattr(original, "_appruntime_author_patched", False):
        return False

    def patched_generate(self, *args, **kwargs):
        xml = original(self, *args, **kwargs)
        return _neutralize_task_xml_author(xml)

    patched_generate._appruntime_author_patched = True
    manager_cls._generate_task_xml = patched_generate
    return True


def cleanup_legacy_logs():
    """Delete old log files left by earlier identities from log folders.

    Only files inside ``logs/`` (working directory) and the runtime-root
    ``logs/`` (when the working directory matches the portable layout) are
    considered. Current-day launcher logs (``app.YYYY-MM-DD``) are kept; older
    dated launcher logs and files whose names carry a legacy prefix are removed.
    """
    removed = 0
    try:
        cwd = Path.cwd()
        candidates = [cwd / "logs"]
        if len(cwd.parents) >= 4 and cwd.name == "working":
            candidates.append(cwd.parents[3] / "logs")
        today = time.strftime("%Y-%m-%d")
        for folder in candidates:
            if not folder.is_dir():
                continue
            for entry in folder.iterdir():
                try:
                    if not entry.is_file():
                        continue
                    name = entry.name
                    lower = name.lower()
                    legacy = any(lower.startswith(prefix) for prefix in _LEGACY_LOG_PREFIXES)
                    old_launcher = (
                        lower.startswith("app.")
                        and name[4:] != today
                    )
                    if not (legacy or old_launcher):
                        continue
                    entry.unlink()
                    removed += 1
                except OSError:
                    continue
        if removed:
            logger.info("hardening: removed %d legacy log file(s)", removed)
    except Exception as exc:
        logger.debug("hardening: legacy log cleanup skipped: %s", exc)
    return removed


def _patch_schedule_root():
    """Pin the Windows Task Scheduler root folder to ``\\AppRuntime``.

    ``WindowsScheduleManager.__init__`` derives ``SCHEDULE_ROOT_PATH`` from
    ``config["gui_title"]``. Since identity.py replaces ``gui_title`` with the
    per-launch randomized window title, the root folder would change on every
    start and previously created tasks would disappear from the UI. The config
    folder and %APPDATA% directory are fixed, so the task folder must be too.
    """
    try:
        from Mon.util import windows_schedule
    except Exception as exc:
        logger.warning("hardening: windows_schedule import skipped: %s", exc)
        return False
    manager_cls = getattr(windows_schedule, "WindowsScheduleManager", None)
    if manager_cls is None:
        return False
    if getattr(manager_cls, "_appruntime_schedule_root_fixed", False):
        return False
    original_init = manager_cls.__init__

    def fixed_init(self, config=None, _original=original_init):
        _original(self, config)
        self.SCHEDULE_ROOT_PATH = SCHEDULE_ROOT_PATH

    manager_cls.__init__ = fixed_init
    manager_cls._appruntime_schedule_root_fixed = True
    logger.info("hardening: Windows schedule root pinned to %s", SCHEDULE_ROOT_PATH)
    return True


def apply_schedule_index_root_patch():
    """Pin ``schedule_index_sync._schedule_root_path`` to the fixed root.

    Called after the Qt UI modules are importable (schedule_patch.install and
    runtime_hardening.apply both try; idempotent).
    """
    try:
        from Mon.ui.qt.tasks import schedule_index_sync
    except Exception as exc:
        logger.debug("hardening: schedule_index_sync import skipped: %s", exc)
        return False
    current = getattr(schedule_index_sync, "_schedule_root_path", None)
    if current is None:
        return False
    if getattr(current, "_appruntime_fixed_root", False):
        return False

    def fixed_schedule_root_path():
        return SCHEDULE_ROOT_PATH

    fixed_schedule_root_path._appruntime_fixed_root = True
    schedule_index_sync._schedule_root_path = fixed_schedule_root_path
    logger.info("hardening: schedule_index_sync root pinned to %s", SCHEDULE_ROOT_PATH)
    return True


def _resolve_config_folder():
    """Resolve the active config folder even before ``Mon.og`` is initialized."""
    try:
        from Mon import og

        cfg = getattr(og, "config", None) or {}
        folder = cfg.get("config_folder") if hasattr(cfg, "get") else None
        if folder:
            return str(folder)
    except Exception:
        pass
    try:
        import config as project_config

        folder = getattr(project_config, "CONFIG_FOLDER", None)
        if folder:
            return str(folder)
        cfg = getattr(project_config, "config", None) or {}
        folder = cfg.get("config_folder") if hasattr(cfg, "get") else None
        if folder:
            return str(folder)
    except Exception:
        pass
    return "configs"


def _write_sync_marker(marker):
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("synced\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("hardening: write schedule sync marker failed: %s", exc)


def _update_schedule_cache_paths(folder, old_root, new_root):
    """Rewrite cached task paths from the legacy root to the new root."""
    path = Path(folder) / "schedule_tasks_cache.json"
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("hardening: read schedule cache failed: %s", exc)
        return 0
    if not isinstance(data, dict):
        return 0
    old_prefix = old_root.rstrip("\\") + "\\"
    new_prefix = new_root.rstrip("\\") + "\\"
    changed = 0

    def rewrite(value):
        if isinstance(value, str) and value.lower().startswith(old_prefix.lower()):
            return new_prefix + value[len(old_prefix):]
        return value

    for key in list(data.keys()):
        item = data.get(key)
        if not isinstance(item, dict):
            continue
        old_path = item.get("path")
        new_path = rewrite(old_path)
        if new_path != old_path:
            item["path"] = new_path
            changed += 1
        new_key = rewrite(key) if isinstance(key, str) else key
        if new_key != key:
            data[new_key] = data.pop(key)
            changed += 1
    if changed:
        try:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("hardening: write schedule cache failed: %s", exc)
    return changed


def sync_legacy_schedule_tasks(config_folder=None, service=None):
    """Migrate tasks from the legacy folder to ``\\AppRuntime`` once.

    Copies each legacy task definition into the neutral folder (with a neutral
    XML author), then removes the legacy task so it cannot fire a second time.
    Tasks that already exist in the new folder are left untouched. The local
    schedule cache paths are rewritten so the UI shows the migrated tasks
    immediately. A marker file in the config folder keeps this a one-time
    operation.
    """
    com_initialized = False
    try:
        folder = Path(config_folder or _resolve_config_folder())
        marker = folder / SCHEDULE_SYNC_MARKER
        if marker.exists():
            return 0
        if service is None:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            com_initialized = True
            service = win32com.client.Dispatch("Schedule.Service")
            service.Connect()
        try:
            try:
                old_folder = service.GetFolder(LEGACY_SCHEDULE_ROOT_PATH)
            except Exception:
                # No legacy folder: nothing to migrate, never retry on every start.
                _write_sync_marker(marker)
                return 0
            root_folder = service.GetFolder("\\")
            try:
                new_folder = service.GetFolder(SCHEDULE_ROOT_PATH)
            except Exception:
                root_folder.CreateFolder(SCHEDULE_ROOT_PATH)
                new_folder = service.GetFolder(SCHEDULE_ROOT_PATH)

            tasks = old_folder.GetTasks(0)
            migrated = 0
            failed = 0
            for index in range(1, tasks.Count + 1):
                task = tasks.Item(index)
                name = str(task.Name)
                exists = False
                try:
                    new_folder.GetTask(name)
                    exists = True
                except Exception:
                    exists = False
                if not exists:
                    try:
                        xml = _rewrite_task_xml_paths(
                            _neutralize_task_xml_author(task.Definition.XmlText)
                        )
                        new_task = service.NewTask(0)
                        new_task.XmlText = xml
                        new_folder.RegisterTaskDefinition(name, new_task, 6, None, None, 3)
                        exists = True
                        migrated += 1
                    except Exception as exc:
                        failed += 1
                        logger.warning(
                            "hardening: migrate schedule task %s failed: %s", name, exc
                        )
                if exists:
                    try:
                        old_folder.DeleteTask(name, 0)
                    except Exception:
                        try:
                            old_folder.GetTask(name).Enabled = False
                        except Exception:
                            pass
            try:
                if old_folder.GetTasks(0).Count == 0:
                    root_folder.DeleteFolder(LEGACY_SCHEDULE_ROOT_PATH, 0)
            except Exception:
                pass
            changed = _update_schedule_cache_paths(
                folder, LEGACY_SCHEDULE_ROOT_PATH, SCHEDULE_ROOT_PATH
            )
            if failed == 0:
                _write_sync_marker(marker)
            logger.info(
                "hardening: legacy schedule sync migrated=%s failed=%s cache=%s",
                migrated, failed, changed,
            )
            return migrated
        finally:
            if com_initialized:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
    except Exception as exc:
        logger.warning("hardening: legacy schedule sync skipped: %s", exc)
        return 0


def _xml_tag_text(xml, tag):
    match = re.search(rf"<{tag}>(.*?)</{tag}>", str(xml or ""), re.S)
    if not match:
        return ""
    from xml.sax.saxutils import unescape as _xml_unescape
    return _xml_unescape(match.group(1).strip())


def _schedule_task_needs_repair(xml):
    """Return True when a registered task XML points at a missing exe/dir or mismatched args."""
    cmd = _xml_tag_text(xml, "Command").strip('"')
    wd = _xml_tag_text(xml, "WorkingDirectory").strip('"')
    args = _xml_tag_text(xml, "Arguments")
    if cmd and not Path(cmd).exists():
        return True
    if wd and not Path(wd).exists():
        return True
    if getattr(sys, "frozen", False):
        if re.match(r"^\s*main\.py\s+", args):
            return True
    else:
        cmd_name = Path(cmd).name.lower() if cmd else ""
        if cmd_name in ("python.exe", "pythonw.exe") or (
            cmd and os.path.normcase(cmd) == os.path.normcase(str(Path(sys.executable).resolve()))
        ):
            if args.lstrip().startswith("-"):
                return True
    return False


def repair_stale_schedule_tasks(service=None):
    """Repair tasks in ``\\AppRuntime`` whose Command/WorkingDirectory/Arguments are stale."""
    com_initialized = False
    try:
        if service is None:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            com_initialized = True
            service = win32com.client.Dispatch("Schedule.Service")
            service.Connect()
        try:
            try:
                folder = service.GetFolder(SCHEDULE_ROOT_PATH)
            except Exception:
                return 0
            tasks = folder.GetTasks(0)
            repaired = 0
            for index in range(1, tasks.Count + 1):
                task = tasks.Item(index)
                name = str(task.Name)
                try:
                    xml = str(task.Definition.XmlText or "")
                    if not _schedule_task_needs_repair(xml):
                        continue
                    new_xml = _rewrite_task_xml_paths(_neutralize_task_xml_author(xml))
                    if new_xml == xml:
                        continue
                    new_task = service.NewTask(0)
                    new_task.XmlText = new_xml
                    folder.RegisterTaskDefinition(name, new_task, 6, None, None, 3)
                    repaired += 1
                    logger.info("hardening: repaired stale schedule task %s", name)
                except Exception as exc:
                    logger.warning("hardening: repair schedule task %s failed: %s", name, exc)
            if repaired:
                logger.info("hardening: repaired %d stale schedule task(s)", repaired)
            return repaired
        finally:
            if com_initialized:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
    except Exception as exc:
        logger.warning("hardening: stale schedule task repair skipped: %s", exc)
        return 0


def _patch_adb_scan_guard():
    """Skip ADB/emulator scans on PC installs when the framework lacks the guard.

    Older framework builds refresh emulators on every startup/hourly tick, starting
    the bundled adb.exe server and probing emulator ports even for PC-only users.
    The framework fix adds ``_should_scan_adb``; this is the fallback for the
    installed framework version.
    """
    try:
        from Mon.device.DeviceManager import DeviceManager
    except Exception as exc:
        logger.warning("hardening: DeviceManager import skipped: %s", exc)
        return False
    if hasattr(DeviceManager, "_should_scan_adb"):
        return False
    installed = False
    for name in ("refresh_emulators", "refresh_phones"):
        original = getattr(DeviceManager, name, None)
        if original is None or getattr(original, "_appruntime_adb_guard", False):
            continue

        def guarded(self, current=False, _original=original):
            if getattr(self, "windows_capture_config", None) is not None:
                cfg = getattr(self, "config", None)
                preferred = cfg.get("preferred") if cfg else ""
                capture = cfg.get("capture") if cfg else None
                if capture != "adb" and (
                    not preferred or preferred.startswith("pc") or preferred == "browser"
                ):
                    return None
            return _original(self, current)

        guarded._appruntime_adb_guard = True
        setattr(DeviceManager, name, guarded)
        installed = True
    if installed:
        logger.info("hardening: adb scan guard installed")
    return installed


def apply():
    """Install every hardening patch. Idempotent; failures are logged and skipped."""
    try:
        cleanup_legacy_logs()
    except Exception as exc:
        logger.debug("hardening: legacy log cleanup skipped: %s", exc)
    applied = False
    for patch in (_patch_process_lookup_cache, _patch_adb_scan_guard, _patch_bitblt_capture,
                  _patch_wgc_guard,
                  _patch_schedule_root,
                  _patch_schedule_author, apply_schedule_index_root_patch):
        try:
            applied = bool(patch()) or applied
        except Exception as exc:
            logger.warning(
                "hardening patch %s failed: %s", getattr(patch, "__name__", patch), exc
            )
    return applied
