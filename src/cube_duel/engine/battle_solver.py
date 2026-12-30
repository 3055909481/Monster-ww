# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Expected-value and risk-aware BattleSolver for FateDice (Farkle-style) combat."""
import math
from typing import Dict, Optional, Tuple

from .dp_solver import (
    DpTableBank,
    evaluate_remaining_dice_exact,
    has_nonuniform_or_special_reroll,
    nonuniform_pool_ev_lift,
)
from .models import (
    ActionType,
    BattleDecision,
    BattlePhase,
    BattleState,
    ComboChoice,
    CoreBadgeArchetype,
    TurnTrackers,
    WeatherModifiers,
)
from .scoring import ScoringEngine

# Exact Farkle bust probability P(bust | k fair 6-sided dice) for standard rules:
# k=1: 4/6 = 0.6667, k=2: 16/36 = 0.4444, k=3: 60/216 = 0.2778,
# k=4: 204/1296 = 0.1574, k=5: 600/7776 = 0.0772, k=6: 1080/46656 = 0.0231
STANDARD_BUST_PROB: Dict[int, float] = {
    1: 0.6667,
    2: 0.4444,
    3: 0.2778,
    4: 0.1574,
    5: 0.0772,
    6: 0.0231,
}

# Calibrated per-roll expected score gain (tighter k=4..5 margin prevents "single-1 spam" over real pairs/triples)
STANDARD_NEXT_ROLL_EV: Dict[int, float] = {
    1: 75.0,
    2: 130.0,
    3: 195.0,
    4: 270.0,
    5: 350.0,
    6: 560.0,
}

# Risk profile multipliers on continuation EV:
# <1.0 = more conservative (settle earlier), >1.0 = more aggressive (reroll more)
RISK_PROFILE_FACTOR: Dict[str, float] = {
    "conservative": 0.85,
    "balanced": 1.00,
    "aggressive": 1.18,
}

# Safety bank thresholds per risk profile when rolling 1 or 2 dice
SETTLE_FLOOR: Dict[str, int] = {
    "conservative": 250,
    "balanced": 350,
    "aggressive": 500,
}


# Smooth DP risk profile multipliers applied to continuation EV:
# <1.0 = more conservative (settle earlier), 1.0 = exact Bellman EV, >1.0 = more aggressive
DP_RISK_MULT: Dict[str, float] = {
    "conservative": 0.93,
    "balanced": 1.00,
    "aggressive": 1.06,
}


def compute_net_settle_multiplier(
    weather: Optional[WeatherModifiers] = None,
    equipped_badge_ids: Tuple[int, ...] = (),
    turn_number: int = 1,
    hot_dice_triggered: bool = False,
    player_hp: Optional[int] = None,
    enemy_hp: Optional[int] = None,
    settle_mod_pct: Optional[float] = None,
) -> float:
    """Compute the additive settle-time score multiplier (applied when clicking 结算).

    Matches verified FateDice settlement mechanics (e.g. 丰饶·XII -30% + 气泡陷阱 +10% = -20% -> 0.80x).
    When `settle_mod_pct` is directly OCR'd from the 结算 button badge (-30%/-20%/+10%), prefer it as ground truth.
    """
    if settle_mod_pct is not None:
        return max(0.10, 1.0 + float(settle_mod_pct))

    mod = 0.0
    w = weather or WeatherModifiers()
    if w.early_turns_penalty and turn_number <= 2:
        mod -= w.early_turns_penalty_pct if w.early_turns_penalty_pct > 0.0 else 0.30
    if w.odd_turn_penalty and turn_number % 2 == 1:
        mod -= w.odd_turn_penalty_pct if w.odd_turn_penalty_pct > 0.0 else 0.15
    if w.no_hot_dice_penalty_pct > 0.0 and not hot_dice_triggered:
        mod -= w.no_hot_dice_penalty_pct

    badge_set = set(equipped_badge_ids or ())
    if 80895027 in badge_set and turn_number <= 2:  # 气泡陷阱: 前两回合分数+10% (结算时叠加)
        mod += 0.10
    if 80895016 in badge_set and player_hp is not None and enemy_hp is not None and player_hp < enemy_hp:
        mod += 0.10
    return max(0.10, 1.0 + mod)


