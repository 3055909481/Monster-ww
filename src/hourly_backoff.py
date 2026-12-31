"""整点退避：整点前后关闭游戏客户端，窗口结束后自动重启并登录。

配置位于 Basic Options：
  * Hourly Backoff Enabled：总开关（默认关闭）
  * Hourly Backoff Before Minutes：整点前多少分钟开始关闭（默认 5，即 7:55）
  * Hourly Backoff After Minutes：整点后多少分钟结束退避（默认 5，即 8:05）

仅在存在运行中/排队中/待启动的一次性任务时生效；程序空闲（没有任务）时
绝不关闭或重启客户端，避免无人操作时仍出现「整点准时下线并自动登录」的
脚本特征，也不会在玩家手动游玩时强杀游戏。
"""

import logging
import os
import threading
from datetime import datetime

logger = logging.getLogger(__name__)

ENABLED_KEY = 'Hourly Backoff Enabled'
SERVER_KEY = 'Hourly Backoff Server'
BEFORE_KEY = 'Hourly Backoff Before Minutes'
AFTER_KEY = 'Hourly Backoff After Minutes'

SERVER_SCOPE_ALL = '全部'
SERVER_SCOPE_CN = '国服'
SERVER_SCOPE_GLOBAL = '国际服'
SERVER_SCOPE_OPTIONS = (SERVER_SCOPE_ALL, SERVER_SCOPE_CN, SERVER_SCOPE_GLOBAL)
DEFAULT_SERVER_SCOPE = SERVER_SCOPE_ALL

DEFAULT_ENABLED = False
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


def read_server_scope():
    """Read the server scope restriction from Basic Options."""
    try:
        from Mon import og
        config = og.global_config.get_config('Basic Options')
        value = config.get(SERVER_KEY, DEFAULT_SERVER_SCOPE)
        if value in SERVER_SCOPE_OPTIONS:
            return value
    except Exception as error:
        logger.debug('hourly backoff: server scope unavailable, using default: %s', error)
    return DEFAULT_SERVER_SCOPE


def get_active_server():
    """Return the currently active server ('国服' or '国际服')."""
    try:
        import config as app_config
        server = app_config.get_current_server()
        if server in (SERVER_SCOPE_CN, SERVER_SCOPE_GLOBAL):
            return server
    except Exception as error:
        logger.debug('hourly backoff: active server unavailable, using CN: %s', error)
    return SERVER_SCOPE_CN


def server_matches_scope(server, scope):
    """Whether ``server`` is restricted by ``scope``."""
    if not scope or scope == SERVER_SCOPE_ALL:
        return True
    return server == scope


def _norm_dir(path_value):
    if not isinstance(path_value, str) or not path_value.strip():
        return ''
    expanded = os.path.expandvars(path_value.strip().strip('"'))
    norm = os.path.normcase(os.path.normpath(expanded))
    return norm


def _is_under_dir(exe_path, root_dir):
    if not exe_path or not root_dir:
        return False
    norm_exe = _norm_dir(exe_path)
    norm_root = root_dir.rstrip(os.sep)
    return norm_exe == norm_root or norm_exe.startswith(norm_root + os.sep)


def infer_process_server(exe_path):
    """Infer whether ``exe_path`` belongs to CN or Global client based on configured paths."""
    if not exe_path:
        return None
    roots = []
    try:
        from Mon import og
        basic = og.global_config.get_config('Basic Options')
    except Exception:
        basic = {}
    key_map = (
        (SERVER_SCOPE_CN, 'CN Client Path'),
        (SERVER_SCOPE_GLOBAL, 'Global Client Path'),
    )
    for server, key in key_map:
        raw = basic.get(key) if isinstance(basic, dict) else None
        if raw:
            root = os.path.dirname(_norm_dir(raw))
            if root:
                roots.append((len(root), server, root))
    # Match longest (most specific) root first to avoid prefix overlap.
    roots.sort(key=lambda item: item[0], reverse=True)
    for _, server, root in roots:
        if _is_under_dir(exe_path, root):
            return server
    return None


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


