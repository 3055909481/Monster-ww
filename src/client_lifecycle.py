"""优雅关闭游戏客户端：PostMessage(WM_CLOSE) + 窗口轮询，全程不枚举进程、不强杀。

为什么必须换掉 ``Mon.util.process.kill_exe``：

1. ``kill_exe`` 内部走 ``psutil.process_iter(['pid', 'name', 'exe'])``——对全机
   每个进程各开一次句柄读映像路径，这是内核反作弊最典型的观察点之一；
2. 随后 ``proc.kill()`` 等价 ``TerminateProcess``，等于第三方进程强行终止受保护
   的游戏进程。游戏来不及正常收尾（不写存档、不发正常退出包），反作弊看到的是
   "被外部杀死"，比正常关窗可疑得多；
3. ``find_all_visible_windows()`` 会对每个可见窗口调 ``psutil.Process(pid).exe()``，
   同样是一轮进程探测。

本模块的做法：

* 找窗口：``EnumWindows`` + ``GetWindowThreadProcessId``，**不打开任何进程句柄**；
* 先用窗口标题里的游戏标识做粗筛，只对命中的窗口（通常 1~2 个）取映像路径；
* 取路径只用 ``OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)`` +
  ``QueryFullProcessImageNameW``，取完立刻 ``CloseHandle``，不读 PEB、
  不申请 ``PROCESS_VM_READ``；
* 关闭：``PostMessage(hwnd, WM_CLOSE, 0, 0)``——和用户点窗口右上角 X 完全等价，
  游戏走自己的正常退出流程（存盘、发退出包、释放反作弊会话）；
* 等待：只轮询 ``IsWindow(hwnd)`` 和"该 PID 是否还有可见顶层窗口"，**全程不持有
  任何进程句柄**；
* 超时：默认只记日志并放弃，**绝不升级为 TerminateProcess**。只有显式打开
  ``Force Kill Extra Clients If Graceful Fails`` 才会强杀。
"""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

logger = logging.getLogger(__name__)

# 窗口标题里的游戏标识。config.py / BaseWWTask.game_lang 用的是同一组标记。
GAME_TITLE_MARKERS = ('鸣潮', '鳴潮', 'Wuthering Waves', 'Wuthering')
CLIENT_EXE = 'client-win64-shipping.exe'

_WM_CLOSE = 0x0010
_WS_EX_TOOLWINDOW = 0x00000080
_GWL_EXSTYLE = -20
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_KERNEL32 = None
_USER32 = None


def _user32():
    global _USER32
    if _USER32 is None:
        lib = ctypes.WinDLL('user32', use_last_error=True)
        lib.IsWindowVisible.argtypes = [wintypes.HWND]
        lib.IsWindowVisible.restype = wintypes.BOOL
        lib.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        lib.GetWindowLongW.restype = wintypes.LONG
        lib.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        lib.GetWindowTextLengthW.restype = ctypes.c_int
        lib.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        lib.GetWindowTextW.restype = ctypes.c_int
        lib.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        lib.GetWindowThreadProcessId.restype = wintypes.DWORD
        lib.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
        lib.EnumWindows.restype = wintypes.BOOL
        lib.IsWindow.argtypes = [wintypes.HWND]
        lib.IsWindow.restype = wintypes.BOOL
        lib.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        lib.PostMessageW.restype = wintypes.BOOL
        _USER32 = lib
    return _USER32


def _kernel32():
    global _KERNEL32
    if _KERNEL32 is None:
        lib = ctypes.WinDLL('kernel32', use_last_error=True)
        lib.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        lib.OpenProcess.restype = wintypes.HANDLE
        lib.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        lib.QueryFullProcessImageNameW.restype = wintypes.BOOL
        lib.CloseHandle.argtypes = [wintypes.HANDLE]
        lib.CloseHandle.restype = wintypes.BOOL
        lib.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        lib.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        lib.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        lib.Process32FirstW.restype = wintypes.BOOL
        lib.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        lib.Process32NextW.restype = wintypes.BOOL
        lib.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        lib.TerminateProcess.restype = wintypes.BOOL
        _KERNEL32 = lib
    return _KERNEL32


