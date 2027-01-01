"""Unified runtime bootstrap for application entrypoints.

Consolidates identity setup, config migration, and Mon.hooks extensions so
``main.py``, ``main_debug.py``, and ``main_web.py`` execute the same runtime
pipeline with explicit warning logging instead of silent ``except: pass``.
"""

from __future__ import annotations

from contextlib import contextmanager
import importlib
import logging
import threading
from typing import Sequence, Tuple

logger = logging.getLogger(__name__)

_AUTO_EXIT_SUPPRESS_LOCK = threading.Lock()
_AUTO_EXIT_SUPPRESS_DEPTH = 0


@contextmanager
def suppress_auto_exit():
    """在预期的游戏重启（更新/资源修复/切服）期间临时屏蔽「游戏退出时退出应用」。"""
    global _AUTO_EXIT_SUPPRESS_DEPTH
    with _AUTO_EXIT_SUPPRESS_LOCK:
        _AUTO_EXIT_SUPPRESS_DEPTH += 1
    try:
        yield
    finally:
        with _AUTO_EXIT_SUPPRESS_LOCK:
            _AUTO_EXIT_SUPPRESS_DEPTH = max(0, _AUTO_EXIT_SUPPRESS_DEPTH - 1)


def is_auto_exit_suppressed() -> bool:
    with _AUTO_EXIT_SUPPRESS_LOCK:
        return _AUTO_EXIT_SUPPRESS_DEPTH > 0


def _on_should_exit_on_game_exit(hwnd_window=None) -> bool:
    return not is_auto_exit_suppressed()


def _on_task_finish_consume_schedule(executor, task, is_trigger_task):
    if is_trigger_task:
        return
    try:
        from src.schedule_runtime import mark_launch_task_finished
        mark_launch_task_finished(task)
    except Exception:
        pass


def _register_core_hooks():
    try:
        from Mon.hooks import hooks
        if hasattr(hooks, "register_should_exit_on_game_exit"):
            hooks.register_should_exit_on_game_exit(
                _on_should_exit_on_game_exit,
                name="appruntime.suppress_auto_exit",
                order=10,
            )
        hooks.register_task_finish(
            _on_task_finish_consume_schedule,
            name="appruntime.schedule_consume",
            order=90,
        )
    except Exception as exc:
        logger.debug("core Mon.hooks registration skipped: %s", exc)

# Pre-OK extensions: must run before ``OK(config)`` loads tasks/devices.
_PRE_OK_EXTENSIONS: Tuple[Tuple[str, bool], ...] = (
    ("src.config_migration", False),
    ("src.flow_start_patch", False),
    ("src.trigger_switch_patch", True),
    ("src.device_selection_patch", False),
)

# Post-OK-import extensions: install hooks / UI integrations before ``OK(config)``.
# Order matters: click_jitter must precede humanize_patch so jitter composes
# cleanly with humanized down_time.
_POST_OK_EXTENSIONS: Tuple[Tuple[str, bool], ...] = (
    ("src.ui_i18n_patch", True),
    ("src.schedule_patch", True),
    ("src.adaptive_interval", False),
    ("src.team_overlay", True),
    ("src.click_jitter", False),
    ("src.humanize_patch", False),
    ("src.runtime_diagnostics_patch", False),
    ("src.ocr_frame_patch", False),
    ("src.ak_accel_patch", False),
    ("src.exit_cleanup", False),
    ("src.endgame.kurobbs", False),
    ("src.hourly_backoff", False),
)


def _install_group(entries: Sequence[Tuple[str, bool]], *, include_qt: bool) -> list[str]:
    failed: list[str] = []
    for module_name, qt_only in entries:
        if qt_only and not include_qt:
            continue
        try:
            mod = importlib.import_module(module_name)
            install = getattr(mod, "install", None)
            if callable(install):
                install()
        except Exception as exc:
            failed.append(module_name)
            logger.warning("runtime extension %s failed to install: %s", module_name, exc)
    return failed


def install_pre_ok_extensions(*, gui_type: str = "qt") -> list[str]:
    """Install identity-dependent pre-OK extensions (config migration, device/start hooks)."""
    return _install_group(_PRE_OK_EXTENSIONS, include_qt=(gui_type == "qt"))


def install_post_ok_extensions(*, gui_type: str = "qt") -> list[str]:
    """Install execution, input-middleware, diagnostics, AK, UI, and exit extensions."""
    _register_core_hooks()
    return _install_group(_POST_OK_EXTENSIONS, include_qt=(gui_type == "qt"))


def bootstrap(*, gui_type: str = "qt"):
    """Apply product identity, load config, install all extensions, and return ``(OK, config)``."""
    try:
        from src.schedule_runtime import handle_schedule_launcher_relay
        if handle_schedule_launcher_relay():
            raise SystemExit(0)
    except SystemExit:
        raise
    except Exception as exc:
        logger.warning("schedule launcher relay failed: %s", exc)

    try:
        from src.identity import apply as apply_identity
        apply_identity()
    except Exception as exc:
        logger.warning("identity.apply failed: %s", exc)

    try:
        from src.peb_stealth import apply as apply_peb_stealth
        apply_peb_stealth()
    except Exception as exc:
        logger.warning("peb_stealth.apply failed: %s", exc)

    try:
        from src.runtime_hardening import apply as apply_runtime_hardening
        apply_runtime_hardening()
    except Exception as exc:
        logger.warning("runtime_hardening.apply failed: %s", exc)

    from config import config

    install_pre_ok_extensions(gui_type=gui_type)

    from Mon import OK

    install_post_ok_extensions(gui_type=gui_type)
    return OK, config