def list_client_processes(server_scope=None):
    """Return running WuWa client processes as ``(pid, exe_path, basename)``.

    When ``server_scope`` is ``'国服'`` or ``'国际服'``, only processes belonging
    to that server are returned. Processes whose server cannot be inferred from
    configured client paths fall back to comparing against ``get_active_server()``.

    Uses the Toolhelp32 snapshot in ``src.client_lifecycle`` — a kernel-side
    scan that opens **no** handle against any process, unlike
    ``psutil.process_iter(['pid', 'name', 'exe'])``.
    """
    found = []
    try:
        from src.client_lifecycle import list_client_processes as scan
        processes = scan()
    except Exception as error:
        logger.debug('client process scan unavailable: %s', error)
        return found
    restrict = server_scope in (SERVER_SCOPE_CN, SERVER_SCOPE_GLOBAL)
    active_server = get_active_server() if restrict else None
    for pid, name, exe in processes:
        try:
            lowered = str(name or '').lower()
            base = os.path.basename(exe).lower() if exe else lowered
            if base in _CLIENT_EXE_NAMES or lowered in _CLIENT_EXE_NAMES:
                if restrict:
                    inferred = infer_process_server(exe)
                    if inferred is not None:
                        if inferred != server_scope:
                            continue
                    elif active_server != server_scope:
                        continue
                found.append((int(pid), exe, base or lowered))
        except Exception:
            continue
    return found


def close_clients(server_scope=None):
    """Ask running WuWa clients matching ``server_scope`` to exit; returns the count.

    Sends ``WM_CLOSE`` to each client's window — the same message the window's
    own close button sends — and waits for it to disappear. **No process is
    enumerated with per-process handles and nothing is force-terminated**, so
    the game performs its normal shutdown (save, disconnect, anti-cheat
    teardown). A client that ignores the request is left running and logged.
    """
    targets = list_client_processes(server_scope=server_scope)
    if not targets:
        return 0
    try:
        from src.client_lifecycle import find_client_windows, graceful_close_client
    except Exception as error:
        logger.warning('hourly backoff: graceful close unavailable: %s', error)
        return 0

    pid_to_hwnd = {pid: hwnd for hwnd, _title, pid, _path in find_client_windows()}
    timeout = _graceful_timeout()
    closed = 0
    for pid, exe, base in targets:
        try:
            logger.info('hourly backoff: closing %s (pid=%s)', base, pid)
            # When pid_to_hwnd has no match (e.g. title mismatch), graceful_close_client
            # falls back to find_hwnd_for_pid() and returns 'no_window' if still alive.
            result = graceful_close_client(pid_to_hwnd.get(pid, 0), pid, timeout=timeout)
            if result == 'closed':
                closed += 1
            else:
                logger.warning(
                    'hourly backoff: %s (pid=%s) did not exit (%s); leaving it running',
                    base, pid, result,
                )
        except Exception as error:
            logger.warning(
                'hourly backoff: failed to close %s (pid=%s): %s',
                base, pid, error,
            )
    return closed


def _graceful_timeout():
    try:
        from Mon import og
        basic = og.global_config.get_config('Basic Options')
        value = basic.get('Extra Client Graceful Close Timeout (s)', 20)
        return max(3.0, float(value))
    except Exception:
        return 20.0


