# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.

"""AppRuntime TriggerTask: Automatic combat takeover for FateDice (方块对决·命运博弈)."""
from collections import Counter
from dataclasses import replace
import json
import time
from pathlib import Path

from Mon import TriggerTask

try:
    from .engine.battle_solver import BattleSolver, compute_net_settle_multiplier
    from .engine.models import (
        ARCHETYPE_BY_NAME,
        ActionType,
        BattleDecision,
        BattlePhase,
        CORE_BADGE_CN,
        CoreBadgeArchetype,
        TurnTrackers,
        WeatherModifiers,
    )
    from .engine.rules_loader import RulesRepository
    from .engine.scoring import ScoringEngine
    from .vision.actuator import UiActuator
    from .vision.battle_recognizer import BattleRecognizer, _ocr_text, _parse_int
    from .vision.regions import BattleRegions
except ImportError:
    from engine.battle_solver import BattleSolver, compute_net_settle_multiplier
    from engine.models import (
        ARCHETYPE_BY_NAME,
        ActionType,
        BattleDecision,
        BattlePhase,
        CORE_BADGE_CN,
        CoreBadgeArchetype,
        TurnTrackers,
        WeatherModifiers,
    )
    from engine.rules_loader import RulesRepository
    from engine.scoring import ScoringEngine
    from vision.actuator import UiActuator
    from vision.battle_recognizer import BattleRecognizer, _ocr_text, _parse_int
    from vision.regions import BattleRegions


RISK_MAP = {
    "保守": "conservative",
    "均衡": "balanced",
    "激进": "aggressive",
}

# 定制版增量（失败自动重开）：置位后等「开始挑战」的最长秒数；两次点击之间的冷却
AUTO_RETRY_TIMEOUT_SEC = 25.0
AUTO_RETRY_CLICK_COOLDOWN_SEC = 3.0


def is_3_5_digit_confusion(a: int, b: int) -> bool:
    """Return True if two unequal integers differ ONLY by 3<->5 digit confusions."""
    if a == b or a < 0 or b < 0:
        return False
    sa, sb = str(a), str(b)
    if len(sa) != len(sb):
        return False
    diff_found = False
    for ca, cb in zip(sa, sb):
        if ca == cb:
            continue
        if (ca, cb) not in (("3", "5"), ("5", "3")):
            return False
        diff_found = True
    return diff_found


