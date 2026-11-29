"""项目层补丁：输入时序微拟人化（安全版）。

目标
----
把服务端可见的「按键按住时长常数」打散成有界随机分布，避免所有操作
的 down_time 都是同一个数学常数。这是行为模型最容易抓的特征之一。

边界（重要）
------------
本补丁刻意**不碰**以下参数，因为它们属于任务逻辑，改动会破坏功能：
- after_sleep：连招/技能循环依赖它做精确等待，注入停顿会打断连招。
- sleep：战斗中的短 sleep 用于等动画/CD，抖动或插入长休息会导致团灭。
- 技能间隔、切人顺序、资源速率：都在任务逻辑层，补丁层无法安全改动。

因此本补丁是「低风险、有限收益」的时序打散，不是绕过保证。真正影响
判定的技能节奏类特征需要在任务层改造，且必然带来功能权衡。

开关
----
默认关闭。在 Basic Options 打开 `Enable Humanized Timing` 后生效；
关闭时所有包装函数只做透传，行为与框架原样一致。

实现约束：monkeypatch 框架 pip 包，保持源码（Cython 编译后无法绑定 self），
幂等安装，任何异常静默降级为框架原行为。
"""

from __future__ import annotations

import logging
import random
import time

logger = logging.getLogger(__name__)

CONFIG_NAME = 'Basic Options'
KEY_ENABLED = 'Enable Humanized Timing'

# down_time 安全区间：围绕框架原值（Task 层 0.02 / interaction 层 0.01）
# 保持「短按」语义，绝不接近长按阈值（项目里显式长按用 0.55~1.4s）。
DOWN_MIN = 0.008
DOWN_MODE = 0.015
DOWN_MAX = 0.025

# 拖拽轨迹的法向噪声上限（像素）
SWIPE_NOISE = 1.5

_INSTALLED = False
_ORIG_CLICK = None
_ORIG_SEND_KEY = None
_ORIG_SWIPE = None


def human_down_time() -> float:
    """短按持续时间：三角分布，集中在 15ms，范围 8~25ms。

    打散默认 0.01/0.02 的常数，同时保持短按语义，不会误触发长按。
    """
    return random.triangular(DOWN_MIN, DOWN_MAX, DOWN_MODE)


def _global_config(executor):
    """取全局配置：优先任务执行器，兜底框架全局单例（interaction 层用）。"""
    gc = getattr(executor, 'global_config', None) if executor is not None else None
    if gc is None:
        try:
            from Mon import og
            gc = getattr(og, 'global_config', None)
        except Exception:
            gc = None
    return gc


def _enabled(executor) -> bool:
    try:
        gc = _global_config(executor)
        cfg = gc.get_config(CONFIG_NAME) if gc is not None else None
        if not cfg:
            return False  # 配置不可读时一律关闭，避免未知环境下改变行为
        return bool(cfg.get(KEY_ENABLED, False))
    except Exception:
        return False


# ---- 补丁实现：显式签名，与框架一致，正确处理位置参数 --------------------

def _patched_click(self, x=-1, y=-1, move_back=False, name=None, interval=-1,
                   move=True, down_time=0.02, after_sleep=0, key='left',
                   hcenter=False, vcenter=False, *args, **kwargs):
    if _enabled(getattr(self, 'executor', None)):
        down_time = human_down_time()
    return _ORIG_CLICK(self, x, y, move_back, name, interval, move, down_time,
                       after_sleep, key, hcenter, vcenter, *args, **kwargs)


def _patched_send_key(self, key, down_time=0.02, interval=-1, after_sleep=0,
                      *args, **kwargs):
    if _enabled(getattr(self, 'executor', None)):
        down_time = human_down_time()
    return _ORIG_SEND_KEY(self, key, down_time, interval, after_sleep,
                          *args, **kwargs)


def _patched_swipe(self, x1, y1, x2, y2, duration=3, settle_time=0):
    """拖拽轨迹拟人化：缓入缓出 + 轻微法向噪声，不改变起终点与语义。"""
    if not _enabled(getattr(self, 'capture', None)):
        return _ORIG_SWIPE(self, x1, y1, x2, y2, duration, settle_time)

    steps = max(4, int(duration / 100))
    dx, dy = x2 - x1, y2 - y1
    length = max(1.0, (dx * dx + dy * dy) ** 0.5)
    nx, ny = -dy / length, dx / length

    self.move(x1, y1)
    time.sleep(random.uniform(0.06, 0.16))
    self.mouse_down(x1, y1)
    for i in range(steps):
        t = (i + 1) / steps
        eased = t * t * (3.0 - 2.0 * t)  # smoothstep
        noise = random.uniform(-SWIPE_NOISE, SWIPE_NOISE) if 0 < i < steps - 1 else 0.0
        self.move(x1 + int(dx * eased + nx * noise),
                  y1 + int(dy * eased + ny * noise), down_btn=1)
        time.sleep(random.uniform(0.008, 0.032))
    self.mouse_up()
    if settle_time:
        time.sleep(settle_time)


def install() -> bool:
    """安装补丁，幂等。返回 True 表示本次实际安装。"""
    global _INSTALLED, _ORIG_CLICK, _ORIG_SEND_KEY, _ORIG_SWIPE
    if _INSTALLED:
        return False
    try:
        from Mon.task.task import BaseTask
        _ORIG_CLICK = BaseTask.click
        _ORIG_SEND_KEY = BaseTask.send_key
        BaseTask.click = _patched_click
        BaseTask.send_key = _patched_send_key
    except Exception as exc:
        logger.warning('humanize task patch skipped: %s', exc)

    try:
        from Mon.device.interaction_methods.post_message import PostMessageInteraction
        _ORIG_SWIPE = PostMessageInteraction.swipe
        PostMessageInteraction.swipe = _patched_swipe
    except Exception as exc:
        logger.warning('humanize swipe patch skipped: %s', exc)

    _INSTALLED = True
    return True
