"""行为拟人化层 (behavioral humanizer).

问题背景
--------
ok-ww 通过图像识别 + Windows 输入模拟驱动游戏，无内存读写、无文件修改，
因此反作弊的检测面集中在「输入行为特征」：

* 固定的 ``after_sleep``（1.0 / 0.5 / 0.2 秒）——方差为零的操作间隔是机器铁证；
* 精确的 ``click_relative(0.94, 0.33)``——每次落在同一像素，真人做不到；
* 后台 ``PostMessage`` 模式——光标瞬移、无移动轨迹、无鼠标悬停停留；
* 整点启动、不间断执行、任务间零停顿——运营侧的时间规律同样可被聚类。

本模块在输入汇聚点 ``BaseWWTask.click`` / ``send_key`` 上做一次性包装，
把上述确定性数值替换为符合人类统计特征的分布，从而打散可聚类的指纹。

设计约束
--------
1. 不修改任何业务任务文件，避免几百处调用点散装改动；
2. 幂等安装，重复调用不会嵌套包装；
3. 全部增强可通过 ``HumanizeConfig.enabled`` 和各分组开关关闭；
4. 只依赖标准库，可脱离 ok 框架独立导入与自测。

用法
----
    from src.anti.humanize import install_humanizer, HumanizeConfig

    install_humanizer(HumanizeConfig.from_dict(app_config.get("Humanize", {})))

建议在 main.py 创建 executor / 完成全局配置加载之后、任务启动之前调用一次。

自测
----
    python src/anti/humanize.py
    打印各分布的采样统计，确认均值/方差/边界符合预期。
"""

from __future__ import annotations

import ctypes
import math
import os
import random
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Sequence, Tuple


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #

@dataclass
class DelayConfig:
    """操作延时拟人化。作用于 ``after_sleep``。"""

    enabled: bool = True
    jitter_ratio: float = 0.35        # 相对抖动：base * U(1-r, 1+r)
    reaction_min_ms: int = 55         # 附加的人类反应时间下界
    reaction_max_ms: int = 260        # 上界
    lognorm_sigma: float = 0.22       # 反应时间对数正态形状参数
    micro_pause_prob: float = 0.07    # 偶发「走神」概率
    micro_pause_min_ms: int = 280
    micro_pause_max_ms: int = 900
    max_total_seconds: float = 12.0   # 单次延时的硬上限，防止失控


@dataclass
class CoordinateConfig:
    """点击坐标拟人化。抖动半径必须落在按钮容差内，否则会点空。"""

    enabled: bool = True
    sigma_px: float = 2.2             # 高斯抖动标准差
    max_px: int = 6                   # 硬截断
    center_click_jitter: bool = False # 屏幕中心点击（x=y=-1）是否也抖动


@dataclass
class KeyConfig:
    """按键与鼠标按下时长拟人化。"""

    enabled: bool = True
    down_time_jitter: float = 0.45    # down_time 相对抖动
    min_down_time: float = 0.025
    max_down_time: float = 0.30
    extra_key_hold_ms: int = 18       # 按键按住时长的随机补偿上界


@dataclass
class TrajectoryConfig:
    """鼠标移动轨迹拟人化。仅对前台真实输入有效；后台 PostMessage 收不到移动。"""

    enabled: bool = False             # 默认关闭，前台模式再开
    steps: int = 7
    step_min_ms: int = 6
    step_max_ms: int = 20
    curve_bias_px: int = 14           # 贝塞尔控制点偏移，制造弧线而非直线
    overshoot_px: int = 5             # 终点过冲回拉像素
    overshoot_prob: float = 0.35


@dataclass
class SessionConfig:
    """会话级节奏。打破整点启动 / 连续运行 / 零间隔的运营侧规律。"""

    enabled: bool = True
    startup_jitter_min_s: int = 15
    startup_jitter_max_s: int = 180
    task_gap_min_s: float = 0.4
    task_gap_max_s: float = 2.2
    long_break_prob: float = 0.04
    long_break_min_s: float = 4.0
    long_break_max_s: float = 15.0
    max_continuous_minutes: int = 55  # 超过则强制长休息
    rest_minutes: Tuple[int, int] = (3, 9)


