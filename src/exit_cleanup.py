"""Ensure every manually triggered task stops when the app exits.

The framework sets exit_event and destroys the executor on window close, but a
task waiting inside OCR/wait_until can outlive that. Disabling every manual
task up front makes the next framework check point abort it, and clearing the
current task lets the UI stop showing a stale run.
"""

import logging

logger = logging.getLogger(__name__)

_INSTALLED = False
_PATCHED = None  # 记录包装后的 init_app_config，用于幂等（Cython 编译后函数无法挂属性）


def stop_all_manual_tasks():
    """Abort any running task on exit without changing saved task settings.

    Only the in-memory ``_enabled`` flag is cleared for the task that is
    actually running, so the framework's next ``check_enabled()`` aborts it.
    ``Task.disable()`` is deliberately NOT used here: for TriggerTask it also
    writes ``config['_enabled'] = False`` and persists the file, which made
    every trigger task come back disabled on the next launch ("残留配置").
    Trigger tasks that are merely enabled (not running) need no action at all
    - process exit stops their scheduling and must not erase the user's
    preference to have them auto-enabled next time.
    """
    # 若国际服任务启用了 AK 自动加速且仍在进行，使用短超时干净停止，避免卡死 Qt 退出。
    try:
        from src.ak_accel_patch import stop_now as stop_ak_accel
        stop_ak_accel(timeout=3)
    except Exception as error:
        logger.warning('AK accel exit cleanup failed: %s', error)
    try:
        from Mon import og
        executor = getattr(og, 'executor', None) or getattr(
            getattr(og, 'app', None), 'executor', None)
        if executor is not None:
            current = getattr(executor, 'current_task', None)
            for task in list(executor.get_all_tasks()):
                # Release held keys/buttons BEFORE clearing the flag: send_key_up
                # calls reset_scene() -> check_enabled(), which raises once
                # _enabled is False and would otherwise drop a held key (e.g. W).
                if task is not current:
                    continue
                try:
                    release = getattr(task, 'release_held_inputs', None)
                    if callable(release):
                        release()
                except Exception as error:
                    logger.warning('failed to release held inputs for %s: %s', task, error)
                # In-memory only: no config write, so the setting survives restart.
                try:
                    task._enabled = False
                except Exception as error:
                    logger.warning('failed to stop %s on exit: %s', task, error)
            try:
                if current is not None:
                    current.unpause()  # wake any wait_until so it hits check_enabled
            except Exception:
                pass
    except Exception as error:
        logger.warning('exit cleanup failed: %s', error)
    # 无论 executor 是否已初始化，退出时都必须停掉 F 键监听线程并恢复 GetAsyncKeyState 钩子。
    try:
        from src.combat.FKeyStart import f_key_watcher, uninstall_self_f_filter
        f_key_watcher.stop()
        uninstall_self_f_filter()
    except Exception as error:
        logger.warning('F-key watcher cleanup failed: %s', error)


def _connect(app):
    app.aboutToQuit.connect(stop_all_manual_tasks)


def install():
    """Install the quit cleanup once; prefers Mon.hooks with Qt/atexit fallback."""
    global _INSTALLED, _PATCHED
    if _INSTALLED:
        return
    try:
        from Mon.hooks import hooks
        hooks.register_app_about_to_quit(stop_all_manual_tasks, name='monster_ww.exit_cleanup', order=10)
        _INSTALLED = True
        logger.info('exit cleanup registered via Mon.hooks')
        return
    except ImportError:
        pass
    except Exception as error:
        logger.warning('exit cleanup Mon.hooks registration failed, falling back: %s', error)
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            _connect(app)
            _INSTALLED = True
            logger.info('exit cleanup installed')
            return
        from Mon.ui.qt.util import app as app_util
        original = app_util.init_app_config
        # 幂等靠模块级 _PATCHED 比对，不用函数属性：Cython 编译后函数是
        # builtin_function_or_method，无法 setattr，挂属性会让 install 抛异常、
        # 退出清理从未注册（触发任务因此每次退出被框架写盘关闭）。
        if _PATCHED is not None and app_util.init_app_config is _PATCHED:
            _INSTALLED = True
            return

        def patched(*args, **kwargs):
            result = original(*args, **kwargs)
            qapp = result[0]
            _connect(qapp)
            return result

        app_util.init_app_config = patched
        _PATCHED = patched
        _INSTALLED = True
        logger.info('exit cleanup deferred to QApplication creation')
    except Exception as error:
        logger.warning('failed to install exit cleanup: %s', error)