class CubeDuelBattleTask(TriggerTask):
    """Watches for FateDice combat and plays every player turn automatically until settlement."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "🎲 命运博弈"
        self.group_name = '版本活动'
        self.description = "进入方块对决战斗后自动接管投掷、选骰、重投/结算与弹窗，不干扰选关与选人（默认关闭）。"
        self.default_config.update({
            "_enabled": False,
            "策略风格": "均衡",
            "自动2倍速": True,
            "结算自动继续": True,
            "失败自动重开": True,
            "超时保存现场": True,
        })
        self.config_type["策略风格"] = {"type": "drop_down", "options": ["保守", "均衡", "激进"]}
        self.trigger_interval = 0.5

        self._rules = None
        self._scoring = None
        self._recognizer = None
        self._assets_failed = False
        self._assets_failed_at = 0.0
        self._last_challenge_start_text = ""
        self._actuator = UiActuator(plugin_id="cube_duel", debug_dump=True)
        self._in_battle = False
        self._out_of_battle_since = 0.0
        self._last_action_ts = 0.0
        self._no_combo_since = 0.0
        self._weather: WeatherModifiers = WeatherModifiers()
        self._weather_inspected: bool = False
        self._detected_core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE
        self._detected_core_badge_level: int = 3
        self._hud_core_badge_confirmed: bool = False
        self._hud_click_attempts: int = 0
        self._detected_badge_ids: tuple = ()
        self._equipped_dice_pool: tuple = ()
        self._pending_challenge_pool: tuple = ()
        self._session_dice_pool: tuple = ()
        self._remaining_dice_pool: list = []
        self._turn_number: int = 1
        self._has_rolled_in_battle: bool = False
        self._last_phase: BattlePhase = BattlePhase.OUT_OF_BATTLE
        self._benefit_marks: int = 0
        self._hot_dice_triggered: bool = False
        self._hud_inspected: bool = False
        self._tried_alt_badges: set = set()
        self._turn_trackers: TurnTrackers = TurnTrackers()
        self._locked_enemy_hp = None
        self._pending_enemy_hp = None
        self._prev_turn_enemy_hp = None
        self._pending_board_sig = None
        self._turn_elixir_pip = None
        self._turn_banked_score: int = 0
        self._joined_mid_turn: bool = False
        self._last_board_log_sig = None
        self._cached_settle_mod_key = None
        self._cached_settle_mod_pct = None
        self._consecutive_select_failures: int = 0
        self._anim_wait_since: float = 0.0
        # 定制版增量（失败自动重开）：失败结算后置位，回到挑战详情页负责点「开始挑战」
        self._pending_auto_retry = False
        self._pending_auto_retry_since = 0.0
        self._auto_retry_last_click = 0.0

    def _reset_battle_session_state(self) -> None:
        self._weather = WeatherModifiers()
        self._weather_inspected = False
        self._hud_inspected = False
        self._hud_core_badge_confirmed = False
        self._hud_click_attempts = 0
        self._detected_core_badge_level = 3
        self._session_dice_pool = ()
        self._remaining_dice_pool = []
        self._turn_number = 1
        self._has_rolled_in_battle = False
        self._last_phase = BattlePhase.OUT_OF_BATTLE
        self._benefit_marks = 0
        self._hot_dice_triggered = False
        self._tried_alt_badges.clear()
        self._turn_trackers = TurnTrackers()
        self._locked_enemy_hp = None
        self._pending_enemy_hp = None
        self._prev_turn_enemy_hp = None
        self._pending_board_sig = None
        self._turn_elixir_pip = None
        self._turn_banked_score = 0
        self._joined_mid_turn = False
        self._last_board_log_sig = None
        self._cached_settle_mod_key = None
        self._cached_settle_mod_pct = None
        self._consecutive_select_failures = 0
        self._anim_wait_since = 0.0

    def enable(self):
        """Reset transient state on re-enable so mid-battle toggle immediately resumes & inspects HUD/weather."""
        super().enable()
        self._in_battle = False
        self._out_of_battle_since = 0.0
        self._no_combo_since = 0.0
        self._reset_battle_session_state()
        self._load_last_loadout()
        self._actuator.reset_watchdog()
        self._pending_auto_retry = False
        self._pending_auto_retry_since = 0.0
        self._auto_retry_last_click = 0.0

    def _auto_retry_after_defeat_enabled(self) -> bool:
        """定制版增量（失败自动重开）：只有输掉对局才自动重开，赢了不点。"""
        return bool(self.config.get("失败自动重开", True))

    def _ocr_click_text(self, rect, texts, after_sleep: float = 0.5, fuzzy=()) -> bool:
        """按文案找按钮并点它的中心，不写死坐标（UI 微调/换分辨率也能点中）。

        先走 match= 精确匹配；匹配不到再把整块区域 OCR 一遍做包含匹配
        （应对 OCR 把「再次挑战」拆碎/带噪点，或按钮在另一侧的情况）。只点命中盒，不盲点。
        """
        tokens = tuple(texts) + tuple(fuzzy)
        try:
            boxes = self.ocr(*rect, match=list(texts))
        except Exception as error:  # noqa: BLE001 - 识别失败不该中断托管
            self.log_info(f"OCR 找 {list(texts)} 失败: {error}")
            boxes = None
        picked = boxes[0] if boxes else None
        if picked is None:
            try:
                raw = self.ocr(*rect) or []
            except Exception as error:  # noqa: BLE001
                self.log_info(f"OCR 扫描 {list(texts)} 失败: {error}")
                raw = []
            names = [((getattr(b, "name", "") or "").strip()) for b in raw]
            if any(names):
                self.log_info(f"OCR 区域文字: {' / '.join(n for n in names if n)}")
            for box, name in zip(raw, names):
                if any(tok and tok in name for tok in tokens):
                    picked = box
                    break
        if picked is None:
            return False
        name = (getattr(picked, "name", "") or "").strip()
        self.log_info(f"OCR 命中「{name}」 -> 点击 {picked}")
        try:
            self.click_box(picked, after_sleep=after_sleep)
        except TypeError:
            self.click_box(picked)
            self.sleep(after_sleep)
        return True

    def _try_auto_retry_start_challenge(self) -> bool:
        """失败自动重开第二步：在挑战详情页点「开始挑战」重新开局。"""
        now = time.monotonic()
        if now - self._pending_auto_retry_since > AUTO_RETRY_TIMEOUT_SEC:
            self.log_info("失败自动重开：等「开始挑战」超时，交还控制权给玩家")
            self._pending_auto_retry = False
            return False
        if now - self._auto_retry_last_click < AUTO_RETRY_CLICK_COOLDOWN_SEC:
            return False
        if not self._ocr_click_text(BattleRegions.CHALLENGE_START_BTN, ("开始挑战",), after_sleep=0.8):
            return False
        self.log_info("失败自动重开：已点击「开始挑战」，重新开局")
        self._auto_retry_last_click = now
        self._actuator.reset_watchdog()
        return True

    def _ensure_ready(self) -> bool:
        """Lazy-load CubeDuel rules, scoring and recognizer so app startup stays fast and safe."""
        if self._recognizer is not None and self._scoring is not None and self._rules is not None:
            return True
        if self._assets_failed and time.monotonic() - getattr(self, '_assets_failed_at', 0.0) < 60.0:
            return False
        try:
            self._rules = RulesRepository()
            self._scoring = ScoringEngine(self._rules)
            self._recognizer = BattleRecognizer()
            self._assets_failed = False
            self._assets_failed_at = 0.0
            return True
        except Exception as error:  # noqa: BLE001
            self._assets_failed = True
            self._assets_failed_at = time.monotonic()
            self.log_error(f"命运博弈资源加载失败，60秒后重试: {error}")
            return False

    def _try_passive_challenge_scan(self, start_text: str | None = None) -> None:
        """When sitting on 挑战详情 (开始挑战 visible), passively read & cache the player's 6 dice."""
        frame = getattr(self, "frame", None)
        if frame is None or not self._ensure_ready():
            return
        start_txt = start_text if start_text is not None else _ocr_text(self, BattleRegions.CHALLENGE_START_BTN)
        if "开始挑战" not in start_txt:
            return
        pool = self._recognizer._icon_matcher.scan_challenge_detail_dice(
            frame, BattleRegions.CHALLENGE_PLAYER_DICE_XS, BattleRegions.CHALLENGE_PLAYER_DICE_Y
        )
        if len(pool) != 6:
            self._pending_challenge_pool = ()
            return
        # 2-frame debounce: require 2 identical consecutive frames so fade-in animations never corrupt the pool!
        if pool != self._pending_challenge_pool:
            self._pending_challenge_pool = pool
            return
        if pool != self._equipped_dice_pool:
            self._equipped_dice_pool = pool
            counts = Counter(pool)
            desc = "、".join(
                f"{self._rules.dice[did].name}×{cnt}" for did, cnt in counts.items() if did in self._rules.dice
            )
            self.log_info(f"[挑战详情直认6骰] {desc}")
            try:
                state_dir = Path("logs") / "cube_duel"
                state_dir.mkdir(parents=True, exist_ok=True)
                p = state_dir / "last_core_badge.json"
                data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
                data["dice_ids"] = list(pool)
                p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    def _load_last_loadout(self) -> None:
        """Load last equipped Core Badge, Collectibles, and 6-dice pool saved by CubeDuelLoadoutTask."""
        self._detected_core_badge = CoreBadgeArchetype.FATE
        self._detected_badge_ids = ()
        self._equipped_dice_pool = ()
        try:
            p = Path("logs") / "cube_duel" / "last_core_badge.json"
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                name = data.get("name", "")
                if name in ARCHETYPE_BY_NAME:
                    self._detected_core_badge = ARCHETYPE_BY_NAME[name]
                # Do NOT load stale dice_ids from previous sessions: players often change dice between fights,
                # so rely on fresh 挑战详情 scan or open-set DiceNet board recognition instead.
                self._detected_badge_ids = tuple(int(x) for x in data.get("badge_ids", []))
        except Exception:
            pass

    def _log_weather(self, source: str) -> None:
        w = self._weather
        flags = []
        if w.min_select_count > 1:
            flags.append(f"最少选{w.min_select_count}颗")
        if w.max_select_count < 10:
            flags.append(f"最多选{w.max_select_count}颗")
        if w.min_settle_score > 0:
            flags.append(f"最低结算分{w.min_settle_score}")
        if w.single_die_extra_pips:
            flags.append(f"剩1骰额外合法点{w.single_die_extra_pips}")
        if w.avoid_select_one:
            flags.append("避开单选1颗")
        if w.avoid_even_select:
            flags.append("避开选偶数颗")
        if w.high_bust_penalty:
            flags.append("空掷高伤保守")
        if w.reroll_halve_risk:
            flags.append("重投减半保守")
        if w.disable_badges:
            flags.append("禁用我方残象徽记与收藏品")
        if w.damage_cap_active:
            flags.append("单次伤害封顶")
        if w.select_self_damage:
            flags.append("每次选取自伤")
        if w.avoid_pair_triple_damage:
            flags.append("避开同点/对子自伤")
        if w.require_hot_dice_to_kill:
            flags.append("需连击斩杀")
        if w.early_turns_penalty:
            pct = int(round((w.early_turns_penalty_pct or 0.30) * 100))
            flags.append(f"前两回合结算-{pct}%")
        if w.odd_turn_penalty:
            pct = int(round((w.odd_turn_penalty_pct or 0.15) * 100))
            flags.append(f"奇数回合结算-{pct}%")
        if w.no_hot_dice_penalty_pct > 0.0:
            pct = int(round(w.no_hot_dice_penalty_pct * 100))
            flags.append(f"未连击结算-{pct}%")
        desc = "、".join(flags) if flags else "无特殊选骰限制"
        label = w.name or "已识别"
        self.log_info(f"[{source}] 特殊效果: {label} ({desc})")
        self.info_set("特殊效果", f"{label} ({desc})")

    def _get_solver(self) -> BattleSolver:
        risk = RISK_MAP.get(self.config.get("策略风格", "均衡"), "balanced")
        return BattleSolver(self._scoring, risk_profile=risk)

    def _get_core_badge(self) -> CoreBadgeArchetype:
        return self._detected_core_badge

    def _auto_continue_result(self) -> bool:
        return bool(self.config.get("结算自动继续", self.config.get("结算自动点确定", True)))

    def run(self):
        if not self._ensure_ready():
            return False
        self._actuator.debug_dump = bool(self.config.get("超时保存现场", self.config.get("调试保存现场", True)))
        phase = self._recognizer.detect_phase(self)

        if phase == BattlePhase.OUT_OF_BATTLE:
            if not self._in_battle:
                # 定制版增量（失败自动重开）：先在挑战详情页点「开始挑战」，再被动读 6 骰
                if self._pending_auto_retry:
                    self._try_auto_retry_start_challenge()
                # Passively scan player's 6 crisp 2D dice on 挑战详情 (zero clicks!) and persist for battle
                cached_start = getattr(self, "_last_challenge_start_text", "")
                if cached_start:
                    self._try_passive_challenge_scan(start_text=cached_start)
                return False
            if self._in_battle:
                now = time.monotonic()
                if self._out_of_battle_since <= 0.0:
                    self._out_of_battle_since = now
                if now - self._out_of_battle_since < 3.5:
                    # Debounce brief cut-in / camera-pan frames where 2.0X hides for <3.5s
                    return True
                self.log_info("已离开方块对决战斗，交还控制权给玩家")
                self._in_battle = False
                self._out_of_battle_since = 0.0
                self._reset_battle_session_state()
                self._actuator.reset_watchdog()
            return False

        self._out_of_battle_since = 0.0

        # 没确认进入过方块对局就只处理“进入对局”的强信号；结算/重开按钮在终焉矩阵等
        # 其他玩法里也有同名文案，宁可这次不自动重开，也不能在别的界面盲点。
        if not self._in_battle and phase in (BattlePhase.VICTORY_NEXT, BattlePhase.VICTORY, BattlePhase.DEFEAT):
            return False

        if not self._in_battle:
            self._in_battle = True
            self._reset_battle_session_state()
            self._load_last_loadout()
            self._joined_mid_turn = phase in (BattlePhase.PLAYER_SELECT, BattlePhase.ANIMATION_WAIT)
            self._actuator.reset_watchdog()
            if self._pending_auto_retry:
                self.log_info("失败自动重开：已重新进入对局")
            self._pending_auto_retry = False
            self._auto_retry_last_click = 0.0
            self.log_info(
                f"检测到进入方块对决战斗 (phase={phase.value}, 初始徽记={CORE_BADGE_CN.get(self._get_core_badge(), self._get_core_badge().value)})，开始自动托管"
            )

        # Handle battle-start special effect popup ("点击任意空白处继续") -> read weather first!
        # R3 fix: never overwrite an already-detected stage weather with an empty/non-weather mid-battle popup!
        if phase == BattlePhase.POPUP_CLICK_CONTINUE:
            parsed_w = self._recognizer.read_weather_from_screen(self, wide_panel=False)
            if parsed_w.is_non_empty() or not self._weather.is_non_empty():
                self._weather = parsed_w
                self._weather_inspected = True
                self._log_weather("开局弹窗")
            else:
                self.log_info(f"检测到非场地提示弹窗，保留已识别特殊效果: {self._weather.name or '已识别'}")
            self.log_info("自动点击空白处继续")
            self._actuator.click_popup_continue(self)
            self._actuator.reset_watchdog()
            self._last_phase = phase
            return True

        # Handle tutorial modal ("玩法说明" / "基本操作" -> close X)
        if phase == BattlePhase.POPUP_TUTORIAL:
            self.log_info("检测到教学弹窗，自动点击右上角关闭")
            self._actuator.click_tutorial_close(self)
            self._actuator.reset_watchdog()
            return True

        # Handle Victory Step 1 (数据回顾 -> 下一步)
        if phase == BattlePhase.VICTORY_NEXT:
            self.log_info("检测到结算数据回顾，自动点击「下一步」")
            if self._auto_continue_result():
                self._actuator.click_victory_next(self)
            self._actuator.reset_watchdog()
            return True

        # Handle Victory / Defeat settlement
        if phase in (BattlePhase.VICTORY, BattlePhase.DEFEAT):
            self.log_info(f"检测到对局结算: {phase.value}")
            if phase == BattlePhase.DEFEAT and self._auto_retry_after_defeat_enabled():
                # 定制版增量（失败自动重开）：结算页先按文案找「再次挑战」并点它；
                # 找不到就退回原来的「确定」。两种情况都置待办，交给挑战详情页那步点「开始挑战」。
                if self._ocr_click_text(
                    BattleRegions.RESULT_RETRY_SEARCH,
                    ("再次挑战", "重新挑战"),
                    fuzzy=("再次", "重新", "重来", "再战", "重试"),
                ):
                    self.log_info("失败自动重开：已点击「再次挑战」")
                    self.sleep(0.6)
                elif self._auto_continue_result():
                    self._actuator.click_result_confirm(self)
                    self.log_info("失败自动重开：结算页未见「再次挑战」，先点「确定」")
                self._pending_auto_retry = True
                self._pending_auto_retry_since = time.monotonic()
                self._auto_retry_last_click = 0.0
            elif self._auto_continue_result():
                self._actuator.click_result_confirm(self)
                self.log_info("已自动点击结算「确定」")
            self._in_battle = False
            self._no_combo_since = 0.0
            self._weather = WeatherModifiers()
            self._weather_inspected = False
            self._actuator.reset_watchdog()
            return True

        # Wait states (enemy turn / roll animation)
        if phase in (BattlePhase.ENEMY_TURN, BattlePhase.ANIMATION_WAIT, BattlePhase.LOADING_VS):
            self.info_set("当前状态", phase.value)
            if phase == BattlePhase.ANIMATION_WAIT:
                now = time.monotonic()
                if self._anim_wait_since <= 0.0:
                    self._anim_wait_since = now
                elif now - self._anim_wait_since >= 25.0:
                    self.log_error("方块对决长时间停留在动画等待阶段 (>25s)，疑似界面卡顿或阶段识别异常，已保存现场截图")
                    self._actuator.dump_diagnostic(self, reason="animation_wait_timeout", extra={"phase": phase.value})
                    self._anim_wait_since = now
            else:
                self._anim_wait_since = 0.0
            # Track 热焰徽记 energy from enemy turn (~2 rolls -> +1 energy) and bust detection
            if phase == BattlePhase.ENEMY_TURN and self._last_phase != BattlePhase.ENEMY_TURN:
                if self._detected_core_badge == CoreBadgeArchetype.FLAME:
                    heat_cap = 7 if self._detected_core_badge_level >= 3 else 8
                    if self._last_phase == BattlePhase.PLAYER_SELECT:
                        # Player busted into enemy turn -> lose half heat energy (or exit blazing to 0)
                        if self._turn_trackers.heat_energy >= heat_cap:
                            self._turn_trackers.heat_energy = 0.0
                        else:
                            self._turn_trackers.heat_energy = float(int(self._turn_trackers.heat_energy) // 2)
                        self._turn_trackers.prev_turn_busted = True
                    self._turn_trackers.heat_energy = min(float(heat_cap), self._turn_trackers.heat_energy + 1.0)
            self._last_phase = phase
            return True

        self._anim_wait_since = 0.0
        # Mid-battle join: if we haven't inspected weather yet and top-left 「特殊效果」 icon is visible,
        # click it once to read the stage effect, then close the panel!
        if not self._weather_inspected and self._recognizer.has_top_left_weather_icon(self):
            self.log_info("中途接管检测到左上角「特殊效果」，自动点击查看当前场地规则")
            self._actuator.click_weather_icon(self)
            self.sleep(0.35)
            parsed_w = self._recognizer.read_weather_from_screen(self, wide_panel=True)
            if parsed_w.is_non_empty() or not self._weather.is_non_empty():
                self._weather = parsed_w
            self._weather_inspected = True
            self._log_weather("中途查看")
            # Dismiss the opened special-effect overlay by clicking blank area
            self._actuator.click_popup_continue(self)
            self._actuator.reset_watchdog()
            self._last_phase = phase
            return True

        # Frame-1 HUD confirmation of Core Badge & Collectibles:
        # 1) Skip when 倾覆·Ⅳ disables player's Core Badge and Collectibles
        # 2) Cap click attempts (R4 fix) so failed tooltip OCR never loops forever
        if self._weather.disable_badges:
            if not self._hud_inspected:
                self._detected_core_badge = CoreBadgeArchetype.FATE
                self._detected_core_badge_level = 1
                self._hud_core_badge_confirmed = True
                self._detected_badge_ids = ()
                self._hud_inspected = True
                self.log_info("[特殊效果 倾覆·Ⅳ] 场地无视我方残象徽记与收藏品，已强制切换为基础标准规则 (命运徽记/无收藏品)")
                self.info_set("识别核心徽记", "已禁用(倾覆·Ⅳ)")
                self.info_set("识别收藏品", "已禁用(倾覆·Ⅳ)")
        elif (
            (not self._hud_inspected or not self._hud_core_badge_confirmed)
            and self._hud_click_attempts < 2
            and getattr(self, "frame", None) is not None
        ):
            self._hud_click_attempts += 1
            click_cb, click_lv, click_badges = self._recognizer.inspect_hud_by_clicking(self, self._actuator)
            hud_cb = click_cb or self._recognizer.detect_hud_core_badge(self.frame)
            if hud_cb is not None:
                self._detected_core_badge = hud_cb
                self._detected_core_badge_level = click_lv if click_cb is not None else self._detected_core_badge_level
                self._hud_core_badge_confirmed = True
            hud_badges = click_badges or self._recognizer.detect_hud_collectibles(self.frame)
            if hud_badges:
                self._detected_badge_ids = hud_badges
            if not self._hud_inspected or hud_cb is not None or self._hud_click_attempts >= 2:
                self._hud_inspected = True
                b_names = [self._rules.badges[i].name for i in self._detected_badge_ids if i in self._rules.badges]
                cb_cn = CORE_BADGE_CN.get(self._get_core_badge(), self._get_core_badge().value)
                src_tag = "点击图标实锤" if click_cb is not None else "HUD图像直认"
                self.log_info(
                    f"[{src_tag}] 核心徽记={cb_cn}(等级{self._detected_core_badge_level}, 锁定={self._hud_core_badge_confirmed}) | 收藏品={b_names or '无'}"
                )
                self.info_set("识别核心徽记", f"{cb_cn}(等级{self._detected_core_badge_level})")
                self.info_set("识别收藏品", "、".join(b_names) if b_names else "无")

        # Active player states: PLAYER_ROLL or PLAYER_SELECT
        core_badge = CoreBadgeArchetype.FATE if self._weather.disable_badges else self._get_core_badge()
        active_badge_ids = () if self._weather.disable_badges else self._detected_badge_ids
        full_pool = self._session_dice_pool or self._equipped_dice_pool
        if full_pool and not self._remaining_dice_pool:
            self._remaining_dice_pool = list(full_pool)
        match_pool = tuple(self._remaining_dice_pool) if self._remaining_dice_pool else full_pool
        heat_cap = 7 if self._detected_core_badge_level >= 3 else 8
        visual_blazing = (
            self._recognizer.detect_hud_blazing_state(getattr(self, "frame", None))
            if core_badge == CoreBadgeArchetype.FLAME
            else False
        )
        blazing = (
            (visual_blazing or self._turn_trackers.heat_energy >= heat_cap)
            if core_badge == CoreBadgeArchetype.FLAME
            else False
        )
        hud_elixir_pip = (
            self._recognizer.detect_hud_elixir_pip(getattr(self, "frame", None))
            if core_badge == CoreBadgeArchetype.ELIXIR
            else None
        )
        if hud_elixir_pip is not None:
            self._turn_elixir_pip = hud_elixir_pip
        elixir_pip = self._turn_elixir_pip if core_badge == CoreBadgeArchetype.ELIXIR else None
        settle_mod_key = (self._turn_number, self._hot_dice_triggered)
        need_read_settle_mod = (phase == BattlePhase.PLAYER_SELECT) and (settle_mod_key != self._cached_settle_mod_key)
        state = self._recognizer.read_battle_state(
            self,
            core_badge=core_badge,
            weather=self._weather,
            equipped_badge_ids=active_badge_ids,
            equipped_dice_pool=full_pool,
            remaining_dice_pool=match_pool,
            blazing_state=blazing,
            benefit_marks=self._benefit_marks,
            hot_dice_triggered=self._hot_dice_triggered,
            turn_number=self._turn_number,
            elixir_pip=elixir_pip,
            core_badge_level=1 if self._weather.disable_badges else self._detected_core_badge_level,
            turn_trackers=self._turn_trackers,
            phase=phase,
            read_settle_mod=need_read_settle_mod,
        )
        if phase == BattlePhase.PLAYER_SELECT:
            if need_read_settle_mod:
                self._cached_settle_mod_key = settle_mod_key
                self._cached_settle_mod_pct = state.settle_mod_pct
            else:
                state.settle_mod_pct = self._cached_settle_mod_pct
        # R9-a: Guard enemy_hp against single-frame 3<->5 OCR jumps within the same turn
        if state.enemy_hp is not None:
            state.enemy_hp = self._sanitize_enemy_hp(state.enemy_hp, phase)

        # Auto-infer & persist Elixir pip from 桂冠方块 (80893002) for the entire turn when HUD emblem wasn't matched!
        if (
            core_badge == CoreBadgeArchetype.ELIXIR
            and state.elixir_pip is None
            and not self._hot_dice_triggered
            and state.phase == BattlePhase.PLAYER_SELECT
        ):
            for d in state.active_dice:
                if d.dice_id == 80893002 and d.pip in (2, 3, 4, 6):
                    state.elixir_pip = d.pip
                    self._turn_elixir_pip = d.pip
                    break

        # R5: 2-frame debounce on real frames during PLAYER_SELECT so roll-animation tail frames never trigger clicks
        if phase == BattlePhase.PLAYER_SELECT and getattr(self, "frame", None) is not None and state.active_dice:
            board_sig = tuple(d.pip for d in state.active_dice)
            if board_sig != self._pending_board_sig:
                self._pending_board_sig = board_sig
                self._last_phase = phase
                return True
        else:
            self._pending_board_sig = None

        # Auto-build session 6-dice pool from the first full 6-dice roll so subsequent rerolls use 1-to-1 matching!
        if (
            not self._session_dice_pool
            and len(state.active_dice) == 6
            and all(d.dice_id is not None for d in state.active_dice)
        ):
            self._session_dice_pool = tuple(d.dice_id for d in state.active_dice)
            self._remaining_dice_pool = list(self._session_dice_pool)
            counts = Counter(self._session_dice_pool)
            pool_desc = "、".join(
                f"{self._rules.dice[did].name}×{cnt}" for did, cnt in counts.items() if did in self._rules.dice
            )
            self.log_info(f"[场上6骰自动建池] {pool_desc}")
            self.info_set("本局骰子池", pool_desc)

        # Auto 2.0X speed toggle
        if self.config.get("自动2倍速", True) and state.is_speed_2x is False:
            self._actuator.ensure_speed_2x(self, state.is_speed_2x)
            return True

        # Watchdog check
        state_key = f"{state.phase.value}:{state.turn_score}:{[d.pip for d in state.active_dice]}"
        timeout = float(self.config.get("防卡死超时秒", 20))
        if self._actuator.check_watchdog(state_key, timeout_sec=timeout):
            self.log_error(f"方块对决状态停滞超过 {timeout:.0f}s ({state_key})，保存现场并跳过本帧")
            self._actuator.dump_diagnostic(self, reason="watchdog_timeout", extra={"state_key": state_key})
            self._actuator.reset_watchdog()
            return False

        # Prevent turn_score double-counting when dice are already selected on screen (e.g. after an aborted tick):
        # FateDice UI's 本回合得分 immediately includes currently-selected dice, whereas BattleSolver adds gain_score on top!
        raw_ui_turn_score = state.turn_score
        if state.phase == BattlePhase.PLAYER_SELECT and state.turn_score > 0 and state.active_dice:
            sel_pips = tuple(d.pip for d in state.active_dice if d.selected)
            if sel_pips:
                sel_eval = self._scoring.score_exact_subset(
                    sel_pips,
                    core_badge=state.core_badge,
                    elixir_pip=state.elixir_pip,
                    equipped_badge_ids=state.equipped_badge_ids,
                    core_badge_level=state.core_badge_level,
                    turn_trackers=state.turn_trackers,
                    benefit_marks=state.benefit_marks,
                    turn_number=state.turn_number,
                    player_hp=state.player_hp,
                    enemy_hp=state.enemy_hp,
                )
                if sel_eval is not None:
                    state.turn_score = max(0, state.turn_score - sel_eval[0])
                elif not self._joined_mid_turn:
                    state.turn_score = min(state.turn_score, self._turn_banked_score)
            elif (
                not self._joined_mid_turn
                and len(state.active_dice) >= 6
                and self._turn_trackers.select_count == 0
                and not self._hot_dice_triggered
                and self._turn_banked_score == 0
            ):
                # First roll of turn before any reroll ALWAYS has >=6 dice: banked score is guaranteed 0,
                # so non-zero UI score on a full 6+ die board means dice are already selected!
                state.turn_score = 0

        # Emit structured on-board recognition log (deduplicated per board state, covers WAIT/bust too)
        if state.phase == BattlePhase.PLAYER_SELECT and state.active_dice:
            board_log_sig = (
                self._turn_number,
                tuple((d.pip, d.dice_id, d.selected, d.debuffed) for d in state.active_dice),
                state.turn_score,
                raw_ui_turn_score,
                state.enemy_hp,
                state.settle_mod_pct,
                state.elixir_pip,
            )
            if board_log_sig != self._last_board_log_sig:
                self._last_board_log_sig = board_log_sig
                def _fmt_rec_die(d):
                    nm = self._rules.dice[d.dice_id].name if d.dice_id in self._rules.dice else "未知"
                    flags = ("✓" if d.selected else "") + ("*减益" if d.debuffed else "")
                    return f"#{d.index}:{d.pip}({nm}{flags})"
                dice_line = ", ".join(_fmt_rec_die(d) for d in state.active_dice)
                mode_tag = (
                    f"池内匹配(剩{len(match_pool)})" if match_pool else "开放集直认"
                )
                eff_mult = compute_net_settle_multiplier(
                    weather=self._weather,
                    equipped_badge_ids=state.equipped_badge_ids,
                    turn_number=state.turn_number,
                    hot_dice_triggered=self._hot_dice_triggered,
                    player_hp=state.player_hp,
                    enemy_hp=state.enemy_hp,
                    settle_mod_pct=state.settle_mod_pct,
                )
                mult_src = "UI角标" if state.settle_mod_pct is not None else "规则推算"
                mult_tag = f" | 结算倍率={eff_mult:.0%}({mult_src})" if (abs(eff_mult - 1.0) >= 0.01 or state.settle_mod_pct is not None) else ""
                elix_tag = f" | 灵药点={state.elixir_pip}" if state.elixir_pip is not None else ""
                score_tag = (
                    f"{state.turn_score}(UI={raw_ui_turn_score})"
                    if raw_ui_turn_score != state.turn_score
                    else f"{state.turn_score}"
                )
                self.log_info(
                    f"[场上识别] 第{self._turn_number}回合 | {mode_tag} | 骰子=[{dice_line}] | 我方HP={state.player_hp} 敌方HP={state.enemy_hp} | 回合分={score_tag}{mult_tag}{elix_tag}"
                )
                self.info_set("场上识别", f"[{dice_line}]")

        solver = self._get_solver()
        decision = solver.decide(state)
        # If the exact planned selection contains a pip-1 die labeled as 星痕方块 (80893014) and the game marks it red
        # (e.g. wildcard already spent or mislabeled normal 1), re-solve treating those dice as ordinary 1s.
        selected_stars = {d.index for d in state.active_dice if d.selected and d.pip == 1 and d.dice_id == 80893014}
        if (
            selected_stars
            and {d.index for d in state.active_dice if d.selected} == set(decision.select_indices)
            and self._recognizer.has_red_invalid_selection(getattr(self, "frame", None), state.active_dice)
        ):
            plain_dice = [replace(d, dice_id=None) if d.index in selected_stars else d for d in state.active_dice]
            alternative = solver.decide(replace(state, active_dice=plain_dice))
            if alternative.select_indices and set(alternative.select_indices) != set(decision.select_indices):
                self.log_info("星痕组合显示红框，本次按普通 1 点重新选骰")
                decision = alternative
        self.info_set("当前决策", decision.reason)

        if decision.action == ActionType.ROLL:
            self._no_combo_since = 0.0
            self._hot_dice_triggered = False
            self._turn_banked_score = 0
            self._joined_mid_turn = False
            self._consecutive_select_failures = 0
            self._cached_settle_mod_key = None
            self._cached_settle_mod_pct = None
            # B7 fix: increment turn_number when starting a new turn (covers both settled AND busted previous turns!)
            if self._has_rolled_in_battle and self._last_phase != BattlePhase.PLAYER_ROLL:
                self._turn_number += 1
            self._has_rolled_in_battle = True
            self._turn_elixir_pip = None
            self._turn_trackers.reset_for_new_turn(prev_busted=self._turn_trackers.prev_turn_busted)
            if self._detected_core_badge == CoreBadgeArchetype.FLAME:
                heat_cap = 7 if self._detected_core_badge_level >= 3 else 8
                self._turn_trackers.heat_energy = min(float(heat_cap), self._turn_trackers.heat_energy + 1.0)
            full_pool = self._session_dice_pool or self._equipped_dice_pool
            self._remaining_dice_pool = list(full_pool) if full_pool else []
            self._prev_turn_enemy_hp = self._locked_enemy_hp
            self._locked_enemy_hp = state.enemy_hp
            self._pending_enemy_hp = None
            self.log_info(f"执行: 点击「投掷」(第{self._turn_number}回合)")
            self._actuator.click_roll(self)
            self._last_action_ts = time.monotonic()
            self._last_phase = phase
            return True

        if decision.action == ActionType.WAIT:
            self._last_phase = phase
            if state.phase == BattlePhase.PLAYER_SELECT and state.active_dice:
                now = time.monotonic()
                if self._no_combo_since <= 0.0:
                    self._no_combo_since = now
                elif now - self._no_combo_since >= 3.5:
                    # Game did not bust after 3.5s -> likely an unconfigured Core Badge or special die rule
                    if self._try_fallback_recovery(state, solver):
                        self._no_combo_since = 0.0
                        return True
            return True

        if decision.action in (ActionType.REROLL, ActionType.SETTLE):
            self._no_combo_since = 0.0
            def _fmt_die(d):
                nm = self._rules.dice[d.dice_id].name if d.dice_id in self._rules.dice else "未知"
                return f"{d.pip}({nm}{'*减益' if d.debuffed else ''})"
            sel_set = set(decision.select_indices)
            all_desc = ", ".join(_fmt_die(d) for d in state.active_dice)
            sel_desc = ", ".join(_fmt_die(d) for d in state.active_dice if d.index in sel_set)
            rem_desc = ", ".join(_fmt_die(d) for d in state.active_dice if d.index not in sel_set) or "无(全消)"
            elixir_tag = f" | 灵药点={state.elixir_pip}" if state.elixir_pip is not None else ""
            self.log_info(
                f"[场上骰子] 全部=[{all_desc}] | 选中=[{sel_desc}] | 留骰=[{rem_desc}] | 本回合分={state.turn_score} | 连击={self._hot_dice_triggered}{elixir_tag}"
            )
            if decision.alternatives_summary:
                self.log_info(f"[方案对比] {decision.alternatives_summary}")
            self._execute_select_and_act(state, decision, raw_ui_turn_score=raw_ui_turn_score)
            self._pending_board_sig = None
            self._last_action_ts = time.monotonic()
            self._last_phase = phase
            return True

        self._last_phase = phase
        return False

    def _sanitize_enemy_hp(self, raw_hp: int, phase: BattlePhase) -> int:
        """Guard enemy_hp against single-frame 3<->5 OCR glitches within a turn."""
        if phase == BattlePhase.PLAYER_ROLL or self._locked_enemy_hp is None:
            self._locked_enemy_hp = raw_hp
            self._pending_enemy_hp = None
            return raw_hp
        if raw_hp == self._locked_enemy_hp:
            self._pending_enemy_hp = None
            return self._locked_enemy_hp
        # Intra-turn 3<->5 jump (e.g. 550 -> 350 or 350 -> 550): require 2 consecutive identical frames to accept!
        if is_3_5_digit_confusion(raw_hp, self._locked_enemy_hp):
            if self._pending_enemy_hp == raw_hp:
                self._locked_enemy_hp = raw_hp
                self._pending_enemy_hp = None
                return raw_hp
            self._pending_enemy_hp = raw_hp
            self.log_info(f"[3↔5血量防线] 敌方HP疑似误读 ({self._locked_enemy_hp} -> {raw_hp})，暂保留 {self._locked_enemy_hp}")
            return self._locked_enemy_hp
        self._locked_enemy_hp = raw_hp
        self._pending_enemy_hp = None
        return raw_hp

    def _subtract_from_remaining_pool(self, state, selected_indices) -> None:
        """R10: Subtract selected dice IDs from remaining_dice_pool so next reroll matches strictly remaining dice."""
        if not self._remaining_dice_pool:
            return
        for idx in selected_indices:
            if idx < len(state.active_dice):
                did = state.active_dice[idx].dice_id
                if did is not None and did in self._remaining_dice_pool:
                    self._remaining_dice_pool.remove(did)

    def _try_fallback_recovery(self, state, solver: BattleSolver) -> bool:
        """Fallback when static rules find no combo yet the game remains in PLAYER_SELECT (>3.5s)."""
        # 0. Clear any red-invalid selections first so probe clicks start from a clean board!
        frame = getattr(self, "frame", None)
        has_red = self._recognizer.has_red_invalid_selection(frame, state.active_dice)
        if has_red:
            red_pts = [d.center for d in state.active_dice if d.selected]
            if red_pts:
                self.log_info(f"兜底恢复: 先取消 {len(red_pts)} 颗红色无效选中方块")
                self._actuator.select_dice(self, red_pts, click_delay=0.20)
                self.sleep(0.25)
                self._actuator.refresh_frame(self)
                state = type(state)(
                    phase=state.phase,
                    player_hp=state.player_hp,
                    enemy_hp=state.enemy_hp,
                    turn_score=state.turn_score,
                    kept_dice_count=state.kept_dice_count,
                    active_dice=[type(d)(d.index, d.pip, d.center, False, d.dice_id, d.debuffed) for d in state.active_dice],
                    core_badge=state.core_badge,
                    is_speed_2x=state.is_speed_2x,
                    weather=state.weather,
                )

        # 1. Try standard FATE first (allows triples!), then RESONANCE pairs / DANCE 3-straights
        # (Skip alt-badge guesses if HUD already confirmed a specialized badge like 灵药/深岩/热焰/不夜!)
        alt_badges = (
            ()
            if (
                self._hud_core_badge_confirmed
                and self._detected_core_badge in (CoreBadgeArchetype.ELIXIR, CoreBadgeArchetype.FLAME, CoreBadgeArchetype.SLEEPLESS, CoreBadgeArchetype.DEEP_ROCK)
            )
            else (CoreBadgeArchetype.FATE, CoreBadgeArchetype.RESONANCE, CoreBadgeArchetype.DANCE)
        )
        for alt_badge in alt_badges:
            if alt_badge == state.core_badge:
                continue
            alt_state = type(state)(
                phase=state.phase,
                player_hp=state.player_hp,
                enemy_hp=state.enemy_hp,
                turn_score=state.turn_score,
                kept_dice_count=state.kept_dice_count,
                active_dice=state.active_dice,
                core_badge=alt_badge,
                is_speed_2x=state.is_speed_2x,
                weather=state.weather,
            )
            alt_dec = solver.decide(alt_state)
            if alt_dec.action in (ActionType.REROLL, ActionType.SETTLE):
                self.log_info(f"触发兜底规则({CORE_BADGE_CN.get(alt_badge, alt_badge.value)})恢复操作: {alt_dec.reason}")
                if self._execute_select_and_act(alt_state, alt_dec):
                    if not self._hud_core_badge_confirmed and alt_badge == CoreBadgeArchetype.FATE:
                        self._detected_core_badge = alt_badge
                    return True

        # 2. Live UI probe: if any die is already validly selected (not red!) and turn_score > 0, settle safely
        base_score = self._recognizer.read_turn_score(self) or state.turn_score
        no_combo_hint = _ocr_text(self, BattleRegions.NO_COMBO_HINT)
        if (
            base_score > 0
            and any(d.selected for d in state.active_dice)
            and "未选中" not in no_combo_hint
            and not self._recognizer.has_red_invalid_selection(getattr(self, "frame", None), state.active_dice)
        ):
            self.log_info(f"兜底恢复: 场上已有选中方块且得分 {base_score}，直接结算")
            self._actuator.click_settle(self)
            return True

        # 3. Probe-click unselected dice one-by-one to detect special-die / elixir-pip scoring (even 0-score direct damage!)
        for d in state.active_dice:
            if d.selected:
                continue
            self._actuator.click_norm(self, d.center, after_sleep=0.28)
            new_score = self._recognizer.read_turn_score(self)
            hint_after = _ocr_text(self, BattleRegions.NO_COMBO_HINT)
            red_after = self._recognizer.has_red_invalid_selection(getattr(self, "frame", None), [d])
            valid_hit = (
                (new_score is not None and new_score > base_score)
                or (not red_after and "未选中" not in hint_after and state.core_badge == CoreBadgeArchetype.ELIXIR)
            )
            if valid_hit:
                self.log_info(f"兜底试探命中特殊计分方块(点数{d.pip}, 得分 {base_score}->{new_score})，执行结算")
                self._actuator.click_settle(self)
                return True
            # Unclick the failed probe die so it doesn't pollute subsequent probes!
            self._actuator.click_norm(self, d.center, after_sleep=0.22)
        return False

    def _execute_select_and_act(self, state, decision, raw_ui_turn_score: int = None) -> bool:
        """Click only the delta dice needed to match `decision.select_indices`, then verify & act.
        Returns True if a valid REROLL/SETTLE action was executed, False if rejected/invalid.
        """
        target_set = set(decision.select_indices)
        current_selected = {d.index for d in state.active_dice if d.selected}
        pre_click_score = state.turn_score if raw_ui_turn_score is None else raw_ui_turn_score

        # Toggle off wrongly selected dice first, then toggle on missing target dice
        to_unselect = sorted(current_selected - target_set)
        to_select = sorted(target_set - current_selected)
        click_indices = to_unselect + to_select

        # Color/HDR blind-spot guard: if visual highlight saw 0 dice selected yet UI 本回合得分 ALREADY matches
        # our exact expected_turn_score (and no invalid warning/red border), dice are already selected — do NOT toggle them off!
        score_already_confirmed = False
        if (
            click_indices
            and not current_selected
            and pre_click_score > state.turn_score
            and decision.expected_turn_score > 0
            and abs(pre_click_score - decision.expected_turn_score) <= 5
            and not state.has_no_combo_hint
            and not self._recognizer.has_red_invalid_selection(getattr(self, "frame", None), state.active_dice)
        ):
            score_already_confirmed = True
            click_indices = []
            self.log_info(
                f"[选骰得分闭环确认] UI本回合得分已为 {pre_click_score} (匹配目标 {decision.expected_turn_score})，跳过重复点击避免反选"
            )

        if click_indices:
            centers = [state.active_dice[i].center for i in click_indices if i < len(state.active_dice)]
            is_pm = self._actuator.is_post_message(self)
            self._actuator.select_dice(self, centers)
            self.sleep(0.24 if is_pm else 0.16)
            self._actuator.refresh_frame(self)

            # Closed-loop selection verification on real frames (fast highlight-only pass, skipping DiceNet 3D CNN!):
            # Never blindly click REROLL (especially planned Hot Dice!) if cloud lag dropped a die click!
            if getattr(self, "frame", None) is not None and len(state.active_dice) > 0:
                score_verified = False
                selection_matched = False
                for retry in range(2):
                    post_dice = self._recognizer.detect_pips_from_frame(self.frame, include_dice_id=False)
                    if len(post_dice) != len(state.active_dice):
                        break
                    actual_sel = {d.index for d in post_dice if d.selected}
                    if actual_sel == target_set:
                        selection_matched = True
                        break
                    # HDR/WGC color-shift fallback: if visual highlight reads [] (0 dice) yet UI 本回合得分
                    # cleanly jumped to match expected_turn_score with no red-invalid border, trust the score!
                    if not actual_sel and decision.expected_turn_score > 0:
                        cur_score = self._recognizer.read_turn_score(self)
                        cur_red = self._recognizer.has_red_invalid_selection(self.frame, state.active_dice)
                        if (
                            cur_score is not None
                            and cur_score > state.turn_score
                            and abs(cur_score - decision.expected_turn_score) <= 5
                            and not cur_red
                        ):
                            score_verified = True
                            self.log_info(
                                f"[选骰得分闭环确认] 高亮检测为空但实测得分={cur_score} 精确匹配目标 {decision.expected_turn_score}，确认选骰完成"
                            )
                            break
                    missing = sorted(target_set - actual_sel)
                    extra = sorted(actual_sel - target_set)
                    fix_idxs = extra + missing
                    if not fix_idxs:
                        break
                    self.log_info(
                        f"[选骰闭环校验] 实际选中={sorted(actual_sel)} != 目标={sorted(target_set)}，第{retry + 1}次补点 {fix_idxs}"
                    )
                    # On retries, slightly shift Y within the 3D die hitbox (0.470 / 0.452) and use longer hold
                    retry_y = 0.470 if retry == 0 else 0.452
                    fix_pts = [
                        (state.active_dice[i].center[0], retry_y)
                        for i in fix_idxs
                        if i < len(state.active_dice)
                    ]
                    self._actuator.select_dice(self, fix_pts, click_delay=0.22, down_time=0.065)
                    self.sleep(0.26 if is_pm else 0.20)
                    self._actuator.refresh_frame(self)

                # Final safety gate: skip redundant re-scan if retry loop already matched or score-verified!
                if not score_verified and not selection_matched:
                    final_dice = self._recognizer.detect_pips_from_frame(self.frame, include_dice_id=False)
                    if len(final_dice) == len(state.active_dice):
                        final_sel = {d.index for d in final_dice if d.selected}
                        need_gate = (
                            (final_sel != target_set and decision.action == ActionType.REROLL)
                            or (not final_sel and bool(target_set) and decision.action == ActionType.SETTLE)
                        )
                        if need_gate:
                            # Final score check before intercepting (handles HDR/color shift on last retry)
                            cur_score = self._recognizer.read_turn_score(self)
                            cur_red = self._recognizer.has_red_invalid_selection(self.frame, state.active_dice)
                            if not (
                                not final_sel
                                and cur_score is not None
                                and cur_score > state.turn_score
                                and decision.expected_turn_score > 0
                                and abs(cur_score - decision.expected_turn_score) <= 5
                                and not cur_red
                            ):
                                self._consecutive_select_failures += 1
                                msg = (
                                    f"[选骰安全拦截] 补点后实际选中={sorted(final_sel)} != 目标={sorted(target_set)} "
                                    f"(实测分={cur_score}, 目标分={decision.expected_turn_score}, 连续失败={self._consecutive_select_failures})，禁止盲目操作，等待下一帧重算"
                                )
                                if self._consecutive_select_failures % 3 == 0:
                                    self.log_error(msg + " — 已保存现场诊断截图")
                                    self._actuator.dump_diagnostic(
                                        self,
                                        reason="repeated_select_intercept",
                                        extra={
                                            "final_sel": sorted(final_sel),
                                            "target_set": sorted(target_set),
                                            "cur_score": cur_score,
                                            "expected_turn_score": decision.expected_turn_score,
                                            "failures": self._consecutive_select_failures,
                                        },
                                    )
                                else:
                                    self.log_info(msg)
                                return False

        # Closed-loop check: re-read live turn_score via dedicated 0-9 DigitRecognizer AND invalid-combo warning
        digit_score = None
        digit_conf = 0.0
        if getattr(self, "frame", None) is not None and self._recognizer._digit_recognizer.loaded:
            digit_score, digit_conf = self._recognizer._digit_recognizer.read_int(
                self.frame, BattleRegions.TURN_SCORE_VALUE, min_conf=0.52, ignore_left_icon=False
            )
        live_score = digit_score if (digit_score is not None and digit_conf >= 0.55) else _parse_int(_ocr_text(self, BattleRegions.TURN_SCORE_VALUE))
        # R9-a: 3<->5 cross-check against engine theoretical score (only when NOT high-confidence DigitRecognizer!)
        if (
            live_score is not None
            and digit_conf < 0.72
            and decision.expected_turn_score > 0
            and is_3_5_digit_confusion(live_score, decision.expected_turn_score)
        ):
            self.log_info(
                f"[3↔5得分防线] UI得分 {live_score} 与理论分 {decision.expected_turn_score} 呈3/5混淆，刷新复核"
            )
            self._actuator.refresh_frame(self)
            re_score = self._recognizer.read_turn_score(self)
            if re_score is not None and not is_3_5_digit_confusion(re_score, decision.expected_turn_score):
                live_score = re_score
            else:
                live_score = decision.expected_turn_score

        no_combo_hint = _ocr_text(self, BattleRegions.NO_COMBO_HINT)
        has_red_invalid = self._recognizer.has_red_invalid_selection(getattr(self, "frame", None), state.active_dice)
        # "当前未选中任何得分组合" is a ~1.5s fading toast: if live_score cleanly increased above state.turn_score
        # with no coral-red invalid border, the toast is stale from an earlier click and must NOT reject a valid pick!
        score_rose_cleanly = (
            live_score is not None
            and live_score > state.turn_score
            and not has_red_invalid
        )
        has_invalid_warning = has_red_invalid or (
            (("未选中任何得分组合" in no_combo_hint) or ("未选中" in no_combo_hint))
            and not score_rose_cleanly
        )
        # Note: under 灵药徽记, picking a single Elixir die deals direct damage with +0 score (valid GREEN highlight!),
        # so do NOT flag unchanged score as invalid when picking Elixir pip(s) without red border / warning!
        is_elixir_zero_score_pick = (
            state.core_badge == CoreBadgeArchetype.ELIXIR
            and state.elixir_pip is not None
            and any(state.active_dice[i].pip == state.elixir_pip for i in target_set if i < len(state.active_dice))
        )
        score_unchanged_after_new_pick = (
            bool(to_select)
            and (not is_elixir_zero_score_pick)
            and state.turn_score > 0
            and live_score is not None
            and live_score == state.turn_score
        )
        action = decision.action
        hot_kill_blocked = self._weather.require_hot_dice_to_kill and (not self._hot_dice_triggered)
        damage_cap_blocked = (
            self._weather.damage_cap_active and state.enemy_hp is not None and state.enemy_hp > 1600
        )
        settle_mult = compute_net_settle_multiplier(
            weather=self._weather,
            equipped_badge_ids=state.equipped_badge_ids,
            turn_number=state.turn_number,
            hot_dice_triggered=self._hot_dice_triggered,
            player_hp=state.player_hp,
            enemy_hp=state.enemy_hp,
            settle_mod_pct=state.settle_mod_pct,
        )
        effective_live_score = int(round(live_score * settle_mult)) if live_score is not None else None
        if (
            (not has_invalid_warning)
            and (not score_unchanged_after_new_pick)
            and (not hot_kill_blocked)
            and (not damage_cap_blocked)
            and effective_live_score is not None
            and state.enemy_hp is not None
            and effective_live_score >= state.enemy_hp
        ):
            action = ActionType.SETTLE
            if abs(settle_mult - 1.0) >= 0.01:
                self.log_info(
                    f"实测本回合得分 {live_score} (结算倍率 {settle_mult:.0%} -> 实际伤害 {effective_live_score}) >= 敌方HP {state.enemy_hp}，触发斩杀结算"
                )
            else:
                self.log_info(f"实测本回合得分 {live_score} >= 敌方HP {state.enemy_hp}，触发斩杀结算")

        # Self-healing: invalid combos either drop live_score to 0 (first roll), leave banked turn_score
        # unchanged after picking new dice, OR display "当前未选中任何得分组合".
        already_selected_valid = (
            (not has_invalid_warning)
            and (not click_indices)
            and bool(target_set)
            and (
                score_already_confirmed
                or all(state.active_dice[i].selected for i in target_set if i < len(state.active_dice))
            )
        )
        if (live_score == 0 and not already_selected_valid) or has_invalid_warning or score_unchanged_after_new_pick:
            if not self._hud_core_badge_confirmed:
                if self._recover_from_invalid_selection(state, decision):
                    return True
            self._consecutive_select_failures += 1
            if (has_invalid_warning or score_unchanged_after_new_pick) and click_indices:
                msg = (
                    f"检测到无效选骰 (live={live_score}, base={state.turn_score}, "
                    f"徽记锁定={CORE_BADGE_CN.get(state.core_badge, state.core_badge.value)}, 连续失败={self._consecutive_select_failures})，等待下一帧重新识别"
                )
            else:
                msg = (
                    f"选骰无效 (live={live_score}, hint={no_combo_hint or '无'}, 连续失败={self._consecutive_select_failures})，跳过本次操作等待下一帧重试"
                )
            if self._consecutive_select_failures % 3 == 0:
                self.log_error(msg + " — 已保存现场诊断截图")
                self._actuator.dump_diagnostic(
                    self,
                    reason="repeated_invalid_select",
                    extra={"live_score": live_score, "base_score": state.turn_score, "hint": no_combo_hint},
                )
            else:
                self.log_info(msg)
            return False

        self._consecutive_select_failures = 0
        # Update per-turn trackers on valid selection
        self._turn_trackers.select_count += 1
        self._turn_trackers.is_first_roll_of_turn = False
        for idx in target_set:
            if idx < len(state.active_dice):
                self._turn_trackers.picked_pips_mask |= 1 << state.active_dice[idx].pip
        if len(target_set) >= 4:
            self._turn_trackers.first_4plus_used = True
        if len(target_set) <= 2:
            self._turn_trackers.first_2minus_used = True
        if "个" in decision.reason:
            self._turn_trackers.first_triple_used = True
        if "顺子" in decision.reason and len(target_set) >= 4:
            self._turn_trackers.first_4straight_used = True
        if decision.reason.count("对子") >= 2:
            self._turn_trackers.first_2pairs_used = True
        if state.core_badge == CoreBadgeArchetype.DANCE and len(target_set) >= 5:
            self._turn_trackers.dance_l3_used = True
        if state.core_badge == CoreBadgeArchetype.ELIXIR and state.elixir_pip is not None:
            elix_cnt = sum(
                1 for idx in target_set if idx < len(state.active_dice) and state.active_dice[idx].pip == state.elixir_pip
            )
            self._turn_trackers.elixir_triggers_used += elix_cnt
        if state.core_badge == CoreBadgeArchetype.FLAME and not state.blazing_state:
            heat_cap = 7 if state.core_badge_level >= 3 else 8
            for idx in target_set:
                if idx < len(state.active_dice):
                    did = state.active_dice[idx].dice_id
                    if did == 80893022:
                        self._turn_trackers.heat_energy = min(float(heat_cap), self._turn_trackers.heat_energy + 2.0)
                    elif did in (80893025, 80893019):
                        self._turn_trackers.heat_energy = min(float(heat_cap), self._turn_trackers.heat_energy + 1.0)

        if action == ActionType.SETTLE:
            self.log_info(f"执行结算: {decision.reason} (UI得分={live_score})")
            self._actuator.click_settle(self)
            self._hot_dice_triggered = False
            self._turn_banked_score = 0
            self._turn_trackers.prev_turn_busted = False
            if state.core_badge == CoreBadgeArchetype.FLAME and state.blazing_state:
                self._turn_trackers.heat_energy = 0.0
            full_pool = self._session_dice_pool or self._equipped_dice_pool
            self._remaining_dice_pool = list(full_pool) if full_pool else []
        else:
            self._turn_banked_score = live_score if live_score is not None else decision.expected_turn_score
            if state.core_badge == CoreBadgeArchetype.FLAME and not state.blazing_state:
                heat_cap = 7 if state.core_badge_level >= 3 else 8
                self._turn_trackers.heat_energy = min(float(heat_cap), self._turn_trackers.heat_energy + 1.0)
            if len(target_set) == len(state.active_dice):
                self._hot_dice_triggered = True
                self._turn_trackers.walkman_used = True
                self._turn_trackers.camera_active = True
                full_pool = self._session_dice_pool or self._equipped_dice_pool
                self._remaining_dice_pool = list(full_pool) if full_pool else []
            else:
                rem_after = len(state.active_dice) - len(target_set)
                if rem_after == 1 and 80895020 in (state.equipped_badge_ids or ()):
                    self._turn_trackers.fool_ship_used_in_battle = True
                self._subtract_from_remaining_pool(state, target_set)
            self.log_info(f"执行重投: {decision.reason} (UI得分={live_score})")
            self._actuator.click_reroll(self)
            # Wait briefly for reroll animation to begin so next tick does not double-click reroll
            self.sleep(0.55)
        return True

    def _recover_from_invalid_selection(self, state, failed_decision) -> bool:
        """When UI rejects a combo (live_score == 0 or unchanged, e.g. 3-of-a-kind under 聚响/共舞),
        automatically try FATE (standard triples) first, then RESONANCE / DANCE, and verify live score!"""
        solver = self._get_solver()
        cur_selected = set(failed_decision.select_indices)

        # Always try FATE (standard 3-of-a-kind) BEFORE restrictive badges like DANCE/RESONANCE!
        for alt_badge in (CoreBadgeArchetype.FATE, CoreBadgeArchetype.RESONANCE, CoreBadgeArchetype.DANCE):
            if alt_badge == state.core_badge or alt_badge in self._tried_alt_badges:
                continue
            alt_state = type(state)(
                phase=state.phase,
                player_hp=state.player_hp,
                enemy_hp=state.enemy_hp,
                turn_score=state.turn_score,
                kept_dice_count=state.kept_dice_count,
                active_dice=state.active_dice,
                core_badge=alt_badge,
                is_speed_2x=state.is_speed_2x,
                weather=state.weather,
            )
            alt_dec = solver.decide(alt_state)
            if alt_dec.action not in (ActionType.REROLL, ActionType.SETTLE):
                continue
            # If DP chose a universal single 1/5 while probing an alternative badge, prefer a badge-signature
            # combo (pair for RESONANCE, 3/4-straight for DANCE, triple for FATE) so live UI score proves the badge!
            is_univ_single = (
                len(alt_dec.select_indices) == 1
                and state.active_dice[alt_dec.select_indices[0]].pip in (1, 5)
            )
            if is_univ_single:
                alt_choices = self._scoring.enumerate_choices(
                    state.active_dice, core_badge=alt_badge, weather=state.weather
                )
                sig_choice = None
                for ch in alt_choices:
                    if alt_badge == CoreBadgeArchetype.RESONANCE and any(lbl.startswith("对子") for lbl in ch.combo_labels):
                        sig_choice = ch
                        break
                    if alt_badge == CoreBadgeArchetype.DANCE and any("顺子" in lbl for lbl in ch.combo_labels):
                        sig_choice = ch
                        break
                    if alt_badge == CoreBadgeArchetype.FATE and any("个" in lbl for lbl in ch.combo_labels):
                        sig_choice = ch
                        break
                if sig_choice is not None and set(sig_choice.die_indices) != cur_selected:
                    alt_dec = BattleDecision(
                        action=ActionType.REROLL,
                        select_indices=sig_choice.die_indices,
                        expected_turn_score=state.turn_score + sig_choice.gain_score,
                        reason=f"试探[{ '+'.join(sig_choice.combo_labels) }](+{sig_choice.gain_score})",
                    )
            if set(alt_dec.select_indices) == cur_selected:
                continue

            self._tried_alt_badges.add(alt_badge)
            target_set = set(alt_dec.select_indices)
            delta = sorted(cur_selected - target_set) + sorted(target_set - cur_selected)
            if delta:
                centers = [state.active_dice[i].center for i in delta if i < len(state.active_dice)]
                self._actuator.select_dice(self, centers, click_delay=0.18)
                self.sleep(0.25)
                self._actuator.refresh_frame(self)

            new_score = self._recognizer.read_turn_score(self)
            new_hint = _ocr_text(self, BattleRegions.NO_COMBO_HINT)
            score_ok = (new_score is not None and new_score > state.turn_score) if state.turn_score > 0 else (new_score is not None and new_score > 0)
            if score_ok and "未选中" not in new_hint:
                # Never lock into restrictive DANCE/RESONANCE solely from universal single-1 / single-5 picks,
                # and never overwrite specialized badges (ELIXIR/FLAME/SLEEPLESS/DEEP_ROCK) from a generic fallback!
                is_single_only = len(alt_dec.select_indices) == 1 and state.active_dice[alt_dec.select_indices[0]].pip in (1, 5)
                alt_cn = CORE_BADGE_CN.get(alt_badge, alt_badge.value)
                is_special_current = self._detected_core_badge in (
                    CoreBadgeArchetype.ELIXIR,
                    CoreBadgeArchetype.FLAME,
                    CoreBadgeArchetype.SLEEPLESS,
                    CoreBadgeArchetype.DEEP_ROCK,
                )
                if not is_special_current and not (is_single_only and alt_badge in (CoreBadgeArchetype.DANCE, CoreBadgeArchetype.RESONANCE)):
                    self._detected_core_badge = alt_badge
                    self._tried_alt_badges.clear()
                    self.info_set("识别核心徽记", alt_cn)
                self.log_info(
                    f"自动纠偏成功！匹配 [{alt_cn}]，新得分={new_score}，执行: {alt_dec.reason}"
                )
                action = alt_dec.action
                rec_mult = compute_net_settle_multiplier(
                    weather=self._weather,
                    equipped_badge_ids=state.equipped_badge_ids,
                    turn_number=state.turn_number,
                    hot_dice_triggered=self._hot_dice_triggered,
                    player_hp=state.player_hp,
                    enemy_hp=state.enemy_hp,
                    settle_mod_pct=state.settle_mod_pct,
                )
                if state.enemy_hp is not None and int(round(new_score * rec_mult)) >= state.enemy_hp:
                    action = ActionType.SETTLE
                if action == ActionType.SETTLE:
                    self._actuator.click_settle(self)
                else:
                    self._actuator.click_reroll(self)
                    self.sleep(0.55)
                return True
            cur_selected = target_set

        return False
