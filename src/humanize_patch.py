"""项目层补丁：输入时序微拟人化（安全版）。

目标
----
把服务端可见的「按键按住时长常数」「活动等待常数」打散成有界随机分布，
避免所有操作的 down_time / after_sleep 都是同一个数学常数。

边界（重要）
------------
战斗任务刻意**不碰**以下参数，因为它们属于任务逻辑，改动会破坏连招：
- after_sleep / sleep：战斗循环依赖精确等待。
- 技能间隔、切人顺序、资源速率：都在任务逻辑层，补丁层无法安全改动。

版本活动任务（梦幻游园 / 未名之梦 / 拉海洛方块）走独立白名单，只对这三类
实例做「单向延长」抖动：等待只变长不变短，绝不导致点空或拖拽超时。
拉海洛方块使用 PynputInteraction 真实键鼠，不走 BaseTask.click，需单独包装
其 send_key / swipe（由任务实例上的 _activity_humanize 标记决定是否生效）。

开关
----
默认关闭。在 Basic Options 打开 `Enable Humanized Timing` 后生效；
关闭时所有包装函数只做透传，行为与框架原样一致。

实现约束：monkeypatch 框架 pip 包，保持源码（Cython 编译后无法绑定 self），
幂等安装，任何异常静默降级为框架原行为。
"""

from __future__ import annotations

import logging
import math
import random
import threading
import time

logger = logging.getLogger(__name__)

CONFIG_NAME = 'Basic Options'
KEY_ENABLED = 'Enable Humanized Timing'
KEY_PRESS_ENABLED = 'Enable Custom Key Press Duration'
KEY_PRESS_DURATION_MS = 'Base Key Press Duration (ms)'
KEY_PRESS_JITTER_MS = 'Key Press Duration Jitter (ms)'
KEY_PRESS_DEFAULT_MS = 50
KEY_PRESS_MIN_MS = 10
KEY_PRESS_MAX_MS = 150
KEY_PRESS_DEFAULT_JITTER_MS = 10
KEY_PRESS_MAX_JITTER_MS = 50

# down_time 安全区间：围绕框架原值（Task 层 0.02 / interaction 层 0.01）
# 保持「短按」语义，绝不接近长按阈值（项目里显式长按用 0.55~1.4s）。
DOWN_MIN = 0.008
DOWN_MODE = 0.015
DOWN_MAX = 0.025

# 拖拽轨迹的法向噪声上限（像素）
SWIPE_NOISE = 1.5

# 活动等待抖动：只延长不缩短，保证动画/拖拽等待不会不够
ACTIVITY_WAIT_MAX_GAIN = 1.18
# 真实按键（Pynput）短按抖动区间，围绕拉海洛方块的 0.08s
PYNPUT_DOWN_MIN = 0.065
PYNPUT_DOWN_MAX = 0.115
# 微停顿：每 22~48 次点击后插入一次 0.45~1.35s 的人类式停顿
MICRO_BREAK_MIN = 0.45
MICRO_BREAK_MAX = 1.35

# 只对这三类活动实例启用活动层抖动（用类名避免循环 import）
ACTIVITY_TASK_TYPES = frozenset({'GardenTask', 'GalGameTask', 'RahaiBlocksTask'})

_INSTALLED = False
_ORIG_CLICK = None
_ORIG_SEND_KEY = None
_ORIG_SWIPE = None
_ORIG_SLEEP = None
_ORIG_PYNPUT_SEND_KEY = None
_ORIG_PYNPUT_SWIPE = None
_MICRO_COUNT = 0
_MICRO_NEXT = 26
_MICRO_LOCK = threading.Lock()
# 仅对短按默认时长（<= 0.05s）做随机抖动，显式长按/蓄力（如 0.55~1.4s）绝不截断
SHORT_PRESS_THRESHOLD = 0.05
PYNPUT_SHORT_PRESS_THRESHOLD = 0.12
UI_CLICK_DEFAULT = 0.2
UI_CLICK_MIN = 0.165
UI_CLICK_MAX = 0.235


