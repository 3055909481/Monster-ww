# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Normalized (0..1) 16:9 UI regions derived from 1920x1080 FateDice gameplay captures."""
from dataclasses import dataclass
from typing import Tuple

Rect = Tuple[float, float, float, float]   # (x1, y1, x2, y2)
Point = Tuple[float, float]                # (x, y)


@dataclass(frozen=True)
class BattleRegions:
    # Top-right utility buttons
    SPEED_BTN: Rect = (0.77, 0.02, 0.87, 0.09)
    SPEED_CLICK: Point = (0.82, 0.055)

    # Selection prompt & no-combo warning (y2=0.235 ensures "当前未选中任何得分组合" is never clipped)
    SELECT_PROMPT: Rect = (0.36, 0.17, 0.64, 0.27)
    NO_COMBO_HINT: Rect = (0.34, 0.14, 0.66, 0.235)

    # Enemy top-board turn score banner (appears during enemy turn)
    ENEMY_TURN_SCORE_LABEL: Rect = (0.40, 0.10, 0.60, 0.21)

    # Active dice row & diamond pip badges below each die (0.462 = exact 3D die center for both 1-die & 6-die layouts)
    DICE_ROW_Y: float = 0.462
    PIP_BAND: Rect = (0.24, 0.515, 0.76, 0.575)
    KEPT_DICE_STACK: Rect = (0.22, 0.12, 0.28, 0.44)

    # Bottom player turn score (y1=0.738 covers both default y=0.772 and combo-shifted y=0.745!)
    TURN_SCORE_LABEL: Rect = (0.42, 0.70, 0.58, 0.76)
    TURN_SCORE_VALUE: Rect = (0.40, 0.738, 0.60, 0.850)

    # Player & Enemy HP numbers + Bottom-left Core Badge & Collectible HUD icons
    PLAYER_HP: Rect = (0.21, 0.83, 0.34, 0.90)
    ENEMY_HP: Rect = (0.68, 0.24, 0.81, 0.32)
    PLAYER_CORE_BADGE_ROI: Rect = (0.068, 0.755, 0.134, 0.880)
    # 3-slot & 1-slot HUD Collectible hexes (Center, Left, Right) — calibrated on 实机3 & 3-slot HUD capture
    PLAYER_BADGE_ROIS: Tuple[Rect, ...] = (
        (0.0886, 0.879, 0.1146, 0.927),  # Center (1-slot & 3-slot #2)
        (0.0634, 0.879, 0.0894, 0.927),  # Left   (3-slot #1)
        (0.1138, 0.879, 0.1398, 0.927),  # Right  (3-slot #3)
    )
    # 2-slot centered HUD Collectible hexes (Mid-Left, Mid-Right)
    PLAYER_BADGE_ROIS_2: Tuple[Rect, ...] = (
        (0.0760, 0.879, 0.1020, 0.927),
        (0.1012, 0.879, 0.1272, 0.927),
    )
    # Non-overlapping click centers for 2-slot probing: 10px inside 2-slot hexes & 10px OUTSIDE 1-slot Center [0.0886, 0.1146]
    PLAYER_BADGE_2SLOT_SAFE_CLICKS: Tuple[Point, ...] = (
        (0.0835, 0.9030),
        (0.1197, 0.9030),
    )

    # Bottom-right circular action buttons
    ROLL_BTN: Rect = (0.77, 0.78, 0.88, 0.91)
    ROLL_CLICK: Point = (0.82, 0.84)

    REROLL_BTN: Rect = (0.65, 0.78, 0.76, 0.91)
    REROLL_CLICK: Point = (0.705, 0.84)

    SETTLE_BTN: Rect = (0.77, 0.78, 0.88, 0.91)
    SETTLE_CLICK: Point = (0.82, 0.84)
    # Top-right percentage pill on the 结算 button (e.g. "-30%", "-20%", "+10%")
    SETTLE_MOD_BADGE: Rect = (0.790, 0.770, 0.880, 0.842)

    # Victory / Defeat settlement screens
    VICTORY_BANNER: Rect = (0.25, 0.40, 0.65, 0.71)
    VICTORY_STATS_HEADER: Rect = (0.38, 0.34, 0.82, 0.62)
    VICTORY_NEXT_BTN: Rect = (0.64, 0.70, 0.86, 0.80)
    VICTORY_NEXT_CLICK: Point = (0.750, 0.747)
    RESULT_TITLE: Rect = (0.25, 0.15, 0.70, 0.50)
    RESULT_CONFIRM_BTN: Rect = (0.64, 0.83, 0.79, 0.94)
    RESULT_CONFIRM_CLICK: Point = (0.718, 0.900)
    RESULT_NEXT_BTN: Rect = (0.79, 0.83, 0.94, 0.94)
    # 定制版增量（失败自动重开）：「再次挑战」可能在按钮行任意一侧，整条底栏一起找
    RESULT_RETRY_SEARCH: Rect = (0.18, 0.74, 0.97, 0.99)

    # Battle-start special effect popup ("点击任意空白处继续") & top-left icon & tutorial modal ("X")
    WEATHER_ICON_LABEL: Rect = (0.04, 0.06, 0.16, 0.12)
    WEATHER_ICON_CLICK: Point = (0.095, 0.055)
    WEATHER_POPUP_NAME: Rect = (0.30, 0.52, 0.70, 0.64)
    WEATHER_POPUP_DESC: Rect = (0.08, 0.65, 0.92, 0.83)
    WEATHER_PANEL_WIDE: Rect = (0.04, 0.10, 0.95, 0.85)
    POPUP_CONTINUE_HINT: Rect = (0.35, 0.88, 0.65, 0.97)
    POPUP_CONTINUE_CLICK: Point = (0.500, 0.927)
    TUTORIAL_LEFT_PANEL: Rect = (0.03, 0.04, 0.36, 0.55)
    TUTORIAL_CLOSE_CLICK: Point = (0.945, 0.060)

    # Right-side detail tooltip popup when clicking bottom-left Core Badge or Collectible icons
    HUD_CORE_BADGE_CLICK: Point = (0.100, 0.822)
    HUD_TOOLTIP_TITLE_ROI: Rect = (0.725, 0.145, 0.880, 0.205)
    HUD_TOOLTIP_BODY_ROI: Rect = (0.725, 0.330, 0.945, 0.560)
    HUD_TOOLTIP_CLOSE_CLICK: Point = (0.500, 0.350)
    CHALLENGE_START_BTN: Rect = (0.38, 0.87, 0.62, 0.95)
    CHALLENGE_PLAYER_DICE_XS: Tuple[float, ...] = (0.168, 0.204, 0.240, 0.276, 0.312, 0.348)
    CHALLENGE_PLAYER_DICE_Y: float = 0.575
