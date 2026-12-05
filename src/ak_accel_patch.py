"""国际服任务自动 AK 加速：挂钩任务执行器生命周期。

开启 ``Auto Accelerate Global Server with AK`` 后：
- onetime 任务开始前，若当前服务器为「国际服」，用 AK 一键协议加速；
- 任务结束（含异常/停止）后，停止加速并退出 AK 客户端。

trigger 任务（自动战斗/拾取等常驻触发任务）不触发，避免频繁启停加速器。
任何失败都降级为原行为（见 ak_accelerator 内部吞异常策略）。
"""

import logging
import threading

logger = logging.getLogger(__name__)

_INSTALLED = False
_PATCHED_PREPARE = None
_PATCHED_FINISH = None
_original_prepare = None
_original_finish = None
# 记录本次加速是否由本补丁启动，避免误停用户手动开的 AK
_accel_owned = False
_ACCEL_LOCK = threading.Lock()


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


def set_owned(owned):
    """线程安全地更新 AK 加速器的本模块归属标记（供显式 AK 步骤与自动钩子共用）。"""
    global _accel_owned
    with _ACCEL_LOCK:
        _accel_owned = bool(owned)


def _should_accelerate(task=None):
    """当前任务是否应当自动加速（开关开 + 国际服）。

    服务器判定优先级与客户端选择一致：定时任务的 ``--schedule-server`` 是
    进程启动参数、权威且不受上一步 override 残留影响，优先采用；其次读取
    任务自身选择的服务器（如多账号首个启用账号 / 自定义任务流）；最后退回
    ``get_current_server()``（手动任务读全局配置 / 账号临时 override）。
    """
    try:
        from config import ak_accel_enabled, get_current_server, SERVER_GLOBAL
        if not ak_accel_enabled():
            return False
        try:
            from src.schedule_runtime import scheduled_server
            scheduled = scheduled_server()
            if scheduled in ('国服', '国际服'):
                return scheduled == SERVER_GLOBAL
        except Exception:
            pass
        if task is not None:
            try:
                from src.device_selection_patch import _task_selected_server
                selected = _task_selected_server(task)
                if selected in ('国服', '国际服'):
                    return selected == SERVER_GLOBAL
            except Exception:
                pass
        return get_current_server() == SERVER_GLOBAL
    except Exception:
        return False


def ensure_accelerated_for_server(server, task=None, cancel_check=None):
    """在流程切换到国际服并即将启动客户端前按需自动开启 AK 加速。"""
    try:
        from config import ak_accel_enabled, SERVER_GLOBAL
        if not ak_accel_enabled() or server != SERVER_GLOBAL:
            return False
    except Exception:
        return False
    return _start_accel(task=task, cancel_check=cancel_check)


def _start_accel(task=None, cancel_check=None):
    """触发 AK 加速；只要发起了协议启动就记为 owned，避免慢启动超时后漏停漏计费。"""
    from src.ak_accelerator import accelerator
    from config import ak_exe_path
    ctrl = accelerator()
    ctrl._launch_triggered = False
    kwargs = {
        'ak_exe': ak_exe_path() or None,
        'log_info': lambda m: _task_log(task, m),
        'log_warning': lambda m: _task_log(task, m),
    }
    if cancel_check is not None:
        kwargs['cancel_check'] = cancel_check
    try:
        started = bool(ctrl.start(**kwargs))
    except TypeError:
        kwargs.pop('cancel_check', None)
        started = bool(ctrl.start(**kwargs))
    if started or getattr(ctrl, '_launch_triggered', False):
        set_owned(True)
    return started


def _on_before_start(controller, task=None):
    """任务启动前钩子（先于 start_device 拉起客户端）：国际服开启自动加速时先加速再启游。"""
    if task is None:
        return
    # 若工作流自行控制启动顺序（含显式 ak_start/start_game 步骤或关闭了任务启动自动启游），
    # 不在框架 pre-start 阶段提前抢跑，改由流程步骤内部按序触发。
    try:
        from src.flow_start_patch import _should_skip_start_device
        if _should_skip_start_device(task):
            return
    except Exception:
        pass
    if not _should_accelerate(task):
        return
    _start_accel(task=task)


def _task_log(task, message):
    """优先走任务自己的日志（带 notify 样式），失败退回模块日志。"""
    try:
        if task is not None and hasattr(task, 'log_info'):
            task.log_info(message)
            return
    except Exception:
        pass
    logger.info(message)