def _query_image_path(pid):
    """``QueryFullProcessImageNameW`` with the least-privilege handle.

    Returns the full image path, or '' when the process is gone / denied.
    The handle is opened and closed inside this function; callers never hold
    one across a wait loop.
    """
    if not pid or pid <= 0:
        return ''
    kernel32 = _kernel32()
    try:
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    except Exception as error:
        logger.debug('OpenProcess failed for pid %s: %s', pid, error)
        return ''
    if not handle:
        return ''
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ''
        return buffer.value or ''
    except Exception as error:
        logger.debug('QueryFullProcessImageNameW failed for pid %s: %s', pid, error)
        return ''
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def _visible_top_level_windows():
    """``[(hwnd, title, pid)]`` for visible, non-toolwindow, titled top-level windows.

    No process handle is opened here; only window-manager calls.
    """
    user32 = _user32()
    rows = []

    def callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value
            if not title.strip():
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value <= 0:
                return True
            rows.append((int(hwnd), title, int(pid.value)))
        except Exception as error:
            logger.debug('window enumeration entry failed: %s', error)
        return True

    try:
        user32.EnumWindows(_ENUM_PROC(callback), 0)
    except Exception as error:
        logger.warning('EnumWindows failed: %s', error)
        return []
    return rows


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_void_p),
        ('th32ModuleID', wintypes.DWORD),
        ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wintypes.DWORD),
        ('szExeFile', wintypes.WCHAR * 260),
    ]


def list_client_processes():
    """``[(pid, exe_basename, exe_full_path)]`` for running game clients.

    Uses ``CreateToolhelp32Snapshot``: a kernel-side snapshot, so **no handle is
    opened against any process** during the scan. Only the (normally one or
    two) entries whose basename already matches the client exe get a
    limited-info image-path query.
    """
    kernel32 = _kernel32()
    try:
        snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    except Exception as error:
        logger.debug('CreateToolhelp32Snapshot failed: %s', error)
        return []
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        return []
    rows = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        while True:
            name = entry.szExeFile or ''
            if CLIENT_EXE in name.lower():
                pid = int(entry.th32ProcessID)
                rows.append((pid, name, _query_image_path(pid)))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    except Exception as error:
        logger.debug('toolhelp scan failed: %s', error)
    finally:
        try:
            kernel32.CloseHandle(snapshot)
        except Exception:
            pass
    return rows


def list_process_snapshot():
    """``[(pid, exe_basename)]`` for every running process.

    ``CreateToolhelp32Snapshot`` is a kernel-side snapshot: **no handle is
    opened against any process**. Callers that only need the image name use
    this directly; callers that need the full image path must filter by
    basename first and then call :func:`query_image_path` for the few
    candidates.
    """
    kernel32 = _kernel32()
    try:
        snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    except Exception as error:
        logger.debug('CreateToolhelp32Snapshot failed: %s', error)
        return []
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        return []
    rows = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        while True:
            rows.append((int(entry.th32ProcessID), entry.szExeFile or ''))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    except Exception as error:
        logger.debug('toolhelp scan failed: %s', error)
    finally:
        try:
            kernel32.CloseHandle(snapshot)
        except Exception:
            pass
    return rows


def query_image_path(pid):
    """Public wrapper for the least-privilege image-path query."""
    return _query_image_path(pid)


def _is_pid_running(pid):
    """Whether ``pid`` is still present in the kernel process snapshot.

    Uses ``CreateToolhelp32Snapshot`` so no handle is opened against the target
    process.
    """
    if not pid or pid <= 0:
        return False
    target = int(pid)
    kernel32 = _kernel32()
    try:
        snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    except Exception as error:
        logger.debug('CreateToolhelp32Snapshot failed: %s', error)
        return False
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        return False
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return False
        while True:
            if int(entry.th32ProcessID) == target:
                return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    except Exception as error:
        logger.debug('toolhelp pid check failed for %s: %s', target, error)
    finally:
        try:
            kernel32.CloseHandle(snapshot)
        except Exception:
            pass
    return False


def find_hwnd_for_pid(pid):
    """Return the first visible top-level window handle owned by ``pid``, or 0.

    Does not filter by window title markers, so it acts as a fallback when a
    running client's title does not match ``GAME_TITLE_MARKERS``.
    """
    if not pid or pid <= 0:
        return 0
    target = int(pid)
    for hwnd, _title, owner in _visible_top_level_windows():
        if owner == target:
            return int(hwnd)
    return 0