@dataclass
class HumanizeConfig:
    enabled: bool = True
    delay: DelayConfig = field(default_factory=DelayConfig)
    coordinate: CoordinateConfig = field(default_factory=CoordinateConfig)
    key: KeyConfig = field(default_factory=KeyConfig)
    trajectory: TrajectoryConfig = field(default_factory=TrajectoryConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    seed: Optional[int] = None        # 仅用于可复现自测；None 表示每次进程启动随机

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "HumanizeConfig":
        """从普通配置字典构造，缺字段用默认值填充。未知字段忽略。"""
        data = data or {}

        def sub(name: str, typ: Callable[..., Any]) -> Any:
            raw = data.get(name, {})
            if not isinstance(raw, dict):
                raw = {}
            allowed = {f for f in typ.__dataclass_fields__}  # type: ignore[attr-defined]
            return typ(**{k: v for k, v in raw.items() if k in allowed})

        return cls(
            enabled=bool(data.get("enabled", True)),
            delay=sub("delay", DelayConfig),
            coordinate=sub("coordinate", CoordinateConfig),
            key=sub("key", KeyConfig),
            trajectory=sub("trajectory", TrajectoryConfig),
            session=sub("session", SessionConfig),
            seed=data.get("seed"),
        )


# --------------------------------------------------------------------------- #
# 核心拟人化器
# --------------------------------------------------------------------------- #

class Humanizer:
    """生成拟人化的延时 / 坐标 / 时长 / 轨迹。独立于 ok 框架，便于单测。"""

    def __init__(self, config: Optional[HumanizeConfig] = None) -> None:
        self.config = config or HumanizeConfig()
        seed = self.config.seed
        self._rng = random.Random(seed if seed is not None else int.from_bytes(os.urandom(8), "big"))
        self._last_click_at = 0.0
        self._session_start = time.monotonic()

    # ---------------------------- 延时 ---------------------------- #

    def delay(self, base_seconds: float) -> float:
        """把固定 after_sleep 变成带抖动 + 反应时间 + 偶发走神的间隔。"""
        cfg = self.config.delay
        if not (self.config.enabled and cfg.enabled):
            return max(0.0, float(base_seconds))
        try:
            base = max(0.0, float(base_seconds))
        except (TypeError, ValueError):
            base = 0.0

        ratio = max(0.0, cfg.jitter_ratio)
        value = base * self._rng.uniform(1.0 - ratio, 1.0 + ratio)

        lo = max(0, cfg.reaction_min_ms)
        hi = max(lo, cfg.reaction_max_ms)
        # 对数正态右偏，贴近真人反应时间的长尾分布
        mid = (lo + hi) / 2.0
        reaction = self._rng.lognormvariate(math.log(max(mid, 1.0)), cfg.lognorm_sigma) / 1000.0
        reaction = min(max(reaction, lo / 1000.0), hi / 1000.0)
        value += reaction

        if self._rng.random() < cfg.micro_pause_prob:
            value += self._rng.uniform(cfg.micro_pause_min_ms, cfg.micro_pause_max_ms) / 1000.0

        return round(min(value, cfg.max_total_seconds), 3)

    # ---------------------------- 坐标 ---------------------------- #

    def coordinate(self, x: float, y: float, is_center: bool = False) -> Tuple[int, int]:
        """在目标点附近做高斯抖动，半径受按钮容差约束。"""
        cfg = self.config.coordinate
        if not (self.config.enabled and cfg.enabled):
            return int(round(x)), int(round(y))
        if is_center and not cfg.center_click_jitter:
            return int(round(x)), int(round(y))

        cap = max(0, cfg.max_px)
        dx = self._clamp_gauss(cfg.sigma_px, cap)
        dy = self._clamp_gauss(cfg.sigma_px, cap)
        return int(round(x + dx)), int(round(y + dy))

    def _clamp_gauss(self, sigma: float, cap: float) -> float:
        if cap <= 0 or sigma <= 0:
            return 0.0
        for _ in range(8):  # 重采样而非硬截断，避免边界堆积
            v = self._rng.gauss(0.0, sigma)
            if abs(v) <= cap:
                return v
        return self._rng.uniform(-cap, cap)

    # ---------------------------- 时长 ---------------------------- #

    def down_time(self, original: float) -> float:
        cfg = self.config.key
        if not (self.config.enabled and cfg.enabled):
            return original
        try:
            base = float(original)
        except (TypeError, ValueError):
            base = 0.01
        ratio = max(0.0, cfg.down_time_jitter)
        value = base * self._rng.uniform(1.0 - ratio, 1.0 + ratio)
        value += self._rng.uniform(0.0, cfg.extra_key_hold_ms) / 1000.0
        return round(min(max(value, cfg.min_down_time), cfg.max_down_time), 3)

    def key_hold(self, seconds: Optional[float]) -> Optional[float]:
        cfg = self.config.key
        if seconds is None or not (self.config.enabled and cfg.enabled):
            return seconds
        return self.down_time(seconds)

    # ---------------------------- 轨迹 ---------------------------- #

    def trajectory(self, x0: int, y0: int, x1: int, y1: int, setter: Callable[[int, int], None]) -> None:
        """沿二次贝塞尔曲线分步移动光标，末尾带过冲回拉。

        仅用于前台真实输入；后台 PostMessage 模式不会调用本方法，
        因为游戏从消息队列取点击，感知不到物理光标移动。
        """
        cfg = self.config.trajectory
        if not (self.config.enabled and cfg.enabled):
            return
        steps = max(2, cfg.steps)
        bias = cfg.curve_bias_px
        cx = (x0 + x1) / 2.0 + self._rng.uniform(-bias, bias)
        cy = (y0 + y1) / 2.0 + self._rng.uniform(-bias, bias)

        for i in range(1, steps + 1):
            t = i / steps
            inv = 1.0 - t
            px = inv * inv * x0 + 2 * inv * t * cx + t * t * x1
            py = inv * inv * y0 + 2 * inv * t * cy + t * t * y1
            setter(int(round(px)), int(round(py)))
            time.sleep(self._rng.uniform(cfg.step_min_ms, cfg.step_max_ms) / 1000.0)

        if self._rng.random() < cfg.overshoot_prob and cfg.overshoot_px > 0:
            ox = int(round(x1 + self._rng.uniform(-cfg.overshoot_px, cfg.overshoot_px)))
            oy = int(round(y1 + self._rng.uniform(-cfg.overshoot_px, cfg.overshoot_px)))
            setter(ox, oy)
            time.sleep(self._rng.uniform(cfg.step_min_ms, cfg.step_max_ms) / 1000.0)
            setter(x1, y1)

    # ---------------------------- 会话 ---------------------------- #

    def startup_delay(self) -> float:
        cfg = self.config.session
        if not (self.config.enabled and cfg.enabled):
            return 0.0
        return self._rng.uniform(cfg.startup_jitter_min_s, cfg.startup_jitter_max_s)

    def task_gap(self) -> float:
        cfg = self.config.session
        if not (self.config.enabled and cfg.enabled):
            return 0.0
        gap = self._rng.uniform(cfg.task_gap_min_s, cfg.task_gap_max_s)
        if self._rng.random() < cfg.long_break_prob:
            gap += self._rng.uniform(cfg.long_break_min_s, cfg.long_break_max_s)
        return round(gap, 3)

    def need_rest(self) -> bool:
        cfg = self.config.session
        if not (self.config.enabled and cfg.enabled):
            return False
        return (time.monotonic() - self._session_start) / 60.0 >= cfg.max_continuous_minutes

    def rest_seconds(self) -> float:
        cfg = self.config.session
        if not (self.config.enabled and cfg.enabled):
            return 0.0
        return self._rng.uniform(*cfg.rest_minutes) * 60.0


# --------------------------------------------------------------------------- #
# 安装到 ok-ww 输入链路
# --------------------------------------------------------------------------- #

_INSTALL_FLAG = "_humanizer_installed"
_GLOBAL: Optional[Humanizer] = None


def get_humanizer() -> Optional[Humanizer]:
    """返回全局拟人化器实例（供任务代码在需要时手动取用）。"""
    return _GLOBAL


def _cursor_setter(x: int, y: int) -> None:
    """Windows 光标设置回调。非 Windows 或失败时静默降级为无操作。"""
    try:
        ctypes.windll.user32.SetCursorPos(x, y)  # type: ignore[attr-defined]
    except Exception:
        pass


def _cursor_pos() -> Tuple[int, int]:
    try:
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        p = POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(p))  # type: ignore[attr-defined]
        return int(p.x), int(p.y)
    except Exception:
        return 0, 0


