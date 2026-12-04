"""运行期诊断补丁：前台焦点恢复 + 截图捕获空窗日志。

解决的问题（均由日志/截图确认）：
- AK 弹窗、更新弹窗抢走游戏前台后，PynputInteraction 只打一行日志就静默
  丢弃点击/按键，导致战斗判定失败；这里先尝试把游戏窗口切回前台再执行。
- WGC 停帧、销毁重建期间拿不到帧，OCR/点击连锁失败却缺少现场信息；这里
  记录空帧持续时间、目标窗口信息，并节流保存桌面截图。

框架是 pip 依赖，补丁用与 ak_accel_patch 相同的描述符方式安装，兼容源码与
Cython 编译后的类；任何异常都降级为框架原行为。
"""

import logging
import os
import time
from datetime import datetime

logger = logging.getLogger(__name__)

_INSTALLED = False
_ORIGINALS = {}
_PATCHED = {}


class _BoundMethod:
    """把 (self, ...) 函数绑定成类实例方法，兼容 Cython 编译后的类。"""

    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return self.func
        func = self.func

        def bound(*args, **kwargs):
            return func(instance, *args, **kwargs)

        return bound


def _window_description(window):
    if window is None:
        return 'None'
    try:
        return 'hwnd={} title={!r} exe={} exists={}'.format(
            getattr(window, 'hwnd', None),
            getattr(window, 'hwnd_title', None),
            getattr(window, 'exe_full_path', None),
            getattr(window, 'exists', None),
        )
    except Exception:
        return str(window)


def _foreground_description():
    try:
        import win32gui
        import win32process
        import psutil

        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        name = psutil.Process(pid).name() if pid else '?'
        return 'hwnd={} title={!r} process={}'.format(hwnd, title, name)
    except Exception as error:
        return 'unavailable ({})'.format(error)


_last_shot_time = 0


def _save_desktop_screenshot(tag):
    """节流保存桌面截图，返回路径供诊断日志引用；失败静默。"""
    global _last_shot_time
    now = time.monotonic()
    if now - _last_shot_time < 30:
        return None
    _last_shot_time = now
    try:
        from PIL import ImageGrab

        folder = os.path.join(os.getcwd(), 'screenshots', 'diagnostics')
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        path = os.path.join(folder, '{}_{}.png'.format(tag, stamp))
        ImageGrab.grab().save(path)
        logger.info('diagnostic desktop screenshot saved: %s tag=%s', path, tag)
        return path
    except Exception as error:
        logger.debug('diagnostic desktop screenshot failed: %s', error)
        return None


_last_log_time = 0


def _log_focus_recovery(action, window, foreground, recovered):
    global _last_log_time
    now = time.monotonic()
    if now - _last_log_time < 5 and not recovered:
        return
    _last_log_time = now
    message = ('interaction diagnostic: %s %s after restoring game foreground; '
               'game=%s foreground=%s') if recovered else (
               'interaction diagnostic: %s skipped, game is NOT foreground; '
               'game=%s foreground=%s')
    logger.warning(message.format(action, '' if recovered else '', window, foreground))


def _make_interaction_wrapper(original, action):
    def wrapper(self, *args, **kwargs):
        window = getattr(self, 'hwnd_window', None)
        try:
            if window is not None and not self.clickable():
                foreground = _foreground_description()
                try:
                    window.bring_to_front()
                    time.sleep(0.3)
                except Exception:
                    pass
                try:
                    recovered = bool(self.clickable())
                except Exception:
                    recovered = False
                _log_focus_recovery(action, _window_description(window), foreground, recovered)
                if not recovered:
                    shot = _save_desktop_screenshot('focus_lost')
                    if shot:
                        logger.info('focus diagnostic screenshot: %s action=%s', shot, action)
                    return None
        except Exception as error:
            logger.debug('focus guard failed for %s: %s', action, error)
        return original(self, *args, **kwargs)

    return wrapper


_capture_state = {'consecutive': 0, 'first_empty': 0.0,
                  'last_log': 0.0, 'last_shot': 0.0}


def _patched_get_frame(self, busy_wait=0):
    frame = _ORIGINALS['get_frame'](self, busy_wait)
    if frame is None:
        _capture_state['consecutive'] += 1
        now = time.monotonic()
        if _capture_state['consecutive'] == 1:
            _capture_state['first_empty'] = now
        if now - _capture_state['last_log'] >= 15:
            _capture_state['last_log'] = now
            window = getattr(self, 'hwnd_window', None)
            logger.warning(
                'capture diagnostic: %d consecutive empty frames for %.1fs, '
                'method=%s busy_wait=%s target=%s foreground=%s',
                _capture_state['consecutive'], now - _capture_state['first_empty'],
                type(self).__name__, busy_wait,
                _window_description(window), _foreground_description())
            if now - _capture_state['last_shot'] >= 60:
                _capture_state['last_shot'] = now
                shot = _save_desktop_screenshot('no_frame')
                if shot:
                    logger.info('capture diagnostic screenshot: %s', shot)
        return None
    if _capture_state['consecutive']:
        logger.info('capture diagnostic: frames resumed after %d empty attempts (%.1fs), method=%s',
                    _capture_state['consecutive'],
                    time.monotonic() - _capture_state['first_empty'],
                    type(self).__name__)
    _capture_state['consecutive'] = 0
    _capture_state['first_empty'] = 0.0
    return frame


def install():
    """幂等安装补丁；失败静默降级为框架原行为。"""
    global _INSTALLED
    if _INSTALLED:
        return
    try:
        from Mon.device.capture_methods.base import BaseCaptureMethod
        from Mon.device.interaction_methods.pynput import PynputInteraction

        interactions = ('click', 'send_key', 'send_key_down', 'send_key_up',
                        'move', 'mouse_down', 'mouse_up')
        for name in interactions:
            original = getattr(PynputInteraction, name)
            patched = _make_interaction_wrapper(original, name)
            setattr(PynputInteraction, name, _BoundMethod(patched))
            _ORIGINALS[name] = original
            _PATCHED[name] = patched

        _ORIGINALS['get_frame'] = BaseCaptureMethod.get_frame
        patched_frame = _BoundMethod(_patched_get_frame)
        BaseCaptureMethod.get_frame = patched_frame
        _PATCHED['get_frame'] = patched_frame

        _INSTALLED = True
        logger.info('runtime diagnostics patch installed')
    except Exception as error:
        logger.warning('runtime diagnostics patch install failed: %s', error)
