"""项目层补丁：给点击坐标加极小范围抖动，提升按钮命中率。

背景：部分按钮存在 hover 态或像素级边缘，固定坐标连点时偶发失效。
这里在 app 侧 monkeypatch ``Task.click``，在调用原方法前对绝对坐标加
一个小范围随机偏移，抖动的中心仍是原坐标（不引入系统性偏移）。

框架是 pip 包不随本项目打包，因此不改框架源码；本模块须保持源码
（Cython 编译后函数无法绑定 self），已加入 setup.py 与 workflow 白名单。

所有点击（绝对坐标 / click_relative 换算 / click_box 框内点）最终都汇聚到
Task.click(x, y)，因此只需 patch 这一处。相对坐标在 click_relative 里已换算
成绝对像素后才进 click，不会二次误加比例偏移。
"""

import logging
import random

logger = logging.getLogger(__name__)

_INSTALLED = False
_ORIGINAL_CLICK = None

# 配置项（并入 Basic Options）
KEY_ENABLED = 'Enable Click Jitter'
KEY_RADIUS = 'Click Jitter Radius (px)'
CONFIG_NAME = 'Basic Options'

# 配置缺失/异常时的兜底：默认关闭，绝不因 patch 本身改变既有点击行为
_FALLBACK = {
    KEY_ENABLED: True,
    KEY_RADIUS: 2,
}
_MAX_RADIUS = 8  # 上限保护：防止误配成大偏移导致点歪按钮


def _jitter_radius(executor):
    """返回本次点击的抖动半径（px）；0 表示不抖动。配置异常一律返回 0。"""
    try:
        gc = getattr(executor, 'global_config', None)
        cfg = gc.get_config(CONFIG_NAME) if gc is not None else None
        if not cfg:
            return 0
        if not cfg.get(KEY_ENABLED, False):
            return 0
        radius = int(cfg.get(KEY_RADIUS, _FALLBACK[KEY_RADIUS]))
    except Exception:
        return 0
    return max(0, min(_MAX_RADIUS, radius))


def _jitter_coords(executor, x, y):
    """Apply bounded coordinate jitter only to valid non-negative pixel coordinates.

    Negative sentinels (such as ``(-1, -1)`` for in-place click) and relative
    ``(0, 1)`` fractions are left untouched; jittered pixels are clamped to
    ``>= 0`` so a click near ``(0, 0)`` never turns into the ``-1`` sentinel.
    """
    radius = _jitter_radius(executor)
    if (radius
            and isinstance(x, (int, float)) and not isinstance(x, bool)
            and isinstance(y, (int, float)) and not isinstance(y, bool)
            and x >= 0 and y >= 0
            and not (0 < x < 1 or 0 < y < 1)):
        x = max(0, int(round(x + random.uniform(-radius, radius))))
        y = max(0, int(round(y + random.uniform(-radius, radius))))
    return x, y


def _click_hook(op, x, y, down_time):
    x, y = _jitter_coords(getattr(op, 'executor', None), x, y)
    return x, y, down_time


def _patched_click(self, x=-1, y=-1, *args, **kwargs):
    x, y = _jitter_coords(getattr(self, 'executor', None), x, y)
    return _ORIGINAL_CLICK(self, x, y, *args, **kwargs)


def install():
    """安装点击抖动扩展，幂等。优先注册 Mon.hooks，旧框架自动回退补丁。"""
    global _INSTALLED, _ORIGINAL_CLICK
    if _INSTALLED:
        return False
    try:
        from Mon.hooks import hooks
        hooks.register_click_transform(_click_hook, name='monster_ww.click_jitter', order=10)
        _INSTALLED = True
        return True
    except ImportError:
        pass
    except Exception as exc:
        logger.warning('click jitter Mon.hooks registration failed, falling back: %s', exc)
    try:
        from Mon.task.task import BaseTask
        _ORIGINAL_CLICK = BaseTask.click
        BaseTask.click = _patched_click
        _INSTALLED = True
        return True
    except Exception as exc:
        logger.warning('click jitter patch skipped: %s', exc)
        return False