def _pid_has_visible_window(pid):
    """Whether ``pid`` still owns a visible, titled top-level window."""
    return bool(find_hwnd_for_pid(pid))


def find_client_windows():
    """``[(hwnd, title, pid, exe_full_path)]`` for running game client windows.

    Only windows whose title carries a game marker get an image-path query, so
    a desktop with 60 windows costs at most one or two limited-info handles.
    """
    found = []
    for hwnd, title, pid in _visible_top_level_windows():
        if not any(marker in title for marker in GAME_TITLE_MARKERS):
            continue
        full_path = _query_image_path(pid)
        if not full_path:
            # 标题命中但拿不到路径：保守跳过，绝不猜。
            logger.debug('game-titled window %s has no resolvable image path', hwnd)
            continue
        import os

        if CLIENT_EXE not in os.path.basename(full_path).lower():
            continue
        found.append((hwnd, title, pid, full_path))
    return found


def request_close(hwnd):
    """``PostMessage(hwnd, WM_CLOSE)`` — identical to clicking the window's X."""
    if not hwnd:
        return False
    try:
        user32 = _user32()
        if not user32.IsWindow(hwnd):
            return False
        return bool(user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))
    except Exception as error:
        logger.debug('WM_CLOSE to %s failed: %s', hwnd, error)
        return False


def _close_dialogs_of(pid):
    """Send WM_CLOSE to any remaining visible window owned by ``pid``.

    Some clients raise a confirmation dialog on the first WM_CLOSE. Closing that
    dialog is what the user's "cancel" would do, so we only use it as a second
    attempt; we never synthesise clicks or key presses here.
    """
    closed = 0
    for hwnd, _title, owner in _visible_top_level_windows():
        if owner != pid:
            continue
        if request_close(hwnd):
            closed += 1
    return closed


def wait_window_gone(hwnd, pid, timeout=20.0, interval=0.5):
    """Poll until the window is destroyed and ``pid`` owns no visible window.

    Returns True when the client is gone. Never opens a process handle.
    """
    user32 = _user32()
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        try:
            alive = bool(user32.IsWindow(hwnd))
        except Exception:
            alive = False
        if not alive and not _pid_has_visible_window(pid):
            return True
        time.sleep(interval)
    try:
        return not bool(user32.IsWindow(hwnd)) and not _pid_has_visible_window(pid)
    except Exception:
        return False


def graceful_close_client(hwnd, pid, timeout=20.0):
    """Ask a game client to exit normally and wait for it.

    Returns one of:
      ``'closed'``    — window gone (and process exited if no window) within timeout;
      ``'no_window'`` — process is still running without a visible top-level window;
      ``'timeout'``   — still running after the timeout; **not** force-killed;
      ``'failed'``    — the close request could not be delivered at all.
    """
    if not hwnd and pid and pid > 0:
        hwnd = find_hwnd_for_pid(pid)

    if not hwnd:
        if not _is_pid_running(pid):
            return 'closed'
        return 'no_window'

    if not request_close(hwnd):
        if not _pid_has_visible_window(pid) and not _is_pid_running(pid):
            return 'closed'
        return 'failed'

    if wait_window_gone(hwnd, pid, timeout=timeout):
        return 'closed'

    # 第二次尝试：把该进程剩下的可见窗口（多半是确认对话框）也发一次 WM_CLOSE。
    extra = _close_dialogs_of(pid)
    if extra:
        logger.info('sent WM_CLOSE to %d remaining window(s) of pid %s', extra, pid)
        if wait_window_gone(hwnd, pid, timeout=max(5.0, timeout / 2)):
            return 'closed'
    return 'timeout'


def force_kill_client(pid):
    """``TerminateProcess`` fallback. Only used when explicitly opted in.

    Returns True when the process was terminated.
    """
    if not pid or pid <= 0:
        return False
    kernel32 = _kernel32()
    # PROCESS_TERMINATE only; no VM access, no query of the game's memory.
    handle = kernel32.OpenProcess(0x0001, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    except Exception as error:
        logger.warning('TerminateProcess for pid %s failed: %s', pid, error)
        return False
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass
