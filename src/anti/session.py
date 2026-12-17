"""会话编排层：打破整点启动、连续运行、零间隔的运营侧时间规律。

与 ``humanize.py`` 的分工：

* ``humanize`` 处理「单次操作的微观特征」——延时、坐标、轨迹、按键时长；
* ``session`` 处理「整个运行会话的宏观节奏」——启动错峰、任务间隔、
  连续运行时长上限与强制休息。

反作弊的运营侧检测通常不看你点了哪里，而看：

1. 每天几乎同一秒启动、跑固定时长、然后整点退出（日级周期性）；
2. 账号 A 退出后 2 秒账号 B 立刻登录（多账号机械轮转）；
3. 连续 3 小时无一次人类式停顿（会话长度异常）。

本模块通过随机化和强制休息打散上述聚类特征。

接入
----
    from src.anti.session import SessionPacer, get_pacer

    pacer = get_pacer()                       # 全局单例
    pacer.before_start()                      # 在 ok.start() 之前调用
    pacer.between_accounts()                  # 多账号任务切换账号之间
    pacer.checkpoint()                        # 长时间任务循环内周期性调用

所有等待都响应 ``stop_event``（``threading.Event``），可被 UI 的停止按钮即时打断，
不会卡死退出流程。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from src.anti.humanize import HumanizeConfig, Humanizer, get_humanizer

logger = logging.getLogger(__name__)


class SessionPacer:
    """会话节奏控制器。线程安全，等待可中断。"""

    def __init__(self, humanizer: Optional[Humanizer] = None,
                 config: Optional[HumanizeConfig] = None) -> None:
        self._h = humanizer or get_humanizer() or Humanizer(config)
        self._stop = threading.Event()
        self._last_checkpoint = time.monotonic()

    # ------------------------- 生命周期 ------------------------- #

    def set_stop_event(self, event: threading.Event) -> None:
        """绑定框架的停止事件，使所有等待可被用户中断。"""
        self._stop = event

    def stop(self) -> None:
        self._stop.set()

    def reset_stop(self) -> None:
        self._stop.clear()

    def _interruptible_sleep(self, seconds: float) -> bool:
        """返回 True 表示正常睡满，False 表示被停止信号中断。"""
        if seconds <= 0:
            return not self._stop.is_set()
        return not self._stop.wait(timeout=seconds)

    # ------------------------- 节奏钩子 ------------------------- #

    def before_start(self) -> float:
        """启动前错峰等待，避免每天同一时刻登录。返回实际等待秒数。"""
        delay = self._h.startup_delay()
        if delay <= 0:
            return 0.0
        logger.info("启动错峰等待 %.1fs（打散整点登录特征）", delay)
        return delay if self._interruptible_sleep(delay) else 0.0

    def between_accounts(self) -> float:
        """多账号之间的停顿，避免 A 退出后秒切 B。"""
        gap = self._h.task_gap()
        if gap <= 0:
            return 0.0
        logger.info("账号切换间隔 %.1fs", gap)
        return gap if self._interruptible_sleep(gap) else 0.0

    def between_tasks(self) -> float:
        """任务之间的自然停顿，含小概率长停顿。"""
        gap = self._h.task_gap()
        self._last_checkpoint = time.monotonic()
        if gap <= 0:
            return 0.0
        return gap if self._interruptible_sleep(gap) else 0.0

    def checkpoint(self) -> bool:
        """长任务循环内周期性调用。

        Returns:
            True 表示继续运行；False 表示已插入强制休息或被停止。
        """
        cfg = self._h.config.session
        if not (self._h.config.enabled and cfg.enabled):
            return not self._stop.is_set()

        elapsed = (time.monotonic() - self._last_checkpoint) / 60.0
        if elapsed < cfg.max_continuous_minutes:
            return not self._stop.is_set()

        rest = self._h.rest_seconds()
        logger.info("连续运行 %.0f 分钟，插入休息 %.1f 分钟", elapsed, rest / 60.0)
        self._last_checkpoint = time.monotonic()
        return self._interruptible_sleep(rest)

    def reset_session(self) -> None:
        """开始新一轮会话时重置计时基准。"""
        self._last_checkpoint = time.monotonic()


# --------------------------------------------------------------------------- #
# 全局单例
# --------------------------------------------------------------------------- #

_PACER: Optional[SessionPacer] = None


def get_pacer() -> SessionPacer:
    global _PACER
    if _PACER is None:
        _PACER = SessionPacer()
    return _PACER


def install_pacer(config: Optional[HumanizeConfig] = None) -> SessionPacer:
    """在 install_humanizer 之后调用，确保共用同一个随机源与配置。"""
    global _PACER
    h = get_humanizer() or Humanizer(config)
    _PACER = SessionPacer(humanizer=h)
    return _PACER
