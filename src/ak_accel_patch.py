"""国际服任务自动 AK 加速：挂钩任务执行器生命周期。

开启 ``Auto Accelerate Global Server with AK`` 后：
- onetime 任务开始前，若当前服务器为「国际服」，用 AK 一键协议加速；
- 任务结束（含异常/停止）后，停止加速并退出 AK 客户端。

trigger 任务（自动战斗/拾取等常驻触发任务）不触发，避免频繁启停加速器。
任何失败都降级为原行为（见 ak_accelerator 内部吞异常策略）。
"""

import logging

logger = logging.getLogger(__name__)

_INSTALLED = False
_PATCHED_PREPARE = None
_PATCHED_FINISH = None
_original_prepare = None
_original_finish = None
# 记录本次加速是否由本补丁启动，避免误停用户手动开的 AK
_accel_owned = False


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


def _should_accelerate(task=None):
    """当前任务是否应当自动加速（开关开 + 国际服）。

    服务器判定优先级与客户端选择一致：定时任务的 ``--schedule-server`` 是
    进程启动参数、权威且不受上一步 override 残留影响，优先采用；否则退回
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
        return get_current_server() == SERVER_GLOBAL
    except Exception:
        return False


def _task_log(task, message):
    """优先走任务自己的日志（带 notify 样式），失败退回模块日志。"""
    try:
        if task is not None and hasattr(task, 'log_info'):
            task.log_info(message)
            return
    except Exception:
        pass
    logger.info(message)


def _patched_prepare_task_for_run(self, is_trigger_task):
    """任务执行前的钩子：国际服 onetime 任务启动加速。"""
    global _accel_owned
    try:
        if _original_prepare is not None:
            _original_prepare(self, is_trigger_task)
    finally:
        # trigger 任务不加速；用户主动停止/退出事件已置位时也不再启动
        if is_trigger_task:
            return
        if getattr(self, 'exit_event', None) is not None and self.exit_event.is_set():
            return
        if not _should_accelerate(getattr(self, 'current_task', None)):
            return
        task = getattr(self, 'current_task', None)
        from src.ak_accelerator import accelerator
        from config import ak_exe_path
        ctrl = accelerator()
        if ctrl.start(ak_exe=ak_exe_path() or None,
                      log_info=lambda m: _task_log(task, m),
                      log_warning=lambda m: _task_log(task, m)):
            _accel_owned = True


def _patched_finish_task(self, task, is_trigger_task):
    """任务结束钩子：停止本补丁启动的加速并退出 AK。"""
    global _accel_owned
    try:
        if _original_finish is not None:
            _original_finish(self, task, is_trigger_task)
    finally:
        if is_trigger_task or not _accel_owned:
            return
        _accel_owned = False
        from src.ak_accelerator import accelerator
        from config import ak_exe_path
        ctrl = accelerator()
        ctrl.stop(ak_exe=ak_exe_path() or None,
                  log_info=lambda m: _task_log(task, m),
                  log_warning=lambda m: _task_log(task, m))


def stop_now():
    """供程序退出清理调用：若加速由本补丁启动则立即停止。"""
    global _accel_owned
    if not _accel_owned:
        return
    _accel_owned = False
    try:
        from src.ak_accelerator import accelerator
        accelerator().stop()
    except Exception as error:
        logger.warning('AK accel cleanup on exit failed: %s', error)


def install():
    """幂等安装补丁；失败静默降级为框架原行为。"""
    global _INSTALLED, _PATCHED_PREPARE, _PATCHED_FINISH, \
        _original_prepare, _original_finish
    if _INSTALLED:
        return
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
