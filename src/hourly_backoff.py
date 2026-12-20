"""整点退避：整点前后关闭鸣潮客户端，窗口结束后自动重启并登录。

配置位于 Basic Options：
  * Hourly Backoff Enabled：总开关（默认开启）
  * Hourly Backoff Before Minutes：整点前多少分钟开始关闭（默认 5，即 7:55）
  * Hourly Backoff After Minutes：整点后多少分钟结束退避（默认 5，即 8:05）

只要程序在后台运行（无论是否点击启动），到达窗口就会结束所有鸣潮客户端进程；
窗口期间若客户端再次出现也会被关闭。窗口结束时，若期间确实关闭过客户端，
则重新启动客户端并让执行器的自动登录触发任务完成登录。
"""

import logging
import os
import threading
from datetime import datetime

logger = logging.getLogger(__name__)

ENABLED_KEY = 'Hourly Backoff Enabled'
BEFORE_KEY = 'Hourly Backoff Before Minutes'
AFTER_KEY = 'Hourly Backoff After Minutes'

DEFAULT_ENABLED = True
DEFAULT_BEFORE_MINUTES = 5
DEFAULT_AFTER_MINUTES = 5
MAX_MINUTES = 59
POLL_SECONDS = 5.0

_CLIENT_EXE_NAMES = frozenset({'client-win64-shipping.exe', 'wuthering waves.exe'})

_INSTALLED = False
_WATCHER = None


def _clamp_minutes(value, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_MINUTES, number))


def read_settings():
    """Read (enabled, before_minutes, after_minutes) from Basic Options."""
    enabled = DEFAULT_ENABLED
    before = DEFAULT_BEFORE_MINUTES
    after = DEFAULT_AFTER_MINUTES
    try:
        from Mon import og
        config = og.global_config.get_config('Basic Options')
        enabled = bool(config.get(ENABLED_KEY, DEFAULT_ENABLED))
        before = _clamp_minutes(config.get(BEFORE_KEY, DEFAULT_BEFORE_MINUTES), DEFAULT_BEFORE_MINUTES)
        after = _clamp_minutes(config.get(AFTER_KEY, DEFAULT_AFTER_MINUTES), DEFAULT_AFTER_MINUTES)
    except Exception as error:
        logger.debug('hourly backoff: settings unavailable, using defaults: %s', error)
    return enabled, before, after


def in_backoff_window(now, before_minutes, after_minutes):
    """Whether ``now`` falls into the window around the nearest full hour.

    The window spans ``[hour - before_minutes, hour + after_minutes]``; the
    start is inclusive and the end is exclusive (e.g. 7:55:00 <= t < 8:05:00
    for the default 5/5 settings).
    """
    before = _clamp_minutes(before_minutes, 0)
    after = _clamp_minutes(after_minutes, 0)
    if before <= 0 and after <= 0:
        return False
    if before + after >= 60:
        after = max(0, 59 - before)
    minute_in_hour = now.minute + now.second / 60.0 + now.microsecond / 60_000_000.0
    if after > 0 and minute_in_hour < after:
        return True
    if before > 0 and (60.0 - minute_in_hour) <= before:
        return True
    return False


def list_client_processes():
    """Return running WuWa client processes as ``(proc, exe_path, basename)``."""
    found = []
    try:
        import psutil
    except Exception:
        return found
    for proc in psutil.process_iter(['pid', 'name', 'exe']):
        try:
            info = proc.info or {}
            name = str(info.get('name') or '').lower()
            exe = str(info.get('exe') or '')
            base = os.path.basename(exe).lower() if exe else name
            if base in _CLIENT_EXE_NAMES or name in _CLIENT_EXE_NAMES:
                found.append((proc, exe, base or name))
        except Exception:
            continue
    return found


def close_clients():
    """Terminate every running WuWa client; returns the number signalled."""
    targets = list_client_processes()
    if not targets:
        return 0
    closed = []
    for proc, exe, base in targets:
        try:
            logger.info('hourly backoff: closing %s (pid=%s)', base, getattr(proc, 'pid', '?'))
            proc.kill()
            closed.append(proc)
        except Exception as error:
            logger.warning(
                'hourly backoff: failed to close %s (pid=%s): %s',
                base, getattr(proc, 'pid', '?'), error,
            )
    if closed:
        try:
            import psutil
            psutil.wait_procs(closed, timeout=3)
        except Exception:
            pass
    return len(closed)