def human_down_time() -> float:
    """短按持续时间：三角分布，集中在 15ms，范围 8~25ms。"""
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


def _is_activity(self) -> bool:
    return type(self).__name__ in ACTIVITY_TASK_TYPES


def _activity_wait(timeout: float) -> float:
    """活动等待只延长不缩短：打散常数但保证动画/拖拽等待充足。"""
    return timeout * random.uniform(1.0, ACTIVITY_WAIT_MAX_GAIN)


def _maybe_micro_break(self) -> None:
    """活动点击后的人类式微停顿；用原始 sleep 避免递归进入补丁，绝不吞掉停止信号。"""
    global _MICRO_COUNT, _MICRO_NEXT
    if not _is_activity(self):
        return
    sleep_fn = _ORIG_SLEEP if _ORIG_SLEEP is not None else getattr(type(self), 'sleep', None)
    if sleep_fn is None:
        return
    with _MICRO_LOCK:
        _MICRO_COUNT += 1
        if _MICRO_COUNT < _MICRO_NEXT:
            return
        _MICRO_COUNT = 0
        _MICRO_NEXT = random.randint(22, 48)
    try:
        sleep_fn(self, random.uniform(MICRO_BREAK_MIN, MICRO_BREAK_MAX))
    except Exception as exc:
        if type(exc).__name__ in ('TaskDisabledException', 'FinishedException'):
            raise
        logger.debug('micro break sleep failed: %s', exc)


def _clamp_int(raw, default, minimum, maximum):
    if isinstance(raw, bool):
        val = default
    else:
        try:
            val = int(round(float(raw)))
        except (TypeError, ValueError):
            val = default
    return max(minimum, min(maximum, val))


def _custom_key_press_params(executor) -> tuple[float, float] | None:
    """读取自定义基础按键按压时长与波动范围（秒）；未启用或不可读返回 None。"""
    try:
        gc = _global_config(executor)
        cfg = gc.get_config(CONFIG_NAME) if gc is not None else None
        if not cfg or not cfg.get(KEY_PRESS_ENABLED, False):
            return None
        base_ms = _clamp_int(
            cfg.get(KEY_PRESS_DURATION_MS, KEY_PRESS_DEFAULT_MS),
            KEY_PRESS_DEFAULT_MS,
            KEY_PRESS_MIN_MS,
            KEY_PRESS_MAX_MS,
        )
        jitter_ms = _clamp_int(
            cfg.get(KEY_PRESS_JITTER_MS, KEY_PRESS_DEFAULT_JITTER_MS),
            KEY_PRESS_DEFAULT_JITTER_MS,
            0,
            KEY_PRESS_MAX_JITTER_MS,
        )
        return base_ms / 1000.0, jitter_ms / 1000.0
    except Exception:
        return None


def _custom_key_down_time(executor) -> float | None:
    """读取自定义基础按键按压时长（秒）；未启用或不可读返回 None。"""
    params = _custom_key_press_params(executor)
    return params[0] if params is not None else None


def _resolve_key_down_time(down_time, executor, *, threshold=SHORT_PRESS_THRESHOLD):
    """按开关解析短按按键时长，保留显式长按/蓄力时长。"""
    if not isinstance(down_time, (int, float)) or isinstance(down_time, bool) or down_time > threshold:
        return down_time
    params = _custom_key_press_params(executor)
    humanized = _enabled(executor)
    if params is not None:
        base, jitter = params
        if jitter > 0:
            low = max(DOWN_MIN, base - jitter)
            high = min(0.2, base + jitter)
            if low >= high:
                return base
            mode = min(high, max(low, base))
            return random.triangular(low, high, mode)
        if humanized:
            low = max(DOWN_MIN, base * 0.8)
            high = min(0.2, base * 1.2)
            if low >= high:
                return base
            return random.triangular(low, high, base)
        return base
    if humanized:
        return human_down_time()
    return down_time


def _humanize_down_time(down_time, *, threshold=SHORT_PRESS_THRESHOLD):
    """仅当 down_time 为短按默认值时随机化，保留显式长按/蓄力时长。"""
    if isinstance(down_time, (int, float)) and not isinstance(down_time, bool) and down_time <= threshold:
        return human_down_time()
    return down_time