def install_humanizer(config: Optional[HumanizeConfig] = None,
                      task_cls: Optional[type] = None) -> Humanizer:
    """在输入汇聚点安装拟人化包装。幂等，可重复调用。

    Args:
        config: 拟人化配置；None 使用默认配置。
        task_cls: 目标任务类；None 时自动导入 ``BaseWWTask``。
                  显式传入便于在测试中注入替身类。

    Returns:
        全局 Humanizer 实例。
    """
    global _GLOBAL

    if task_cls is None:
        from src.task.BaseWWTask import BaseWWTask  # 延迟导入，解耦框架启动顺序
        task_cls = BaseWWTask

    if getattr(task_cls, _INSTALL_FLAG, False) and _GLOBAL is not None:
        return _GLOBAL

    humanizer = Humanizer(config)
    original_click = task_cls.click
    original_send_key = getattr(task_cls, "send_key", None)

    def wrapped_click(self: Any, x: float = -1, y: float = -1, *args: Any, **kwargs: Any) -> Any:
        if not humanizer.config.enabled:
            return original_click(self, x, y, *args, **kwargs)

        is_center = (x == -1 and y == -1)
        nx, ny = humanizer.coordinate(x, y, is_center=is_center)

        if "after_sleep" in kwargs:
            kwargs["after_sleep"] = humanizer.delay(kwargs["after_sleep"])
        elif args and len(args) >= 6:
            # BaseWWTask.click 的位置参数顺序：move_back, name, interval, move, down_time, after_sleep
            pass  # 调用方几乎总用关键字，位置参数保持原样透传

        if "down_time" in kwargs:
            kwargs["down_time"] = humanizer.down_time(kwargs["down_time"])

        # 轨迹只在显式请求移动时生成，避免干扰后台毫秒级点击
        if humanizer.config.trajectory.enabled and kwargs.get("move"):
            sx, sy = _cursor_pos()
            humanizer.trajectory(sx, sy, nx, ny, _cursor_setter)

        return original_click(self, nx, ny, *args, **kwargs)

    def wrapped_send_key(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not humanizer.config.enabled or original_send_key is None:
            if original_send_key is None:
                raise AttributeError("目标任务类没有 send_key 方法，无法安装按键拟人化")
            return original_send_key(self, *args, **kwargs)

        if "after_sleep" in kwargs:
            kwargs["after_sleep"] = humanizer.delay(kwargs["after_sleep"])
        for hold_key in ("duration", "hold", "press_time"):
            if hold_key in kwargs:
                kwargs[hold_key] = humanizer.key_hold(kwargs[hold_key])
        return original_send_key(self, *args, **kwargs)

    task_cls.click = wrapped_click                      # type: ignore[assignment]
    if original_send_key is not None:
        task_cls.send_key = wrapped_send_key            # type: ignore[assignment]
    setattr(task_cls, "_humanizer_orig_click", original_click)
    setattr(task_cls, _INSTALL_FLAG, True)

    _GLOBAL = humanizer
    return humanizer


def uninstall_humanizer(task_cls: Optional[type] = None) -> None:
    """卸载包装，恢复原始方法。主要用于测试与回滚。"""
    global _GLOBAL
    if task_cls is None:
        from src.task.BaseWWTask import BaseWWTask
        task_cls = BaseWWTask
    original = getattr(task_cls, "_humanizer_orig_click", None)
    if original is not None:
        task_cls.click = original                       # type: ignore[assignment]
        delattr(task_cls, "_humanizer_orig_click")
    delattr(task_cls, _INSTALL_FLAG) if getattr(task_cls, _INSTALL_FLAG, False) else None
    _GLOBAL = None


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #

def _self_test() -> None:
    cfg = HumanizeConfig(
        seed=20261217,
        trajectory=TrajectoryConfig(enabled=True),
    )
    h = Humanizer(cfg)

    delays = [h.delay(1.0) for _ in range(2000)]
    assert min(delays) > 0.5, min(delays)
    assert max(delays) <= cfg.delay.max_total_seconds, max(delays)
    assert statistics.pstdev(delays) > 0.05, "延时方差过小，仍是机器特征"

    xs = [h.coordinate(1000, 500) for _ in range(2000)]
    dx = [p[0] - 1000 for p in xs]
    dy = [p[1] - 500 for p in xs]
    assert max(abs(v) for v in dx) <= cfg.coordinate.max_px
    assert max(abs(v) for v in dy) <= cfg.coordinate.max_px
    assert statistics.pstdev(dx) > 0.5, "坐标方差过小"

    downs = [h.down_time(0.2) for _ in range(2000)]
    assert all(cfg.key.min_down_time <= d <= cfg.key.max_down_time for d in downs)

    # 幂等安装测试：用替身类验证不会嵌套包装
    class FakeTask:
        def click(self, x=-1, y=-1, **kwargs):
            return (x, y, kwargs.get("after_sleep"), kwargs.get("down_time"))
        def send_key(self, key, after_sleep=0):
            return (key, after_sleep)

    first = install_humanizer(HumanizeConfig(seed=1), task_cls=FakeTask)  # type: ignore[arg-type]
    wrapped_once = FakeTask.click
    second = install_humanizer(HumanizeConfig(seed=2), task_cls=FakeTask)  # type: ignore[arg-type]
    assert first is second, "重复安装应返回同一实例"
    assert FakeTask.click is wrapped_once, "重复安装不应二次包装"

    sample = FakeTask().click(640, 360, after_sleep=1.0, down_time=0.2)
    assert sample[0] != 640 or sample[1] != 360, "坐标未生效"
    assert sample[2] != 1.0, "延时未生效"
    assert sample[3] != 0.2, "按下时长未生效"

    key_sample = FakeTask().send_key("w", after_sleep=0.5)
    assert key_sample[1] != 0.5, "按键延时未生效"

    uninstall_humanizer(FakeTask)  # type: ignore[arg-type]

    print("humanize self-test: PASS")
    print(f"  delay(1.0)  mean={statistics.mean(delays):.3f}s "
          f"stdev={statistics.pstdev(delays):.3f}s "
          f"range=[{min(delays):.3f}, {max(delays):.3f}]")
    print(f"  coord stdev x={statistics.pstdev(dx):.2f}px y={statistics.pstdev(dy):.2f}px")
    print(f"  down_time(0.2) mean={statistics.mean(downs):.3f}s "
          f"range=[{min(downs):.3f}, {max(downs):.3f}]")
    print(f"  wrapped click sample={sample}")
    print(f"  wrapped key   sample={key_sample}")


if __name__ == "__main__":
    _self_test()