class BattleSolver:
    """Decides which dice subset to select and whether to REROLL or SETTLE."""

    def __init__(
        self,
        scoring_engine: Optional[ScoringEngine] = None,
        risk_profile: str = "balanced",
        use_dp: bool = True,
    ):
        self.scoring = scoring_engine or ScoringEngine()
        self.risk_profile = risk_profile if risk_profile in RISK_PROFILE_FACTOR else "balanced"
        self._dp = DpTableBank.get_default() if use_dp else None
        self.use_dp = bool(use_dp and self._dp is not None and self._dp.loaded)

    def _bust_prob(self, k: int, core_badge: CoreBadgeArchetype) -> float:
        k = max(1, min(6, k))
        if core_badge == CoreBadgeArchetype.RESONANCE:
            # Exact bust prob for 聚响徽记 (pairs + 1/5 score; k>=5 is 0% bust!)
            return {1: 0.6667, 2: 0.3333, 3: 0.1111, 4: 0.0185, 5: 0.0, 6: 0.0}[k]
        if core_badge == CoreBadgeArchetype.DANCE:
            # Exact bust prob for 共舞徽记 (3-straights + 1/5 score; k=2 is 16/36 = 0.4444!)
            return {1: 0.6667, 2: 0.4444, 3: 0.2685, 4: 0.1512, 5: 0.0815, 6: 0.0428}[k]
        return STANDARD_BUST_PROB[k]

    def _next_ev(self, k: int, core_badge: CoreBadgeArchetype) -> float:
        k = max(1, min(6, k))
        base = STANDARD_NEXT_ROLL_EV[k]
        if core_badge == CoreBadgeArchetype.DEEP_ROCK:
            return base * 1.20
        if core_badge == CoreBadgeArchetype.RESONANCE:
            return base * 1.12
        if core_badge == CoreBadgeArchetype.DANCE:
            return base * (0.82 if k <= 2 else 1.12)
        return base

    def _settle_effective_score(
        self,
        projected_score: int,
        equipped_badge_ids: Tuple[int, ...],
        core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
        core_badge_level: int = 3,
        benefit_marks: int = 0,
        remaining_dice: int = -1,
        picked_pips_mask: int = 0,
        walkman_used: bool = False,
        weather: Optional[WeatherModifiers] = None,
        turn_number: int = 1,
        hot_dice_triggered: bool = False,
        player_hp: Optional[int] = None,
        enemy_hp: Optional[int] = None,
        settle_mod_pct: Optional[float] = None,
    ) -> Tuple[int, int, float]:
        """Compute (effective_settle_score, hot_dice_bonus, bust_keep_ratio) from Collectibles, Core Badge & Weather."""
        bonus = 0
        hot_bonus = 0
        bust_keep = 0.0
        badge_set = set(equipped_badge_ids or ())
        # 不夜徽记 L3: 分数结算时，每激活1个收益标记额外造成50点伤害
        if core_badge == CoreBadgeArchetype.SLEEPLESS and core_badge_level >= 3 and benefit_marks > 0:
            bonus += benefit_marks * 50
        # 含虫琥珀 (80895014): 结算时正好剩余3枚方块未选取 +150
        if 80895014 in badge_set and remaining_dice == 3:
            bonus += 150
        # 奇偶结算三件套: 萃能晶体(80895007) 奇偶都有+100 / 棱镜碎片(80895008) 全奇+120 / 晶体阵列(80895009) 全偶+200
        if picked_pips_mask:
            has_odd = bool(picked_pips_mask & ((1 << 1) | (1 << 3) | (1 << 5)))
            has_even = bool(picked_pips_mask & ((1 << 2) | (1 << 4) | (1 << 6)))
            if 80895007 in badge_set and has_odd and has_even:
                bonus += 100
            if 80895008 in badge_set and has_odd and not has_even:
                bonus += 120
            if 80895009 in badge_set and has_even and not has_odd:
                bonus += 200
        # 随身听 (80895023): 连击时额外获得当前得分的 10% (每回合限1次)
        if 80895023 in badge_set and not walkman_used and projected_score > 0:
            hot_bonus += int(round(projected_score * 0.10))
        for b_id in dict.fromkeys(equipped_badge_ids or ()):
            b = self.scoring.rules.badges.get(b_id)
            if not b or not b.effect_spec:
                continue
            es = b.effect_spec
            if es.settle_low_threshold > 0 and projected_score < es.settle_low_threshold:
                bonus += es.settle_low_bonus
            if es.settle_high_threshold > 0 and projected_score > es.settle_high_threshold:
                bonus += int(round(projected_score * es.settle_high_mult))
            hot_bonus += es.hot_dice_bonus
            bust_keep = max(bust_keep, es.bust_keep_ratio)
        settle_mult = compute_net_settle_multiplier(
            weather=weather,
            equipped_badge_ids=equipped_badge_ids,
            turn_number=turn_number,
            hot_dice_triggered=hot_dice_triggered,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
            settle_mod_pct=settle_mod_pct,
        )
        eff_total = int(round((projected_score + bonus) * settle_mult))
        return eff_total, hot_bonus, bust_keep

    def evaluate_reroll_vs_settle(
        self,
        projected_score: int,
        remaining_dice: int,
        core_badge: CoreBadgeArchetype,
        enemy_hp: Optional[int] = None,
        player_hp: Optional[int] = None,
        weather: Optional[WeatherModifiers] = None,
        equipped_badge_ids: Tuple[int, ...] = (),
        hot_dice_triggered: bool = False,
        core_badge_level: int = 3,
        blazing_state: bool = False,
        benefit_marks: int = 0,
        picked_pips_mask: int = 0,
        turn_trackers: Optional[TurnTrackers] = None,
        turn_number: int = 1,
        settle_mod_pct: Optional[float] = None,
    ) -> Tuple[ActionType, float, str]:
        """Compare settling `projected_score` now vs rerolling `remaining_dice`."""
        w = weather or WeatherModifiers()
        tr = turn_trackers or TurnTrackers()
        settle_mult = compute_net_settle_multiplier(
            weather=w,
            equipped_badge_ids=equipped_badge_ids,
            turn_number=turn_number,
            hot_dice_triggered=hot_dice_triggered,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
            settle_mod_pct=settle_mod_pct,
        )
        eff_settle, hot_bonus, bust_keep = self._settle_effective_score(
            projected_score,
            equipped_badge_ids,
            core_badge,
            core_badge_level,
            benefit_marks,
            remaining_dice=remaining_dice,
            picked_pips_mask=picked_pips_mask,
            walkman_used=tr.walkman_used,
            weather=w,
            turn_number=turn_number,
            hot_dice_triggered=hot_dice_triggered,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
            settle_mod_pct=settle_mod_pct,
        )
        hot_kill_blocked = w.require_hot_dice_to_kill and (not hot_dice_triggered)

        # 1. Lethal strike always settles immediately (unless 倾覆·Ⅱ requires Hot Dice first or 律令·Ⅶ caps damage!)
        damage_capped_below_lethal = w.damage_cap_active and enemy_hp is not None and enemy_hp > 1600
        if (
            not hot_kill_blocked
            and not damage_capped_below_lethal
            and enemy_hp is not None
            and enemy_hp > 0
            and eff_settle >= enemy_hp
            and projected_score >= w.min_settle_score
        ):
            return (
                ActionType.SETTLE,
                float(eff_settle),
                f"斩杀结算 ({eff_settle} >= 敌方HP {enemy_hp})",
            )

        # 1b. 倾覆·Ⅱ (需连击斩杀): when enemy is already at/below lethal range (e.g. 1 HP) and Hot Dice
        # has NOT been triggered this turn, settling deals 0 kill progress -> MUST keep rerolling for Hot Dice!
        if hot_kill_blocked and enemy_hp is not None and enemy_hp > 0 and eff_settle >= enemy_hp:
            if remaining_dice == 0:
                return (
                    ActionType.REROLL,
                    float(eff_settle + 1200.0),
                    f"倾覆·Ⅱ 触发全消连击解锁斩杀！(当前{projected_score}, 敌方HP {enemy_hp})",
                )
            push_ev = float(eff_settle + 420.0 - remaining_dice * 45.0)
            return (
                ActionType.REROLL,
                push_ev,
                f"倾覆·Ⅱ 未连击无法斩杀(敌方HP {enemy_hp})，继续重投冲全消连击 (剩{remaining_dice}骰)",
            )

        # 1c. 律令·Ⅶ (单次伤害封顶): stop risking bust once turn score is already huge
        if w.damage_cap_active and eff_settle >= 1600 and remaining_dice >= 1 and projected_score >= w.min_settle_score:
            return (ActionType.SETTLE, float(eff_settle), f"律令·Ⅶ 单次伤害封顶，高分稳健结算 ({eff_settle})")

        # Exact Bellman DP path (V3 P1/P3)
        if self.use_dp and self._dp is not None and remaining_dice <= 6:
            return self._evaluate_dp(
                projected_score=projected_score,
                remaining_dice=remaining_dice,
                core_badge=core_badge,
                core_badge_level=core_badge_level,
                blazing_state=blazing_state,
                eff_settle=eff_settle,
                hot_bonus=hot_bonus,
                bust_keep=bust_keep,
                enemy_hp=enemy_hp,
                player_hp=player_hp,
                weather=w,
                equipped_badge_ids=equipped_badge_ids,
                turn_trackers=tr,
                settle_mult=settle_mult,
            )

        # Fallback heuristic path (used when >6 dice e.g. 丰饶·V or dp_tables.npz unavailable)
        if remaining_dice == 0:
            p_bust = self._bust_prob(6, core_badge)
            next_ev = self._next_ev(6, core_badge)
            hot_total = projected_score + hot_bonus
            ev_reroll = (1.0 - p_bust) * (hot_total + next_ev) + p_bust * (hot_total * bust_keep)
            if w.reroll_halve_risk:
                ev_reroll = (1.0 - p_bust) * (hot_total * 0.85 + next_ev)
            if eff_settle >= 2200 and self.risk_profile == "conservative":
                return (ActionType.SETTLE, float(eff_settle), f"保守模式高分止盈 ({eff_settle})")
            return (ActionType.REROLL, ev_reroll, f"全消连击重投 (当前{projected_score}, 期望{ev_reroll:.0f})")

        p_bust = self._bust_prob(remaining_dice, core_badge)
        next_ev = self._next_ev(remaining_dice, core_badge)
        risk_mult = RISK_PROFILE_FACTOR[self.risk_profile]

        if w.high_bust_penalty:
            risk_mult *= 0.72
        if w.reroll_halve_risk:
            risk_mult *= 0.75
        if w.select_self_damage:
            risk_mult *= 0.80

        if player_hp is not None and enemy_hp is not None and player_hp <= 450 and enemy_hp > player_hp + 400:
            risk_mult *= 1.15

        carry_score = projected_score * 0.85 if w.reroll_halve_risk else float(projected_score)
        bust_cost = 500.0 * p_bust if w.high_bust_penalty else 0.0
        bust_salvage = p_bust * (projected_score * bust_keep)
        ev_reroll = (1.0 - p_bust) * (carry_score + next_ev * risk_mult) + bust_salvage - bust_cost
        ev_settle = 0.0 if projected_score < w.min_settle_score else float(eff_settle)

        if ev_settle <= 0.0:
            reason = (
                f"未达最低结算分({projected_score} < {w.min_settle_score})，必须继续重投"
                if w.min_settle_score > 0
                else "得分为0，继续重投"
            )
            return (ActionType.REROLL, ev_reroll, reason)

        if remaining_dice == 1 and eff_settle >= max(SETTLE_FLOOR[self.risk_profile], w.min_settle_score):
            return (ActionType.SETTLE, ev_settle, f"剩1骰高空掷风险，止盈结算 ({eff_settle})")

        if ev_reroll > ev_settle:
            return (
                ActionType.REROLL,
                ev_reroll,
                f"剩{remaining_dice}骰重投期望更高 ({ev_reroll:.0f} > 结算{eff_settle})",
            )
        return (
            ActionType.SETTLE,
            ev_settle,
            f"剩{remaining_dice}骰结算更优 ({eff_settle} >= 重投期望{ev_reroll:.0f})",
        )

    def _evaluate_dp(
        self,
        projected_score: int,
        remaining_dice: int,
        core_badge: CoreBadgeArchetype,
        core_badge_level: int,
        blazing_state: bool,
        eff_settle: int,
        hot_bonus: int,
        bust_keep: float,
        enemy_hp: Optional[int],
        player_hp: Optional[int],
        weather: WeatherModifiers,
        equipped_badge_ids: Tuple[int, ...] = (),
        turn_trackers: Optional[TurnTrackers] = None,
        settle_mult: float = 1.0,
    ) -> Tuple[ActionType, float, str]:
        assert self._dp is not None
        dp = self._dp
        tr = turn_trackers or TurnTrackers()
        badge_set = set(equipped_badge_ids or ())
        eff_k = 6 if remaining_dice == 0 else remaining_dice
        p_bust = dp.bust_prob(eff_k, core_badge, core_badge_level, blazing_state)

        # Hot Dice carry score + reroll-triggered Collectible bonuses (愚人之船 / 虹色糖果 / 静滞外壳)
        extra_hot = hot_bonus + (450 if (remaining_dice == 0 and dp.has_built_in_hot_bonus(core_badge, core_badge_level)) else 0)
        reroll_bonus = 0
        if 80895020 in badge_set and remaining_dice == 1 and not tr.fool_ship_used_in_battle:  # 愚人之船: 剩1骰投掷+450
            reroll_bonus += 450
        if 80895021 in badge_set:  # 虹色糖果: 每次投掷+30
            reroll_bonus += 30
        if 80895031 in badge_set and blazing_state:  # 静滞外壳: 炽炎重投+75
            reroll_bonus += 75
        carry = float(projected_score + (extra_hot if remaining_dice == 0 else 0) + reroll_bonus)

        # Exact Bellman continuation value (with 焚燃·Ⅲ 30% halving branch)
        if weather.reroll_halve_risk:
            raw_r = (
                0.70 * dp.roll_ev(carry, eff_k, core_badge, core_badge_level, blazing_state)
                + 0.30 * dp.roll_ev(carry * 0.5, eff_k, core_badge, core_badge_level, blazing_state)
            )
        else:
            raw_r = dp.roll_ev(carry, eff_k, core_badge, core_badge_level, blazing_state)

        # 律令·Ⅶ: cap continuation value at damage cap so DP naturally stops risking bust near cap
        if weather.damage_cap_active:
            raw_r = min(raw_r, 1650.0)

        # Add salvage value (噩梦泳圈) & subtract weather HP penalties
        hp_weight = 1.35 if (player_hp is not None and player_hp <= 1200) else 1.0
        # Scale continuation raw score by net settle multiplier (e.g. 丰饶·XII -30% -> 0.70x)
        # Note: on 40110 (no_hot_dice_penalty_pct), triggering Hot Dice removes the penalty!
        cont_mult = 1.0 if (remaining_dice == 0 and weather.no_hot_dice_penalty_pct > 0.0 and settle_mult < 1.0) else settle_mult
        bust_salvage = p_bust * carry * bust_keep * cont_mult
        bust_cost = (500.0 * p_bust * hp_weight) if weather.high_bust_penalty else 0.0
        self_dmg_cost = (110.0 * (1.0 - p_bust) * hp_weight) if weather.select_self_damage else 0.0

        risk_mult = DP_RISK_MULT[self.risk_profile]
        if player_hp is not None and enemy_hp is not None and player_hp <= 450 and enemy_hp > player_hp + 400:
            risk_mult *= 1.08

        ev_reroll = (raw_r * cont_mult + bust_salvage - bust_cost - self_dmg_cost) * risk_mult

        if remaining_dice == 0:
            if eff_settle >= 2400 and self.risk_profile == "conservative":
                return (ActionType.SETTLE, float(eff_settle), f"保守模式高分止盈 ({eff_settle})")
            return (ActionType.REROLL, ev_reroll, f"DP全消连击重投 (当前{projected_score}, 期望{ev_reroll:.0f})")

        capped_settle = min(eff_settle, 1600) if weather.damage_cap_active else eff_settle
        ev_settle = 0.0 if projected_score < weather.min_settle_score else float(capped_settle)
        if ev_settle <= 0.0:
            reason = (
                f"未达最低结算分({projected_score} < {weather.min_settle_score})，必须继续重投"
                if weather.min_settle_score > 0
                else "得分为0，继续重投"
            )
            return (ActionType.REROLL, ev_reroll, reason)

        if ev_reroll > ev_settle:
            return (
                ActionType.REROLL,
                ev_reroll,
                f"DP剩{remaining_dice}骰重投更优 (期望{ev_reroll:.0f} > 结算{eff_settle})",
            )
        return (
            ActionType.SETTLE,
            ev_settle,
            f"DP剩{remaining_dice}骰结算更优 (结算{eff_settle} >= 期望{ev_reroll:.0f})",
        )

    def decide(self, state: BattleState) -> BattleDecision:
        if state.phase == BattlePhase.PLAYER_ROLL:
            return BattleDecision(action=ActionType.ROLL, reason="我方回合初始投掷")

        if state.phase != BattlePhase.PLAYER_SELECT:
            return BattleDecision(action=ActionType.WAIT, reason=f"非操作阶段: {state.phase.value}")

        w = state.weather or WeatherModifiers()
        choices = self.scoring.enumerate_choices(
            state.active_dice,
            core_badge=state.core_badge,
            elixir_pip=state.elixir_pip,
            weather=w,
            equipped_badge_ids=state.equipped_badge_ids,
            blazing_state=state.blazing_state,
            benefit_marks=state.benefit_marks,
            player_hp=state.player_hp,
            core_badge_level=state.core_badge_level,
            turn_trackers=state.turn_trackers,
            turn_number=state.turn_number,
            enemy_hp=state.enemy_hp,
        )
        if not choices:
            return BattleDecision(action=ActionType.WAIT, reason="当前无合法得分组合（等待空掷判定）")

        best_decision: Optional[BattleDecision] = None
        best_value = -1e9
        ranked_candidates = []

        # Anti-"single-1 spam": outside 深岩徽记, if a clean multi-die combo exists (pair/triple/straight),
        # penalize bare single-die 单1/单5 picks so we bank real combos instead of gambling on 1 extra die!
        min_strong_gain = 100 if state.core_badge == CoreBadgeArchetype.RESONANCE else 200
        has_clean_strong_combo = any(
            len(c.die_indices) >= 2
            and c.gain_score >= min_strong_gain
            and not any(state.active_dice[i].debuffed or (state.active_dice[i].pip in w.penalized_pips) for i in c.die_indices)
            for c in choices
        )

        for choice in choices:
            projected = state.turn_score + choice.gain_score
            picked_set = set(choice.die_indices)
            rem_dice = [d for d in state.active_dice if d.index not in picked_set]
            rem_ids = [d.dice_id for d in rem_dice if d.dice_id]
            dark_gold_active_in_rem = (not state.hot_dice_triggered) and (80893009 in rem_ids)

            # Special-die 1-die zero-bust guarantee:
            # 钻石方块·一 (80893027, benefit_marks>=2) or 深黄方块 (80893035, pip in 1/5) -> safe 1-die reroll!
            safe_one_die = (
                choice.remaining_dice == 1
                and (
                    (80893027 in rem_ids and state.benefit_marks >= 2)
                    or any(d.dice_id == 80893035 and d.pip in (1, 5) for d in rem_dice)
                )
            )
            # 聚响徽记 + 暗金方块 (80893009, before Hot Dice):
            # Leaving Dark Gold + 1 other die (remaining_dice == 2) GUARANTEES a pair -> 0% bust + 100% Hot Dice!
            guaranteed_dg_hot_dice = (
                state.core_badge == CoreBadgeArchetype.RESONANCE
                and choice.remaining_dice == 2
                and dark_gold_active_in_rem
            )
            # Leaving Dark Gold + >=2 other dice (remaining_dice >= 3) under RESONANCE -> 0% bust (guaranteed pair)!
            guaranteed_dg_no_bust = (
                state.core_badge == CoreBadgeArchetype.RESONANCE
                and choice.remaining_dice >= 3
                and dark_gold_active_in_rem
            )
            # 聚响徽记 + >=2 黑曜方块 left at remaining_dice == 2 -> ~50%+ direct pair Hot Dice, very low bust!
            obsidian_pair_two_dice = (
                state.core_badge == CoreBadgeArchetype.RESONANCE
                and choice.remaining_dice == 2
                and rem_ids.count(80893010) >= 2
            )

            eff_remaining = 3 if safe_one_die else choice.remaining_dice

            choice_pips_mask = state.turn_trackers.picked_pips_mask
            for idx in choice.die_indices:
                choice_pips_mask |= 1 << state.active_dice[idx].pip

            action, value, reason = self.evaluate_reroll_vs_settle(
                projected_score=projected,
                remaining_dice=eff_remaining,
                core_badge=state.core_badge,
                enemy_hp=state.enemy_hp,
                player_hp=state.player_hp,
                weather=w,
                equipped_badge_ids=state.equipped_badge_ids,
                hot_dice_triggered=state.hot_dice_triggered,
                core_badge_level=state.core_badge_level,
                blazing_state=state.blazing_state,
                benefit_marks=state.benefit_marks,
                picked_pips_mask=choice_pips_mask,
                turn_trackers=state.turn_trackers,
                turn_number=state.turn_number,
                settle_mod_pct=state.settle_mod_pct,
            )
            settle_mult_choice = compute_net_settle_multiplier(
                weather=w,
                equipped_badge_ids=state.equipped_badge_ids,
                turn_number=state.turn_number,
                hot_dice_triggered=state.hot_dice_triggered,
                player_hp=state.player_hp,
                enemy_hp=state.enemy_hp,
                settle_mod_pct=state.settle_mod_pct,
            )
            eff_settle_proj, hot_b_proj, bust_keep_proj = self._settle_effective_score(
                projected,
                state.equipped_badge_ids,
                state.core_badge,
                state.core_badge_level,
                state.benefit_marks,
                remaining_dice=choice.remaining_dice,
                picked_pips_mask=choice_pips_mask,
                walkman_used=state.turn_trackers.walkman_used,
                weather=w,
                turn_number=state.turn_number,
                hot_dice_triggered=state.hot_dice_triggered,
                player_hp=state.player_hp,
                enemy_hp=state.enemy_hp,
                settle_mod_pct=state.settle_mod_pct,
            )
            is_lethal = (
                (not (w.require_hot_dice_to_kill and not state.hot_dice_triggered))
                and (not (w.damage_cap_active and state.enemy_hp is not None and state.enemy_hp > 1600))
                and state.enemy_hp is not None
                and state.enemy_hp > 0
                and eff_settle_proj >= state.enemy_hp
                and projected >= w.min_settle_score
            )

            # P4: Exact per-die face_probs enumeration for 1..3 remaining dice when special/non-uniform dice
            # or reachable lethal window is active!
            exact_bust_display = (
                self._dp.bust_prob(
                    6 if choice.remaining_dice == 0 else choice.remaining_dice,
                    state.core_badge,
                    state.core_badge_level,
                    state.blazing_state,
                )
                if (self.use_dp and self._dp is not None and choice.remaining_dice <= 6)
                else self._bust_prob(6 if choice.remaining_dice == 0 else choice.remaining_dice, state.core_badge)
            )
            used_exact_enum = False
            reachable_lethal = (
                not is_lethal
                and state.enemy_hp is not None
                and 0 < (state.enemy_hp - eff_settle_proj) <= 900
                and not w.damage_cap_active
                and not (w.require_hot_dice_to_kill and not state.hot_dice_triggered)
            )
            if (
                self.use_dp
                and self._dp is not None
                and not is_lethal
                and 1 <= len(rem_dice) <= 3
                and (
                    reachable_lethal
                    or has_nonuniform_or_special_reroll(
                        rem_dice,
                        self.scoring.rules,
                        state.core_badge,
                        state.elixir_pip,
                        state.benefit_marks,
                        state.hot_dice_triggered,
                    )
                )
            ):
                badge_set = set(state.equipped_badge_ids or ())
                reroll_b = 0
                if 80895020 in badge_set and len(rem_dice) == 1 and not state.turn_trackers.fool_ship_used_in_battle:
                    reroll_b += 450
                if 80895021 in badge_set:
                    reroll_b += 30
                if 80895031 in badge_set and state.blazing_state:
                    reroll_b += 75
                carry_ex = float(projected + reroll_b)
                raw_lethal_hp = (
                    int(math.ceil(state.enemy_hp / settle_mult_choice))
                    if (state.enemy_hp is not None and state.enemy_hp > 0 and settle_mult_choice > 0)
                    else state.enemy_hp
                )
                if w.reroll_halve_risk:
                    ex_v1, ex_bp, ex_lp1 = evaluate_remaining_dice_exact(
                        self._dp, self.scoring, rem_dice, carry_ex, state.core_badge, state.core_badge_level,
                        state.blazing_state, state.elixir_pip, state.benefit_marks, state.hot_dice_triggered,
                        state.equipped_badge_ids, w, raw_lethal_hp, hot_b_proj, bust_keep_proj, state.turn_trackers,
                    )
                    ex_v2, _, ex_lp2 = evaluate_remaining_dice_exact(
                        self._dp, self.scoring, rem_dice, carry_ex * 0.5, state.core_badge, state.core_badge_level,
                        state.blazing_state, state.elixir_pip, state.benefit_marks, state.hot_dice_triggered,
                        state.equipped_badge_ids, w, raw_lethal_hp, hot_b_proj, bust_keep_proj, state.turn_trackers,
                    )
                    ex_v = (0.70 * ex_v1 + 0.30 * ex_v2) * settle_mult_choice
                    ex_lp = 0.70 * ex_lp1 + 0.30 * ex_lp2
                else:
                    ex_v, ex_bp, ex_lp = evaluate_remaining_dice_exact(
                        self._dp, self.scoring, rem_dice, carry_ex, state.core_badge, state.core_badge_level,
                        state.blazing_state, state.elixir_pip, state.benefit_marks, state.hot_dice_triggered,
                        state.equipped_badge_ids, w, raw_lethal_hp, hot_b_proj, bust_keep_proj, state.turn_trackers,
                    )
                    ex_v *= settle_mult_choice
                hp_w = 1.35 if (state.player_hp is not None and state.player_hp <= 1200) else 1.0
                if w.high_bust_penalty:
                    ex_v -= 500.0 * ex_bp * hp_w
                if w.select_self_damage:
                    ex_v -= 110.0 * (1.0 - ex_bp) * hp_w
                if reachable_lethal and ex_lp > 0.0:
                    lethal_w = 480.0 if (state.player_hp is not None and state.player_hp <= 600) else 320.0
                    ex_v += lethal_w * ex_lp
                ex_v *= DP_RISK_MULT[self.risk_profile]
                exact_bust_display = ex_bp
                used_exact_enum = True
                ev_settle_ex = 0.0 if projected < w.min_settle_score else float(min(eff_settle_proj, 1600) if w.damage_cap_active else eff_settle_proj)
                if ev_settle_ex <= 0.0 or ex_v > ev_settle_ex:
                    action = ActionType.REROLL
                    value = ex_v
                    lp_tag = f", 斩杀率{ex_lp*100:.0f}%" if (reachable_lethal and ex_lp > 0.01) else ""
                    reason = f"精确留骰重投 (剩{len(rem_dice)}骰, 空掷率{ex_bp*100:.1f}%, 期望{ex_v:.0f}{lp_tag})"
                else:
                    action = ActionType.SETTLE
                    value = ev_settle_ex
                    reason = f"精确留骰结算更优 (结算{eff_settle_proj} >= 重投期望{ex_v:.0f}, 空掷率{ex_bp*100:.1f}%)"

            if not used_exact_enum:
                if guaranteed_dg_hot_dice and not is_lethal:
                    dg_ev = float(projected + 250 + 550 * RISK_PROFILE_FACTOR[self.risk_profile])
                    if w.reroll_halve_risk:
                        dg_ev = float(projected * 0.85 + 250 + 400)
                    action = ActionType.REROLL
                    value = dg_ev
                    exact_bust_display = 0.0
                    reason = f"留暗金+1骰必出对子触发全消连击 (当前{projected}, 期望{dg_ev:.0f})"
                elif guaranteed_dg_no_bust and not is_lethal:
                    next_ev = self._next_ev(choice.remaining_dice, state.core_badge) * RISK_PROFILE_FACTOR[self.risk_profile]
                    dg_ev = float((projected * 0.85 if w.reroll_halve_risk else projected) + next_ev)
                    if dg_ev > value:
                        action = ActionType.REROLL
                        value = dg_ev
                        exact_bust_display = 0.0
                        reason = f"留暗金剩{choice.remaining_dice}骰保底出对重投 (当前{projected}, 期望{dg_ev:.0f})"
                elif obsidian_pair_two_dice and not is_lethal and not w.high_bust_penalty:
                    obs_ev = 0.84 * (projected + 340.0 * RISK_PROFILE_FACTOR[self.risk_profile])
                    if obs_ev > float(projected):
                        action = ActionType.REROLL
                        value = obs_ev
                        exact_bust_display = 0.16
                        reason = f"留双黑曜剩2骰高概率出对连击 (期望{obs_ev:.0f} > 结算{projected})"
                elif safe_one_die and action == ActionType.SETTLE and not is_lethal:
                    action = ActionType.REROLL
                    value = float(projected + 180)
                    exact_bust_display = 0.0
                    reason = f"剩1骰必出计分点(钻石/深黄保底)，安全重投连击 (当前{projected})"

            # Per-badge tactical settle refinements (only when heuristic fallback is active; DP handles RESONANCE/DANCE exact thresholds!)
            if state.core_badge == CoreBadgeArchetype.SLEEPLESS and state.benefit_marks < 2:
                if action == ActionType.REROLL and choice.remaining_dice <= 2 and projected >= 250 and not safe_one_die:
                    action = ActionType.SETTLE
                    value = float(projected)
                    reason = f"不夜前期稳健结算叠收益标记 ({projected})"
            if not self.use_dp:
                if state.core_badge == CoreBadgeArchetype.RESONANCE and choice.remaining_dice == 2 and projected >= 550:
                    if 80893009 not in rem_ids and rem_ids.count(80893010) < 2 and action == ActionType.REROLL:
                        action = ActionType.SETTLE
                        value = float(projected)
                        reason = f"聚响剩2普通骰高分落袋 ({projected})"
                if state.core_badge == CoreBadgeArchetype.DANCE and choice.remaining_dice == 2 and projected >= 300:
                    if rem_ids.count(80893015) < 2 and rem_ids.count(80893017) < 2 and 80893036 not in rem_ids and action == ActionType.REROLL:
                        action = ActionType.SETTLE
                        value = float(projected)
                        reason = f"共舞剩2骰高空掷风险，提前止盈 ({projected})"

            # Self-damage penalties from 焚燃·Ⅷ (pick 1 -> -300 HP) & 倾覆·Ⅶ (pick even -> -444 HP), scaled by HP safety
            penalty = 0.0
            hp_dmg_scale = 1.35 if (state.player_hp is not None and state.player_hp <= 1200) else (0.75 if (state.player_hp is not None and state.player_hp >= 2800) else 1.0)
            picked_n = len(choice.die_indices)
            if w.avoid_select_one and picked_n == 1:
                penalty += 260.0 * hp_dmg_scale
            if w.avoid_even_select and picked_n % 2 == 0:
                penalty += 380.0 * hp_dmg_scale
            if w.avoid_pair_triple_damage and any(
                lbl.startswith(("对子", "三对", "3个", "4个", "5个", "6个")) for lbl in choice.combo_labels
            ):
                penalty += 180.0 * hp_dmg_scale
            # Avoid picking enemy-debuffed purple-aura dice when clean combos exist (avoid double-penalizing w.penalized_pips!)
            if any(state.active_dice[i].debuffed for i in choice.die_indices):
                penalty += 45.0
            # Anti-"single-1 spam" only needed for non-DP heuristic fallback; DP naturally compares exact V(t+g, r)!
            if (
                not self.use_dp
                and has_clean_strong_combo
                and state.core_badge != CoreBadgeArchetype.DEEP_ROCK
                and picked_n == 1
                and choice.gain_score <= 110
                and choice.remaining_dice > 0
            ):
                penalty += 120.0

            # Weather: prefer Hot Dice (未触发连击降低结算 / 丰饶·X)
            hot_bonus = 0.0
            if w.prefer_hot_dice and choice.remaining_dice == 0:
                hot_bonus += 160.0
            # Weather: reduced-score turns (律令·Ⅺ odd turns / 丰饶·XII first 2 turns) -> favor safer bank
            if (w.odd_turn_penalty and state.turn_number % 2 == 1) or (w.early_turns_penalty and state.turn_number <= 2):
                if action == ActionType.REROLL and choice.remaining_dice in (1, 2) and projected >= 250:
                    action = ActionType.SETTLE
                    reason = f"减益回合保守止盈 ({projected})"

            # Strategic reroll-pool preservation bonuses:
            # - For 1..3 remaining dice, exact face_probs enumeration ALREADY computed the true value!
            # - For 4..6 remaining dice (or non-DP fallback), use principled face_probs lift!
            reroll_synergy = 0.0
            if action == ActionType.REROLL and choice.remaining_dice >= 1 and not used_exact_enum:
                if self.use_dp:
                    reroll_synergy = nonuniform_pool_ev_lift(
                        rem_dice,
                        self.scoring.rules,
                        state.core_badge,
                        state.elixir_pip,
                        state.benefit_marks,
                        state.hot_dice_triggered,
                    )
                else:
                    if choice.remaining_dice >= 2 and dark_gold_active_in_rem:
                        reroll_synergy += 180.0 if state.core_badge == CoreBadgeArchetype.RESONANCE else 95.0
                    if (
                        state.core_badge not in (CoreBadgeArchetype.RESONANCE, CoreBadgeArchetype.DANCE)
                        and choice.remaining_dice == 3
                        and dark_gold_active_in_rem
                        and rem_ids.count(80893010) >= 2
                    ):
                        reroll_synergy += 160.0
                    if choice.remaining_dice >= 2 and 80893014 in rem_ids:
                        reroll_synergy += 60.0
                    if 80893038 in rem_ids:
                        w_dg = 85.0 if state.core_badge == CoreBadgeArchetype.DEEP_ROCK else 40.0
                        reroll_synergy += w_dg * rem_ids.count(80893038)
                    if 80893033 in rem_ids and state.core_badge == CoreBadgeArchetype.DEEP_ROCK:
                        reroll_synergy += 55.0 * rem_ids.count(80893033)
                    if any(d.dice_id == 80893035 and d.pip in (1, 5) for d in rem_dice):
                        reroll_synergy += 70.0
                    if state.core_badge == CoreBadgeArchetype.RESONANCE and rem_ids.count(80893010) >= 2:
                        reroll_synergy += 95.0
                    if state.core_badge == CoreBadgeArchetype.DANCE and (rem_ids.count(80893015) >= 2 or rem_ids.count(80893017) >= 2):
                        reroll_synergy += 80.0
                    if state.core_badge == CoreBadgeArchetype.ELIXIR and state.elixir_pip is not None and 80893002 in rem_ids:
                        reroll_synergy += 85.0
                    if state.core_badge == CoreBadgeArchetype.DANCE and 80893036 in rem_ids:
                        reroll_synergy += 25.0

            # Tie-breaker: prefer higher immediate gain and fewer remaining dice
            tie_score = (value - penalty + hot_bonus + reroll_synergy) + choice.gain_score * 1e-4 - choice.remaining_dice * 1e-3
            labels = "+".join(choice.combo_labels)
            ranked_candidates.append((tie_score, choice, action, projected, exact_bust_display, labels, reason))
            if tie_score > best_value:
                best_value = tie_score
                best_decision = BattleDecision(
                    action=action,
                    select_indices=choice.die_indices,
                    expected_turn_score=projected,
                    reason=f"选[{labels}](+{choice.gain_score}) -> {reason}",
                )

        assert best_decision is not None
        ranked_candidates.sort(key=lambda item: item[0], reverse=True)
        if len(ranked_candidates) >= 2:
            def _fmt_cand(item):
                sc, ch, act, _, bp, lbls, _ = item
                sel_str = ",".join(
                    f"#{i}:{self.scoring.rules.dice[state.active_dice[i].dice_id].name if state.active_dice[i].dice_id in self.scoring.rules.dice else ''}{state.active_dice[i].pip}"
                    for i in ch.die_indices
                )
                act_cn = "重投" if act == ActionType.REROLL else "结算"
                return f"选[{sel_str}](+{ch.gain_score},{act_cn},剩{ch.remaining_dice}骰,空掷{bp*100:.0f}%,估值{sc:.0f})"
            top1, top2 = ranked_candidates[0], ranked_candidates[1]
            diff = top1[0] - top2[0]
            summary = f"Top1 {_fmt_cand(top1)} | Top2 {_fmt_cand(top2)} (差值+{diff:.0f})"
            best_decision = BattleDecision(
                action=best_decision.action,
                select_indices=best_decision.select_indices,
                expected_turn_score=best_decision.expected_turn_score,
                reason=best_decision.reason,
                alternatives_summary=summary,
            )
        return best_decision
