"""运行期诊断补丁：前台焦点恢复 + 捕获/输入自愈 + 截图诊断。

解决的问题（均由日志/截图确认）：
- AK 弹窗、更新弹窗抢走游戏前台后，PynputInteraction 只打一行日志就静默
  丢弃点击/按键，导致战斗判定失败；这里先尝试把游戏窗口切回前台再执行。
- WGC 停帧、销毁重建期间拿不到帧，OCR/点击连锁失败却缺少现场信息；这里
  记录空帧持续时间、目标窗口信息，并节流保存桌面截图。
- 输入已发出但画面连续多秒完全不变（旧帧/捕获卡死）：刷新捕获并重新激活
  窗口，让下一次 OCR 读到真实状态。只修「看」和「输入通道」，不改战斗轴。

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

# 输入与画面的对应关系：只在「刚发过输入」的窗口内判断画面是否卡住。
_RECENT_INPUT_SECONDS = 2.0
_STALE_FRAME_SECONDS = 5.0
_RECOVERY_COOLDOWN_SECONDS = 30.0
_INPUT_STATE = {
    'instance': None,
    'last_input': 0.0,
    'held_keys': set(),
    'held_buttons': set(),
    'signature': None,
    'unchanged_since': 0.0,
    'last_recovery': 0.0,
}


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


def _action_key(action, args, kwargs):
    if action.startswith('send_key'):
        return args[0] if args else kwargs.get('key')
    if action in ('mouse_down', 'mouse_up'):
        return kwargs.get('key', args[3] if len(args) > 3 else 'left')
    return None


def _note_input(self, action, args, kwargs):
    """记录输入时刻与按住的按键，供画面卡住判定/残留释放使用。"""
    _INPUT_STATE['instance'] = self
    _INPUT_STATE['last_input'] = time.monotonic()
    key = _action_key(action, args, kwargs)
    if key is None:
        return
    name = str(key)
    if action == 'send_key_down':
        _INPUT_STATE['held_keys'].add(name)
    elif action == 'send_key_up':
        _INPUT_STATE['held_keys'].discard(name)
    elif action == 'mouse_down':
        _INPUT_STATE['held_buttons'].add(name)
    elif action == 'mouse_up':
        _INPUT_STATE['held_buttons'].discard(name)


def release_all_inputs():
    """释放补丁记录到的残留按键/鼠标；失败静默，返回是否释放过。"""
    instance = _INPUT_STATE.get('instance')
    if instance is None:
        return False
    released = False
    for name, keys in (('send_key_up', _INPUT_STATE['held_keys']),
                       ('mouse_up', _INPUT_STATE['held_buttons'])):
        original = _ORIGINALS.get(name)
        if original is None:
            continue
        for key in list(keys):
            try:
                original(instance, key)
                released = True
            except Exception as error:
                logger.debug('release %s %s failed: %s', name, key, error)
        keys.clear()
    if released:
        logger.info('input diagnostic: released stale held inputs')
    return released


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
                    _INPUT_STATE['instance'] = self
                    release_all_inputs()
                    return None
        except Exception as error:
            logger.debug('focus guard failed for %s: %s', action, error)
        result = original(self, *args, **kwargs)
        try:
            _note_input(self, action, args, kwargs)
        except Exception:
            pass
        return result

    return wrapper


_capture_state = {'consecutive': 0, 'first_empty': 0.0,
                  'last_log': 0.0, 'last_shot': 0.0}


def _recover_from_stall(self, reason):
    """画面卡住时刷新捕获/窗口；不改战斗轴，也不主动释放按住的攻击键。"""
    now = time.monotonic()
    if now - _INPUT_STATE['last_recovery'] < _RECOVERY_COOLDOWN_SECONDS:
        return False
    _INPUT_STATE['last_recovery'] = now
    logger.warning(
        'capture diagnostic self-heal: %s; method=%s target=%s foreground=%s',
        reason, type(self).__name__, _window_description(getattr(self, 'hwnd_window', None)),
        _foreground_description())
    shot = _save_desktop_screenshot('capture_stall')
    if shot:
        logger.info('capture diagnostic self-heal screenshot: %s', shot)
    try:
        window = getattr(self, 'hwnd_window', None)
        if window is not None:
            window.bring_to_front()
    except Exception:
        pass
    try:
        if hasattr(self, 'close') and hasattr(self, 'start_or_stop'):
            self.close()
            self.start_or_stop()
            logger.info('capture diagnostic: capture rebuilt after %s', reason)
    except Exception as error:
        # 捕获重建失败也不能打断任务；下一轮仍按原逻辑继续。
        logger.warning('capture diagnostic rebuild failed: %s: %r',
                       type(error).__name__, error)
    _INPUT_STATE['signature'] = None
    _INPUT_STATE['unchanged_since'] = 0.0
    return True


def _observe_frame(self, frame):
    """输入后画面长时间完全不变时，判定为旧帧/捕获卡死并自愈。"""
    now = time.monotonic()
    if now - _INPUT_STATE['last_input'] > _RECENT_INPUT_SECONDS:
        _INPUT_STATE['signature'] = None
        _INPUT_STATE['unchanged_since'] = 0.0
        return
    try:
        signature = hash(frame[::40, ::40].tobytes())
    except Exception:
        return
    if signature != _INPUT_STATE['signature']:
        _INPUT_STATE['signature'] = signature
        _INPUT_STATE['unchanged_since'] = now
        return
    if not _INPUT_STATE['unchanged_since']:
        _INPUT_STATE['unchanged_since'] = now
    elif now - _INPUT_STATE['unchanged_since'] > _STALE_FRAME_SECONDS:
        _recover_from_stall(self, 'frame unchanged %.1fs after input' % (
            now - _INPUT_STATE['unchanged_since']))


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
    try:
        _observe_frame(self, frame)
    except Exception as error:
        logger.debug('frame observation failed: %s', error)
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