def _humanize_click_down_time(down_time, *, threshold=SHORT_PRESS_THRESHOLD):
    """点击按压时长拟人化：短按走 8~25ms，UI 默认 200ms 围绕 0.2s 小幅波动，保留显式长按。"""
    if not isinstance(down_time, (int, float)) or isinstance(down_time, bool):
        return down_time
    if down_time <= threshold:
        return human_down_time()
    if abs(down_time - UI_CLICK_DEFAULT) < 1e-6:
        return random.triangular(UI_CLICK_MIN, UI_CLICK_MAX, UI_CLICK_DEFAULT)
    return down_time


def _click_hook(op, x, y, down_time):
    if _enabled(getattr(op, 'executor', None)):
        down_time = _humanize_click_down_time(down_time)
    return x, y, down_time


def _key_hook(op, key, down_time):
    down_time = _resolve_key_down_time(down_time, getattr(op, 'executor', None))
    return key, down_time


# ---- 补丁实现：显式签名，与框架一致，正确处理位置参数 --------------------

def _patched_post_click(self, *args, **kwargs):
    """Mon.hooks 模式下在点击完成后触发微停顿，避免点击前阻塞限时交互。"""
    result = _ORIG_CLICK(self, *args, **kwargs)
    if _enabled(getattr(self, 'executor', None)):
        _maybe_micro_break(self)
    return result

def _patched_click(self, x=-1, y=-1, move_back=False, name=None, interval=-1,
                   move=True, down_time=0.02, after_sleep=0, key='left',
                   hcenter=False, vcenter=False, *args, **kwargs):
    enabled = _enabled(getattr(self, 'executor', None))
    if enabled:
        down_time = _humanize_click_down_time(down_time)
    result = _ORIG_CLICK(self, x, y, move_back, name, interval, move, down_time,
                         after_sleep, key, hcenter, vcenter, *args, **kwargs)
    if enabled:
        _maybe_micro_break(self)
    return result


def _patched_send_key(self, key, down_time=0.02, interval=-1, after_sleep=0,
                      *args, **kwargs):
    down_time = _resolve_key_down_time(down_time, getattr(self, 'executor', None))
    return _ORIG_SEND_KEY(self, key, down_time, interval, after_sleep,
                          *args, **kwargs)


def _patched_sleep(self, timeout):
    """活动任务的等待常数单向延长；战斗任务完全透传。"""
    if _is_activity(self) and _enabled(getattr(self, 'executor', None)) \
            and isinstance(timeout, (int, float)) and timeout > 0:
        timeout = _activity_wait(timeout)
    return _ORIG_SLEEP(self, timeout)


