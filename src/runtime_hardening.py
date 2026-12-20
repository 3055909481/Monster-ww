"""Runtime hardening patches for the bundled Mon framework.

Applied from ``src.bootstrap.bootstrap()`` before ``OK(config)`` creates the
device manager, so every device/capture path sees the patched functions.
Kept as source (see ``setup.py EXCLUDE_FILES`` and the release whitelists)
because the patches replace framework functions with Python closures.

Patches:
  * process metadata cache: stop the 200 ms window poll from reading the game
    process PEB (``psutil.Process.cmdline()``) several times per second while
    the app is merely open;
  * BitBlt capture: create/release the window DC and bitmaps per frame instead
    of holding a game window DC for the whole session;
  * capture method guard: never select the WGC/WGC_HDR session backends;
  * schedule root: keep the Windows Task Scheduler folder fixed at
    ``\\Monster-ww`` even though the startup-level ``gui_title`` is randomized.
"""

from __future__ import annotations

import logging
import sys
import time

logger = logging.getLogger("Mon")

WGC_METHOD_NAMES = ("WGC", "WGC_HDR")
# Windows Task Scheduler folder name. Like %APPDATA%/Monster-ww and the config
# folder, this must stay stable across builds and launches so existing scheduled
# tasks remain visible; it is intentionally decoupled from the randomized
# startup-level gui_title / window title.
SCHEDULE_ROOT_NAME = "Monster-ww"
SCHEDULE_ROOT_PATH = "\\" + SCHEDULE_ROOT_NAME
PROCESS_CACHE_TTL = 300.0
PROCESS_CACHE_NEGATIVE_TTL = 5.0
PROCESS_CACHE_MAX = 512
EMPTY_PROCESS = ("", "", "")


def _patch_process_lookup_cache():
    """Cache ``get_exe_by_hwnd`` per pid.

    ``HwndWindow.update_window_size()`` runs every 200 ms and ``find_hwnd``
    calls ``get_exe_by_hwnd`` for every visible window. The framework's
    implementation calls ``psutil.Process(pid).name()/exe()/cmdline()`` each
    time -- several PEB reads per second for the entire session, even when no
    task is running. Cache positive results for 5 minutes and negative results
    for 5 seconds so a session inspects each process a handful of times instead
    of ~100k times over several hours.
    """
    try:
        from Mon.util import win32_window
    except Exception as exc:
        logger.warning("hardening: win32_window import skipped: %s", exc)
        return False
    if getattr(win32_window, "_monster_ww_lookup_cache", False):
        return False
    try:
        import win32process
    except Exception as exc:
        logger.warning("hardening: win32process unavailable: %s", exc)
        return False

    original = win32_window.get_exe_by_hwnd
    cache = {}

    def cached_get_exe_by_hwnd(hwnd, _original=original, _cache=cache):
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
        result = _original(hwnd)
        if not isinstance(result, tuple) or len(result) != 3:
            result = EMPTY_PROCESS
        if len(_cache) >= PROCESS_CACHE_MAX:
            _cache.clear()
        _cache[pid] = (now, result)
        return result

    win32_window.get_exe_by_hwnd = cached_get_exe_by_hwnd
    win32_window._monster_ww_lookup_cache = True
    logger.info("hardening: process lookup cache installed (no periodic PEB polling)")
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
            ctypes.windll.user32.PrintWindow(
                hwnd, render_dc.GetSafeHdc(), utils.PW_RENDERFULLCONTENT
            )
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
    if getattr(bitblt_utils, "_monster_ww_capture_fixed", False):
        return False
    original = bitblt_utils.capture_by_bitblt
    bitblt_utils.capture_by_bitblt = _capture_by_bitblt_fixed
    bitblt_utils._monster_ww_capture_fixed = True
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
    if getattr(update_module, "_monster_ww_wgc_guard", False):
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
                    if isinstance(config, dict):
                        config = dict(config)
                    else:
                        config = dict(config)
                    config["capture_method"] = filtered
                except Exception:
                    pass
        return _original(config, capture_method, hwnd, exit_event, selected_method)

    update_module.update_capture_method = guarded_update_capture_method
    update_module._monster_ww_wgc_guard = True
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


def _patch_schedule_root():
    """Pin the Windows Task Scheduler root folder to ``\\Monster-ww``.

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
    if getattr(manager_cls, "_monster_ww_schedule_root_fixed", False):
        return False
    original_init = manager_cls.__init__

    def fixed_init(self, config=None, _original=original_init):
        _original(self, config)
        self.SCHEDULE_ROOT_PATH = SCHEDULE_ROOT_PATH

    manager_cls.__init__ = fixed_init
    manager_cls._monster_ww_schedule_root_fixed = True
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
    if getattr(current, "_monster_ww_fixed_root", False):
        return False

    def fixed_schedule_root_path():
        return SCHEDULE_ROOT_PATH

    fixed_schedule_root_path._monster_ww_fixed_root = True
    schedule_index_sync._schedule_root_path = fixed_schedule_root_path
    logger.info("hardening: schedule_index_sync root pinned to %s", SCHEDULE_ROOT_PATH)
    return True


def apply():
    """Install every hardening patch. Idempotent; failures are logged and skipped."""
    applied = False
    for patch in (_patch_process_lookup_cache, _patch_bitblt_capture,
                  _patch_wgc_guard, _patch_schedule_root,
                  apply_schedule_index_root_patch):
        try:
            applied = bool(patch()) or applied
        except Exception as exc:
            logger.warning(
                "hardening patch %s failed: %s", getattr(patch, "__name__", patch), exc
            )
    return applied