def _has_active_work():
    """True when a one-time task is running, queued or pending start.

    The backoff window must never touch the game client while the app is idle:
    closing/restarting the client with no task running still looks like scripted
    hourly relogging to the server and terminates the game under the player.
    Unknown/not-ready runtime state returns False so idle never kills anything.
    """
    try:
        from Mon import og
    except Exception:
        return False
    if og is None:
        return False
    try:
        executor = _get_executor(og)
        if executor is not None:
            current = getattr(executor, 'current_task', None)
            if current is not None and not _is_trigger_task(current):
                return True
            queue_obj = getattr(executor, 'onetime_task_queue', None)
            if queue_obj is not None:
                try:
                    e_lock = getattr(executor, 'lock', None)
                    if e_lock is not None:
                        with e_lock:
                            queued = list(queue_obj)
                    else:
                        queued = list(queue_obj)
                    if any(not _is_trigger_task(t) for t in queued):
                        return True
                except Exception:
                    pass
        controller = getattr(getattr(og, 'app', None), 'start_controller', None)
        if controller is not None:
            active = controller.__dict__.get('_active_task') if hasattr(controller, '__dict__') else None
            if active is not None and not _is_trigger_task(active):
                return True
            pending_pair = getattr(controller, '_pending', None)
            if isinstance(pending_pair, (tuple, list)) and len(pending_pair) == 2:
                p_lock, p_tasks = pending_pair
                if p_lock is not None:
                    with p_lock:
                        pending_items = list(p_tasks) if p_tasks else []
                else:
                    pending_items = list(p_tasks) if p_tasks else []
                for ptask in pending_items:
                    if ptask is not None and not _is_trigger_task(ptask):
                        return True
        return False
    except Exception:
        return False


def _get_executor(og):
    executor = getattr(og, 'executor', None)
    if executor is None:
        executor = getattr(getattr(og, 'app', None), 'executor', None)
    return executor


def _is_trigger_task(task):
    try:
        from Mon.task.task import TriggerTask
        return isinstance(task, TriggerTask)
    except Exception:
        return False


def _cli_exit_after():
    """Return True when the current process was launched with ``-e`` / ``--exit``."""
    try:
        from Mon import og
        args = getattr(getattr(og, 'ok', None), 'args', None) or {}
        if args.get('exit'):
            return True
    except Exception:
        pass
    import sys
    return any(arg in ('-e', '--exit') for arg in (getattr(sys, 'argv', None) or ()))


def _append_unique_task(target_list, task, exit_after):
    if task is None or isinstance(task, int) or _is_trigger_task(task):
        return
    for idx, (existing, existing_exit) in enumerate(target_list):
        if existing is task:
            if exit_after and not existing_exit:
                target_list[idx] = (existing, True)
            return
    target_list.append((task, bool(exit_after)))


def _suspend_active_tasks():
    """Abort running/queued/pending one-time tasks and return ``[(task, exit_after), ...]``.

    Clears ``exit_after_task`` before aborting so TaskExecutor does not quit the
    app during the backoff window; the saved ``exit_after`` flag is reapplied
    when :func:`resume_tasks` restarts the task after the window closes.
    """
    suspended = []
    try:
        from Mon import og
    except Exception:
        return suspended

    executor = _get_executor(og)
    if executor is not None:
        current = getattr(executor, 'current_task', None)
        if current is not None and not _is_trigger_task(current):
            exit_after = bool(getattr(current, 'exit_after_task', False))
            try:
                current.exit_after_task = False
            except Exception:
                pass
            _append_unique_task(suspended, current, exit_after)
            logger.info(
                'hourly backoff: suspending running task %s (exit_after=%s)',
                getattr(current, 'name', current), exit_after,
            )
            try:
                if hasattr(executor, 'stop_current_task'):
                    executor.stop_current_task()
                elif hasattr(current, 'disable'):
                    current.disable()
            except Exception:
                logger.exception('hourly backoff: failed to stop running task')

        queue_obj = getattr(executor, 'onetime_task_queue', None)
        if queue_obj:
            lock = getattr(executor, 'lock', None)
            if lock is not None:
                with lock:
                    queued = list(queue_obj)
                    queue_obj.clear()
            else:
                queued = list(queue_obj)
                if hasattr(queue_obj, 'clear'):
                    queue_obj.clear()
            for qtask in queued:
                if _is_trigger_task(qtask):
                    continue
                exit_after = bool(getattr(qtask, 'exit_after_task', False))
                try:
                    qtask.exit_after_task = False
                except Exception:
                    pass
                try:
                    if hasattr(qtask, 'disable'):
                        qtask.disable()
                except Exception:
                    pass
                _append_unique_task(suspended, qtask, exit_after)
                logger.info(
                    'hourly backoff: suspending queued task %s (exit_after=%s)',
                    getattr(qtask, 'name', qtask), exit_after,
                )

    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if controller is not None:
        found_pending = []
        active = controller.__dict__.get('_active_task') if hasattr(controller, '__dict__') else None
        if active is not None:
            found_pending.append(active)
        pending_pair = getattr(controller, '_pending', None)
        if isinstance(pending_pair, (tuple, list)) and len(pending_pair) == 2:
            p_lock, p_tasks = pending_pair
            if p_lock is not None:
                with p_lock:
                    found_pending.extend(list(p_tasks))
            else:
                found_pending.extend(list(p_tasks))
        cli_exit = _cli_exit_after()
        has_controller_task = False
        for ptask in found_pending:
            if ptask is None or isinstance(ptask, int) or _is_trigger_task(ptask):
                continue
            has_controller_task = True
            exit_after = bool(getattr(ptask, 'exit_after_task', False) or cli_exit)
            try:
                ptask.exit_after_task = False
            except Exception:
                pass
            _append_unique_task(suspended, ptask, exit_after)
            logger.info(
                'hourly backoff: suspending pending start task %s (exit_after=%s)',
                getattr(ptask, 'name', ptask), exit_after,
            )
        if has_controller_task and hasattr(controller, 'cancel_start'):
            try:
                controller.cancel_start()
            except Exception:
                logger.exception('hourly backoff: failed to cancel pending start')

    return suspended