def _patched_swipe(self, x1, y1, x2, y2, duration=3, settle_time=0):
    """PostMessage 拖拽轨迹拟人化：保留原 perform_drag 时序（悬停->按下HOLD->移动->end_hover->按住settle->松手）。"""
    if not _enabled(getattr(self, 'capture', None)):
        return _ORIG_SWIPE(self, x1, y1, x2, y2, duration, settle_time)

    # duration 兼容秒或毫秒传入（<= 30 视为秒，否则毫秒）
    duration_sec = float(duration) if duration <= 30 else float(duration) / 1000.0
    settle_sec = float(settle_time or 0)
    try:
        from Mon.device.interaction_methods.drag import HOLD, HOVER, STEP, drag_path, end_hover
        points = drag_path(x1, y1, x2, y2, duration_sec)
        hover_end_points = end_hover(x2, y2)
        hover_sec, hold_sec, step_sec = HOVER, HOLD, STEP
    except Exception:
        steps = max(4, min(60, int(duration_sec / 0.01)))
        points = [
            (round(x1 + (x2 - x1) * ((i / steps) ** 2 * (3 - 2 * (i / steps)))),
             round(y1 + (y2 - y1) * ((i / steps) ** 2 * (3 - 2 * (i / steps)))))
            for i in range(1, steps + 1)
        ]
        hover_end_points = [(round(x2), round(y2))]
        hover_sec, hold_sec, step_sec = 0.05, 0.1, 0.01

    dx, dy = x2 - x1, y2 - y1
    length = max(1.0, (dx * dx + dy * dy) ** 0.5)
    nx, ny = -dy / length, dx / length
    rx1, ry1, rx2, ry2 = round(x1), round(y1), round(x2), round(y2)

    self.move(rx1, ry1)
    time.sleep(hover_sec * random.uniform(0.85, 1.35))
    self.mouse_down(rx1, ry1)
    try:
        time.sleep(hold_sec * random.uniform(0.9, 1.15))
        total = len(points)
        for idx, (px, py) in enumerate(points):
            if 0 < idx < total - 1:
                noise = random.uniform(-SWIPE_NOISE, SWIPE_NOISE)
                px = round(px + nx * noise)
                py = round(py + ny * noise)
            self.move(px, py, down_btn=1)
            time.sleep(step_sec * random.uniform(0.85, 1.15))
        for px, py in hover_end_points:
            self.move(px, py, down_btn=1)
            time.sleep(0.03)
        if settle_sec > 0:
            n = max(1, math.ceil(settle_sec / 0.1))
            for _ in range(n):
                time.sleep(settle_sec / n)
                self.move(rx2, ry2, down_btn=1)
    finally:
        self.mouse_up()


def _pynput_enabled(self) -> bool:
    """仅对打标记的拉海洛方块 interaction 生效，不影响其他 pynput 调用方。"""
    return getattr(self, '_activity_humanize', False) and _enabled(None)


def _patched_pynput_send_key(self, key, down_time=0.01):
    if (_pynput_enabled(self)
            and isinstance(down_time, (int, float)) and not isinstance(down_time, bool)
            and down_time <= PYNPUT_SHORT_PRESS_THRESHOLD):
        down_time = random.uniform(PYNPUT_DOWN_MIN, PYNPUT_DOWN_MAX)
    return _ORIG_PYNPUT_SEND_KEY(self, key, down_time)


def _patched_pynput_swipe(self, x1, y1, x2, y2, duration, settle_time=0):
    if _pynput_enabled(self):
        duration = duration * random.uniform(1.0, 1.14)  # 只放慢，不加快
        if settle_time:
            settle_time = _activity_wait(settle_time)
    return _ORIG_PYNPUT_SWIPE(self, x1, y1, x2, y2, duration, settle_time)


def install() -> bool:
    """安装补丁，幂等。优先通过 Mon.hooks 注册输入变换，旧框架自动回退。"""
    global _INSTALLED, _ORIG_CLICK, _ORIG_SEND_KEY, _ORIG_SWIPE, _ORIG_SLEEP
    global _ORIG_PYNPUT_SEND_KEY, _ORIG_PYNPUT_SWIPE
    if _INSTALLED:
        return False

    used_hooks = False
    try:
        from Mon.hooks import hooks
        hooks.register_click_transform(_click_hook, name='monster_ww.humanize.click', order=20)
        hooks.register_key_transform(_key_hook, name='monster_ww.humanize.key', order=20)
        used_hooks = True
    except ImportError:
        pass
    except Exception as exc:
        logger.warning('humanize Mon.hooks registration failed, falling back: %s', exc)

    try:
        from Mon.task.task import BaseTask
        _ORIG_SLEEP = BaseTask.sleep
        BaseTask.sleep = _patched_sleep
        _ORIG_CLICK = BaseTask.click
        if used_hooks:
            BaseTask.click = _patched_post_click
        else:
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

    try:
        from Mon.device.interaction_methods.pynput import PynputInteraction
        _ORIG_PYNPUT_SEND_KEY = PynputInteraction.send_key
        _ORIG_PYNPUT_SWIPE = PynputInteraction.swipe
        PynputInteraction.send_key = _patched_pynput_send_key
        PynputInteraction.swipe = _patched_pynput_swipe
    except Exception as exc:
        logger.warning('humanize pynput patch skipped: %s', exc)

    _INSTALLED = True
    return True