def _on_task_prepare(executor, is_trigger_task):
    """任务执行前钩子：仅在框架 prepare 成功且未退出时为国际服 onetime 任务兜底启动加速。"""
    if is_trigger_task:
        return
    if getattr(executor, 'exit_event', None) is not None and executor.exit_event.is_set():
        return
    task = getattr(executor, 'current_task', None)
    if not _should_accelerate(task):
        return
    cancel = (lambda: bool(executor.exit_event.is_set())) if getattr(executor, 'exit_event', None) is not None else None
    _start_accel(task=task, cancel_check=cancel)


def _on_task_finish(executor, task, is_trigger_task):
    """任务结束钩子：停止本补丁启动的加速并退出 AK。"""
    global _accel_owned
    if is_trigger_task:
        return
    with _ACCEL_LOCK:
        if not _accel_owned:
            return
        _accel_owned = False
    from src.ak_accelerator import accelerator
    from config import ak_exe_path
    ctrl = accelerator()
    ctrl.stop(ak_exe=ak_exe_path() or None,
              log_info=lambda m: _task_log(task, m),
              log_warning=lambda m: _task_log(task, m))


def _patched_prepare_task_for_run(self, is_trigger_task):
    """任务执行前的补丁：严格先执行原 prepare，成功后再启动加速（绝不在 finally 中 return）。"""
    if _original_prepare is not None:
        _original_prepare(self, is_trigger_task)
    _on_task_prepare(self, is_trigger_task)


def _patched_finish_task(self, task, is_trigger_task):
    """任务结束补丁：不吞原 finish 异常，按需清理本补丁启动的加速。"""
    try:
        if _original_finish is not None:
            _original_finish(self, task, is_trigger_task)
    finally:
        _on_task_finish(self, task, is_trigger_task)


def stop_now(timeout=None):
    """供程序退出清理调用：若加速由本补丁启动则立即停止。"""
    global _accel_owned
    with _ACCEL_LOCK:
        if not _accel_owned:
            return
        _accel_owned = False
    try:
        from src.ak_accelerator import accelerator
        from config import ak_exe_path
        kwargs = {'ak_exe': ak_exe_path() or None}
        if timeout is not None:
            kwargs['timeout'] = timeout
        accelerator().stop(**kwargs)
    except Exception as error:
        logger.warning('AK accel cleanup on exit failed: %s', error)


def install():
    """幂等安装 AK 加速扩展；优先通过 Mon.hooks 注册，旧框架回退补丁。"""
    global _INSTALLED, _PATCHED_PREPARE, _PATCHED_FINISH, \
        _original_prepare, _original_finish
    if _INSTALLED:
        return
    try:
        from Mon.hooks import hooks
        hooks.register_before_start(_on_before_start, name='monster_ww.ak_accel.before_start', order=5)
        hooks.register_task_prepare(_on_task_prepare, name='monster_ww.ak_accel.prepare', order=10)
        hooks.register_task_finish(_on_task_finish, name='monster_ww.ak_accel.finish', order=10)
        _INSTALLED = True
        logger.info('AK accelerator hooks registered via Mon.hooks')
        return
    except ImportError:
        pass
    except Exception as error:
        logger.warning('AK accelerator Mon.hooks registration failed, falling back: %s', error)
    try:
        from Mon.task.TaskExecutor import TaskExecutor

        if _PATCHED_PREPARE is not None and \
                getattr(TaskExecutor, '__dict__', {}).get('_prepare_task_for_run') is _PATCHED_PREPARE:
            _INSTALLED = True
            return

        _original_prepare = TaskExecutor._prepare_task_for_run
        _original_finish = TaskExecutor._finish_task
        _patched_prepare = _BoundMethod(_patched_prepare_task_for_run)
        _patched_finish = _BoundMethod(_patched_finish_task)
        TaskExecutor._prepare_task_for_run = _patched_prepare
        TaskExecutor._finish_task = _patched_finish
        _PATCHED_PREPARE = _patched_prepare
        _PATCHED_FINISH = _patched_finish

        _INSTALLED = True
        logger.info('AK accelerator patch installed')
    except Exception as error:
        logger.warning('failed to install AK accelerator patch: %s', error)