def _stop_running_task():
    """Backward-compatible helper: suspend running/queued/pending one-time tasks."""
    return _suspend_active_tasks()


def _wait_for_executor_idle(executor, exit_event=None, timeout=5.0, poll=0.2):
    """Ensure the executor has no stuck active task before resuming."""
    if executor is None:
        return True
    current = getattr(executor, 'current_task', None)
    if current is None:
        return True
    logger.info(
        'hourly backoff: executor still running %s before resume; requesting stop',
        getattr(current, 'name', current),
    )
    try:
        if hasattr(executor, 'stop_current_task'):
            executor.stop_current_task()
        elif hasattr(current, 'disable'):
            current.disable()
    except Exception:
        logger.exception('hourly backoff: failed to stop leftover task before resume')
    import time
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if exit_event is not None and exit_event.is_set():
            return False
        if getattr(executor, 'current_task', None) is None:
            return True
        if exit_event is not None:
            exit_event.wait(poll)
        else:
            time.sleep(poll)
    return getattr(executor, 'current_task', None) is None


def resume_tasks(tasks):
    """Resume one-time tasks that were suspended by the hourly backoff window."""
    if not tasks:
        return False
    try:
        from Mon import og
    except Exception as error:
        logger.warning('hourly backoff: runtime unavailable, skip resume: %s', error)
        return False
    exit_event = getattr(og, 'exit_event', None)
    if exit_event is not None and exit_event.is_set():
        return False
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if controller is None:
        logger.warning('hourly backoff: start controller unavailable, skip resume')
        return False
    executor = _get_executor(og)
    if not _wait_for_executor_idle(executor, exit_event=exit_event):
        logger.warning(
            'hourly backoff: executor is still busy with %s; skip resume to avoid resurrecting stuck task',
            getattr(getattr(executor, 'current_task', None), 'name', 'unknown'),
        )
        return False
    try:
        has_exit_after = any(bool(exit_after) for _, exit_after in tasks)
        if has_exit_after:
            from src.schedule_runtime import reset_launch_consumption
            reset_launch_consumption()
    except Exception as error:
        logger.debug('hourly backoff: reset_launch_consumption skipped: %s', error)
    resumed = 0
    for task, exit_after in tasks:
        try:
            logger.info(
                'hourly backoff: resuming task %s (exit_after=%s)',
                getattr(task, 'name', task), exit_after,
            )
            controller.start(task, exit_after=bool(exit_after))
            resumed += 1
        except Exception:
            logger.exception(
                'hourly backoff: failed to resume task %s',
                getattr(task, 'name', task),
            )
    return resumed > 0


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
        self._lock = threading.RLock()
        self._thread = None
        self._in_window = False
        self._closed_any = False
        self._suspended_tasks = []
        self._suppress_cm = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name='appruntime-hourly-backoff', daemon=True)
        self._thread.start()
        logger.info('hourly backoff watcher started')

    def clear_suspended_tasks(self):
        with self._lock:
            self._suspended_tasks.clear()
            self._closed_any = False

    def stop(self):
        self._stop.set()
        with self._lock:
            self._suspended_tasks.clear()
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
        scope = read_server_scope()
        in_window = enabled and in_backoff_window(now, before, after)
        with self._lock:
            was_in_window = self._in_window
            has_suspended = bool(self._suspended_tasks)
        if in_window and not _has_active_work() and not has_suspended:
            # Idle app with no suspended tasks must never close/relaunch the client:
            # hourly relogging with no task running is both a server-side script
            # signature and a forced game termination under a player.
            if was_in_window:
                with self._lock:
                    self._closed_any = False
            in_window = False
        if in_window:
            if scope == SERVER_SCOPE_ALL:
                if not was_in_window:
                    logger.info(
                        'hourly backoff: window entered at %s (before=%d, after=%d, scope=%s)',
                        now.strftime('%H:%M:%S'), before, after, scope,
                    )
                    self._enter_auto_exit_suppress()
                suspended_now = _stop_running_task() or ()
                closed = close_clients()
                with self._lock:
                    self._in_window = True
                    for task, exit_after in suspended_now:
                        _append_unique_task(self._suspended_tasks, task, exit_after)
                    if closed:
                        self._closed_any = True
                if closed:
                    logger.info('hourly backoff: closed %d game client process(es)', closed)
                return

            active_matches = server_matches_scope(get_active_server(), scope)
            suspended_now = (_stop_running_task() or ()) if active_matches else ()
            closed = close_clients(scope)
            if not (active_matches or suspended_now or closed):
                return
            if not was_in_window:
                logger.info(
                    'hourly backoff: window entered at %s (before=%d, after=%d, scope=%s)',
                    now.strftime('%H:%M:%S'), before, after, scope,
                )
                self._enter_auto_exit_suppress()
            with self._lock:
                self._in_window = True
                for task, exit_after in suspended_now:
                    _append_unique_task(self._suspended_tasks, task, exit_after)
                if closed:
                    self._closed_any = True
            if closed:
                logger.info(
                    'hourly backoff: closed %d game client process(es) (scope=%s)',
                    closed, scope,
                )
            return
        with self._lock:
            was_in_window = self._in_window
            if was_in_window:
                self._in_window = False
                should_restore = self._closed_any
                self._closed_any = False
                tasks_to_resume = list(self._suspended_tasks)
                self._suspended_tasks.clear()
            else:
                self._closed_any = False
                self._suspended_tasks.clear()
                should_restore = False
                tasks_to_resume = []
        if was_in_window:
            logger.info('hourly backoff: window left at %s', now.strftime('%H:%M:%S'))
            try:
                if not self._stop.is_set():
                    if tasks_to_resume:
                        logger.info(
                            'hourly backoff: resuming %d suspended task(s)',
                            len(tasks_to_resume),
                        )
                        resume_tasks(tasks_to_resume)
                    elif should_restore:
                        logger.info('hourly backoff: restoring game client and login')
                        restore_client()
            finally:
                self._leave_auto_exit_suppress()


def clear_suspended_tasks():
    """Discard any tasks suspended by the active backoff window (e.g. after user cancel)."""
    if _WATCHER is not None:
        _WATCHER.clear_suspended_tasks()


def install():
    """Start the hourly backoff watcher once."""
    global _INSTALLED, _WATCHER
    if _INSTALLED:
        return
    _INSTALLED = True
    watcher = HourlyBackoff()
    _WATCHER = watcher
    watcher.start()
