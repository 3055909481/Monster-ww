# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Safe UI actuator with closed-loop verification and watchdog diagnostics."""
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Tuple

from .regions import BattleRegions, Point


class UiActuator:
    """Wraps AppRuntime task clicks/scrolls with pacing, verification, and diagnostic dumps."""

    def __init__(self, plugin_id: str = "cube_duel", debug_dump: bool = True):
        self.plugin_id = plugin_id
        self.debug_dump = debug_dump
        self._last_state_key: str = ""
        self._state_since: float = time.monotonic()

    def refresh_frame(self, task) -> None:
        """Capture a fresh frame from AppRuntime so subsequent OCR/template checks never read stale frames."""
        fn = getattr(task, "next_frame", None)
        if callable(fn):
            fn()

    @staticmethod
    def is_post_message(task) -> bool:
        """Return True when AppRuntime is driving a local PC client via PostMessageInteraction."""
        executor = getattr(task, "executor", None)
        interaction = getattr(executor, "interaction", None) if executor is not None else None
        return interaction is not None and "PostMessage" in type(interaction).__name__

    def click_norm(
        self,
        task,
        point: Point,
        after_sleep: float = 0.25,
        down_time: Optional[float] = None,
        refresh: bool = True,
    ) -> None:
        dt = (0.045 if self.is_post_message(task) else 0.02) if down_time is None else down_time
        try:
            task.click_relative(point[0], point[1], after_sleep=after_sleep, down_time=dt)
        except TypeError:
            task.click_relative(point[0], point[1], after_sleep=after_sleep)
        if refresh:
            self.refresh_frame(task)

    def ensure_speed_2x(self, task, is_speed_2x: Optional[bool]) -> bool:
        if is_speed_2x is False:
            task.log_info("检测到当前为 1.0X 倍速，自动切换至 2.0X")
            self.click_norm(task, BattleRegions.SPEED_CLICK, after_sleep=0.2)
            return True
        return False

    def click_roll(self, task) -> None:
        self.click_norm(task, BattleRegions.ROLL_CLICK, after_sleep=0.45)

    def click_reroll(self, task) -> None:
        self.click_norm(task, BattleRegions.REROLL_CLICK, after_sleep=0.45)

    def click_settle(self, task) -> None:
        self.click_norm(task, BattleRegions.SETTLE_CLICK, after_sleep=0.55)

    def click_result_confirm(self, task) -> None:
        self.click_norm(task, BattleRegions.RESULT_CONFIRM_CLICK, after_sleep=0.6)

    def click_victory_next(self, task) -> None:
        self.click_norm(task, BattleRegions.VICTORY_NEXT_CLICK, after_sleep=0.6)

    def click_popup_continue(self, task) -> None:
        self.click_norm(task, BattleRegions.POPUP_CONTINUE_CLICK, after_sleep=0.45)

    def click_tutorial_close(self, task) -> None:
        self.click_norm(task, BattleRegions.TUTORIAL_CLOSE_CLICK, after_sleep=0.45)

    def click_weather_icon(self, task) -> None:
        self.click_norm(task, BattleRegions.WEATHER_ICON_CLICK, after_sleep=0.45)

    def select_dice(
        self,
        task,
        centers: Iterable[Point],
        click_delay: Optional[float] = None,
        down_time: Optional[float] = None,
    ) -> None:
        is_pm = self.is_post_message(task)
        delay = (0.18 if is_pm else 0.14) if click_delay is None else click_delay
        dt = (0.045 if is_pm else 0.02) if down_time is None else down_time
        # Skip redundant per-die refresh_frame() during a multi-die batch; caller refreshes once after all clicks!
        for pt in centers:
            self.click_norm(task, pt, after_sleep=delay, down_time=dt, refresh=False)

    def reset_watchdog(self) -> None:
        self._last_state_key = ""
        self._state_since = time.monotonic()

    def check_watchdog(self, state_key: str, timeout_sec: float = 20.0) -> bool:
        """Returns True if stuck in the exact same state longer than `timeout_sec`."""
        now = time.monotonic()
        if state_key != self._last_state_key:
            self._last_state_key = state_key
            self._state_since = now
            return False
        return (now - self._state_since) >= timeout_sec

    def dump_diagnostic(self, task, reason: str, extra: Optional[dict] = None) -> Optional[Path]:
        if not self.debug_dump:
            return None
        try:
            log_dir = Path("logs") / self.plugin_id
            log_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            meta_path = log_dir / f"diag_{ts}.json"
            payload = {"timestamp": ts, "reason": reason, "extra": extra or {}}
            meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            frame = getattr(task, "frame", None)
            if frame is not None:
                from PIL import Image
                # AppRuntime frame is BGR -> convert to RGB for saving
                img_rgb = frame[:, :, ::-1] if frame.ndim == 3 else frame
                Image.fromarray(img_rgb).save(log_dir / f"diag_{ts}.png")
            return meta_path
        except Exception:
            return None