def _get_executor(og):
    executor = getattr(og, 'executor', None)
    if executor is None:
        executor = getattr(getattr(og, 'app', None), 'executor', None)
    return executor


def _stop_running_task():
    """Abort a running one-time task so killing the client cannot exit the app."""
    try:
        from Mon import og
        executor = _get_executor(og)
        current = getattr(executor, 'current_task', None) if executor is not None else None
        if current is None:
            return
        try:
            from Mon.task.task import TriggerTask
            if isinstance(current, TriggerTask):
                return
        except Exception:
            pass
        logger.info('hourly backoff: stopping running task %s', getattr(current, 'name', current))
        executor.stop_current_task()
    except Exception:
        logger.exception('hourly backoff: failed to stop running task')


def restore_client():
    """Launch the game client again and resume trigger tasks for auto login."""
    try:
        from Mon import og
    except Exception as error:
        logger.warning('hourly backoff: runtime unavailable, skip restore: %s', error)
        return False
    exit_event = getattr(og, 'exit_event', None)
    if exit_event is not None and exit_event.is_set():
        return False
    device_manager = getattr(og, 'device_manager', None)
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if controller is None:
        logger.warning('hourly backoff: start controller unavailable, skip restore')
        return False
    try:
        if device_manager is not None:
            device_manager.do_refresh(True)
    except Exception as error:
        logger.debug('hourly backoff: device refresh failed: %s', error)
    started = True
    try:
        started = bool(controller.start_device(initial_refresh_done=False))
    except Exception:
        logger.exception('hourly backoff: failed to start game client')
        started = False
    if not started:
        logger.warning('hourly backoff: game client did not start; skip login')
        return False
    executor = _get_executor(og)
    if executor is not None:
        try:
            executor.start()
        except Exception:
            logger.exception('hourly backoff: failed to start executor for login')
            return False
    return True


class HourlyBackoff:
    """Background watcher that enforces the hourly client backoff window."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._in_window = False
        self._closed_any = False
        self._suppress_cm = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name='appruntime-hourly-backoff', daemon=True)
        self._thread.start()
        logger.info('hourly backoff watcher started')

    def stop(self):
        self._stop.set()
        self._leave_auto_exit_suppress()

    def _run(self):
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.tick(datetime.now())
            except Exception:
                logger.exception('hourly backoff tick failed')

    def _enter_auto_exit_suppress(self):
        if self._suppress_cm is not None:
            return
        try:
            from src.bootstrap import suppress_auto_exit
            cm = suppress_auto_exit()
            cm.__enter__()
            self._suppress_cm = cm
        except Exception as error:
            logger.debug('hourly backoff: auto-exit suppress unavailable: %s', error)

    def _leave_auto_exit_suppress(self):
        cm = self._suppress_cm
        if cm is None:
            return
        self._suppress_cm = None
        try:
            cm.__exit__(None, None, None)
        except Exception as error:
            logger.debug('hourly backoff: auto-exit suppress release failed: %s', error)

    def tick(self, now=None):
        now = now or datetime.now()
        enabled, before, after = read_settings()
        in_window = enabled and in_backoff_window(now, before, after)
        if in_window:
            if not self._in_window:
                logger.info(
                    'hourly backoff: window entered at %s (before=%d, after=%d)',
                    now.strftime('%H:%M:%S'), before, after,
                )
                self._enter_auto_exit_suppress()
                _stop_running_task()
            self._in_window = True
            closed = close_clients()
            if closed:
                self._closed_any = True
                logger.info('hourly backoff: closed %d game client process(es)', closed)
            return
        if self._in_window:
            self._in_window = False
            logger.info('hourly backoff: window left at %s', now.strftime('%H:%M:%S'))
            should_restore = self._closed_any
            self._closed_any = False
            if should_restore and not self._stop.is_set():
                logger.info('hourly backoff: restoring game client and login')
                try:
                    restore_client()
                finally:
                    self._leave_auto_exit_suppress()
            else:
                self._leave_auto_exit_suppress()
        else:
            self._closed_any = False


def install():
    """Start the hourly backoff watcher once."""
    global _INSTALLED, _WATCHER
    if _INSTALLED:
        return
    _INSTALLED = True
    watcher = HourlyBackoff()
    _WATCHER = watcher
    watcher.start()
