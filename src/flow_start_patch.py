"""避免自定义工作流与框架预启动重复启动游戏。

框架的 ``StartController.start()`` 在把任务交给执行器之前，会先执行自己的
``start_device()``：按全局配置的 exe 路径启动游戏、等窗口、查 HDR。但用户的
自定义工作流（CustomFlowTask）第一步通常就是 ``start_game``（带明确服务器参数，
且会自己关闭另一个服务器的客户端）。两者叠加导致：

  * 游戏被启动两次（框架一次 + 工作流一次）；
  * 工作流任务要等框架那套启动完成后才进入执行器，状态栏因此迟迟不显示运行中。

本项目在 ``main.py`` 早期 monkeypatch ``StartController.start_device``：
两种情况下跳过框架预启动——(1) Basic Options 的
``Auto Start Game When Task Starts`` 关闭（F9 / 运行任务不再自动拉起游戏）；
(2) 本次任务是 CustomFlowTask，且其选中工作流在 start_game 之前只有 AK 启停
步骤（或 start_game 本身就是首个启用步骤）。跳过时让工作流全权控制游戏启停
（含服务器选择），AK 步骤才能真正早于游戏启动执行。其它任务走框架原行为。

!! 编译版约束（与 device_selection_patch 同样的两个坑）!!
Cython 把函数编译成 builtin：无法 setattr 自定义属性（幂等用模块级变量），
也不实现描述符协议（用 _BoundMethod 保证实例调用拿到 self）。
"""

import logging

logger = logging.getLogger(__name__)

# 与 config.py 的 Basic Options 开关同名；这里只读取，不写。
TASK_START_KEY = 'Auto Start Game When Task Starts'

_INSTALLED = False
_PATCHED = None
_original_start_device = None


class _BoundMethod:
    """描述符：把 (self, ...) 函数绑定为实例方法，兼容 Cython 编译环境。"""

    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return self.func
        func = self.func

        def bound(*args, **kwargs):
            return func(instance, *args, **kwargs)

        return bound


def _wants_task_start_game():
    """F9 / 运行任务前是否允许框架预启动the game；读不到配置时保持原行为。"""
    try:
        from Mon import og
        cfg = og.global_config.get_config('Basic Options')
        return bool(cfg.get(TASK_START_KEY, True))
    except Exception as error:
        logger.debug('task-start auto launch switch read failed: %s', error)
        return True


def _flow_starts_game(task):
    """任务是否为「start_game 之前只有 AK 步骤」的自定义工作流。

    AK 步骤不依赖游戏窗口，放在 start_game 前面时应当由流程自己拉起游戏；
    如果这里有其它步骤（例如 login），仍按框架预启动处理，避免破坏原有流程。
    """
    try:
        from src.task.CustomFlowTask import CustomFlowTask
        if not isinstance(task, CustomFlowTask):
            return False
        from src.task.routine.FlowSteps import (
            DEFAULT_FLOW_NAME, FLOW_SELECTOR, FlowStepStore, normalize_items,
        )
        executor = getattr(task, 'executor', None)
        folder = getattr(executor, 'config_folder', None)
        if not folder:
            return False
        flows = FlowStepStore(folder).load()
        # 与 CustomFlowTask.run 用同一套流程解析（含定时任务 --routine-plan），
        # 否则预启动按 A 流程判断、实际执行 B 流程，会重复启动游戏。
        from src.schedule_runtime import scheduled_plan_for
        name = scheduled_plan_for(task) or task.config.get(FLOW_SELECTOR, DEFAULT_FLOW_NAME)
        if name not in flows:
            name = DEFAULT_FLOW_NAME
        steps = normalize_items(flows.get(name, []))
        enabled = [s for s in steps if s.get('enabled')]
        if not enabled:
            return False
        try:
            from src.task.routine.AKStep import AK_START, AK_STOP
            ak_steps = {AK_START, AK_STOP}
        except Exception:
            ak_steps = {'ak_start', 'ak_stop'}
        for item in enabled:
            step_id = item.get('id')
            if step_id == 'start_game':
                return True
            if step_id not in ak_steps:
                return False
        return False
    except Exception as error:
        logger.debug('flow starts-game detection failed: %s', error)
        return False


def _should_skip_start_device(task):
    """Return skip reason string if framework start_device should be skipped, else None."""
    if not _wants_task_start_game():
        return 'task-start auto launch disabled'
    if _flow_starts_game(task):
        return 'custom flow owns game start'
    return None


def _should_start_device_hook(controller, task):
    reason = _should_skip_start_device(task)
    if reason:
        task_name = type(task).__name__ if task is not None else None
        flow_name = None
        try:
            from src.schedule_runtime import scheduled_plan_for
            flow_name = (scheduled_plan_for(task)
                         or getattr(task, 'config', {}).get('Custom Flow')
                         or getattr(task, 'flow_name', None))
        except Exception:
            pass
        logger.info('%s; skipping framework start_device task=%s flow=%s',
                    reason, task_name, flow_name)
        return False, reason
    return True, None


def _start_device(self, *args, **kwargs):
    """只拦截框架在任务运行前的预启动，放行任务内部显式启动。

    框架预启动必定带 ``initial_refresh_done=True``（StartController._do_start），
    而自定义工作流的 start_game 步骤（CustomFlowTask._start_client）和更新重启
    恢复（BaseWWTask.handle_game_update_restart）走 Task.start_device()，不带该
    参数。若两者一起拦截，关掉「运行任务时自动启动游戏」后，流程里显式声明的
    启动步骤也会被跳过——表现为日志打印 Starting ... client 却没有真正的
    starting game，游戏窗口永远不出现。
    """
    if not kwargs.get('initial_refresh_done', False):
        return _original_start_device(self, *args, **kwargs)
    task = self.__dict__.get('_active_task')
    allow, _reason = _should_start_device_hook(self, task)
    if not allow:
        # start_device 成功时会发 starting_emulator(True, None, 0) 通知 UI 收起
        # 启动进度条；这里必须同样发出，否则弹窗会一直转圈。
        try:
            from Mon import communicate
            communicate.starting_emulator.emit(True, None, 0)
        except Exception:
            pass
        return True
    return _original_start_device(self, *args, **kwargs)


def install():
    """安装预启动控制扩展：优先注册 Mon.hooks，旧框架回退补丁。"""
    global _INSTALLED, _PATCHED, _original_start_device
    if _INSTALLED:
        return
    try:
        from Mon.hooks import hooks
        hooks.register_should_start_device(
            _should_start_device_hook, name='appruntime.flow_start', order=10
        )
        _INSTALLED = True
        logger.info('flow start hook registered via Mon.hooks')
        return
    except ImportError:
        pass
    except Exception as error:
        logger.warning('flow start Mon.hooks registration failed, falling back: %s', error)
    try:
        from Mon.core.start_controller import StartController
        if _PATCHED is not None and getattr(StartController, '__dict__', {}).get('start_device') is _PATCHED:
            _INSTALLED = True
            return
        _original_start_device = StartController.start_device
        patched = _BoundMethod(_start_device)
        StartController.start_device = patched
        _PATCHED = patched
        _INSTALLED = True
        logger.info('flow start patch installed (no duplicate game launch)')
    except Exception as error:
        logger.warning('failed to install flow start patch: %s', error)
