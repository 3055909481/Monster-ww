# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Exact FateDice scoring and valid subset enumeration across all 7 Core Badges."""
from collections import Counter
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from .models import ComboChoice, CoreBadgeArchetype, RolledDie, TurnTrackers, WeatherModifiers
from .rules_loader import RulesRepository

# Default scoring table fallback (matches BinData/DiceGame/dicegamescorelist.json)
BASE_THREE_KIND = {1: 1000, 2: 200, 3: 300, 4: 400, 5: 500, 6: 600}
PAIR_SCORE_RESONANCE = {1: 200, 2: 100, 3: 150, 4: 200, 5: 250, 6: 300}
DANCE_STRAIGHT_SCORES = {
    (1, 2, 3): 150,
    (2, 3, 4): 200,
    (3, 4, 5): 250,
    (4, 5, 6): 300,
    (1, 2, 3, 4): 350,
    (2, 3, 4, 5): 400,
    (3, 4, 5, 6): 450,
    (1, 2, 3, 4, 5): 500,
    (2, 3, 4, 5, 6): 750,
    (1, 2, 3, 4, 5, 6): 1500,
}


class ScoringEngine:
    """Evaluates all valid non-empty scoring subsets for a given roll."""

    def __init__(self, rules: Optional[RulesRepository] = None):
        self.rules = rules or RulesRepository()
        self.score_table: Dict[Tuple[int, ...], int] = dict(self.rules.score_table)

    def _aggregate_badge_mods(self, equipped_badge_ids: Tuple[int, ...]) -> dict:
        mods = {
            "single_1_bonus": 0,
            "single_5_bonus": 0,
            "per_die_bonus": 0,
            "straight_mult": 0.0,
            "pair_mult": 0.0,
            "triple_bonus": 0,
            "all_score_mult": 0.0,
        }
        for b_id in dict.fromkeys(equipped_badge_ids or ()):
            b = self.rules.badges.get(b_id)
            if not b or not b.effect_spec:
                continue
            es = b.effect_spec
            mods["single_1_bonus"] += es.single_1_bonus
            mods["single_5_bonus"] += es.single_5_bonus
            mods["per_die_bonus"] += es.per_die_bonus
            mods["straight_mult"] += es.straight_mult
            mods["pair_mult"] += es.pair_mult
            mods["triple_bonus"] += es.triple_bonus
            mods["all_score_mult"] += es.all_score_mult
        return mods

    def score_exact_subset(
        self,
        pips: Tuple[int, ...],
        core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
        elixir_pip: Optional[int] = None,
        equipped_badge_ids: Tuple[int, ...] = (),
        core_badge_level: int = 3,
        turn_trackers: Optional[TurnTrackers] = None,
        benefit_marks: int = 0,
        turn_number: int = 1,
        player_hp: Optional[int] = None,
        enemy_hp: Optional[int] = None,
    ) -> Optional[Tuple[int, Tuple[str, ...]]]:
        """Return (score, combo_labels) if EVERY die in `pips` contributes to valid scoring combos.
        Returns None if any die in `pips` is a non-scoring dead die.
        """
        if not pips:
            return None

        bmods = self._aggregate_badge_mods(equipped_badge_ids)
        badge_set = set(equipped_badge_ids or ())
        tr = turn_trackers or TurnTrackers()
        sorted_pips = tuple(sorted(pips))
        n = len(sorted_pips)
        elixir_max = 4 if core_badge_level >= 3 else 3
        elixir_dmg = 100 if core_badge_level >= 2 else 75
        elixir_rem_triggers = max(0, elixir_max - tr.elixir_triggers_used)
        elixir_active = (
            core_badge == CoreBadgeArchetype.ELIXIR
            and elixir_pip is not None
            and elixir_rem_triggers > 0
        )
        sleepless_two_active = (
            core_badge == CoreBadgeArchetype.SLEEPLESS
            and benefit_marks >= 3
            and tr.is_first_roll_of_turn
        )

        # Conditional per-pick global score multipliers from Collectibles (P3)
        # Note: 气泡陷阱(80895027) & 便携炊具(80895016) apply additively at SETTLE time (alongside 丰饶·XII -30%),
        # so they are handled in compute_net_settle_multiplier() rather than inflating raw UI 本回合得分.
        extra_mult = 0.0
        if 80895024 in badge_set and tr.camera_active:  # 口袋相机: 连击后后续组合+10%
            extra_mult += 0.10
        if 80895019 in badge_set and tr.prev_turn_busted and tr.select_count == 0:  # 收录仪: 上回合空掷首轮+30%
            extra_mult += 0.30

        def _apply_collectible_post_bonuses(score_val: int, lbls: Tuple[str, ...]) -> int:
            out = int(round(score_val * (1.0 + extra_mult)))
            # 激励之手 (80895012): 单次仅选取2枚单方块 -> 基础分+30%
            if 80895012 in badge_set and n == 2 and all(l.startswith("单") for l in lbls):
                out = int(round(out * 1.30))
            # 黄铜钥匙 (80895005): >=4枚 +100 (1/turn)
            if 80895005 in badge_set and n >= 4 and not tr.first_4plus_used:
                out += 100
            # 赤红钥匙 (80895006): <=2枚 +100 (1/turn)
            if 80895006 in badge_set and n <= 2 and not tr.first_2minus_used:
                out += 100
            # 澈电晶体 (80895013): 正好3枚 +100
            if 80895013 in badge_set and n == 3:
                out += 100
            # 珠光贝母 (80895033): >=4枚顺子 +150 (1/turn)
            if 80895033 in badge_set and not tr.first_4straight_used:
                if any(l.startswith("顺子") and "-" in l and (int(l.split("-")[1]) - int(l.split("-")[0][-1]) + 1) >= 4 for l in lbls):
                    out += 150
            # 偏斜裂隙 (80895034): >=2组对子 +150 (1/turn)
            if 80895034 in badge_set and not tr.first_2pairs_used:
                if sum(1 for l in lbls if l.startswith("对子")) >= 2:
                    out += 150
            # 多功能刀具 (80895017): 敌方低血且本回合首次选取 +150
            if 80895017 in badge_set and tr.select_count == 0 and enemy_hp is not None and enemy_hp <= 1000:
                out += 150
            # 超速罚单 (80895042): 每选取1枚方块直伤20
            if 80895042 in badge_set:
                out += 20 * n
            # 赝作星声 (80895045): 每回合首次选取每枚直伤30
            if 80895045 in badge_set and tr.select_count == 0:
                out += 30 * n
            # 不稳节律 (80895011): 第3次选取直伤100
            if 80895011 in badge_set and tr.select_count == 2:
                out += 100
            # 沉梦安瓿 (80895043): 对子/三对/同点回血100 (低血时计60等效价值)
            if 80895043 in badge_set and player_hp is not None and player_hp < 1800:
                pk_cnt = sum(1 for l in lbls if l.startswith("对子") or l == "三对" or "个" in l)
                out += 60 * pk_cnt
            return out

        # 1. Whole-subset special combos (6-straight, 3-pairs)
        if n == 6 and sorted_pips == (1, 2, 3, 4, 5, 6):
            base = self.score_table.get(sorted_pips, 1500)
            dance_st_bonus = 0.20 if (core_badge == CoreBadgeArchetype.DANCE and core_badge_level >= 2) else 0.0
            deep_rock_4_mult = 1.20 if (core_badge == CoreBadgeArchetype.DEEP_ROCK and core_badge_level >= 2) else 1.0
            sc = int(round(base * (1.0 + dance_st_bonus + bmods["straight_mult"]) * deep_rock_4_mult))
            if core_badge == CoreBadgeArchetype.DANCE and core_badge_level >= 3 and not tr.dance_l3_used:
                sc = int(round(sc * 1.20))
            sc = int(round(sc * (1.0 + bmods["all_score_mult"]))) + bmods["per_die_bonus"] * 6
            if elixir_active and elixir_pip in sorted_pips:
                sc += elixir_dmg * sorted_pips.count(elixir_pip)
            if sleepless_two_active:
                sc += 100 * sorted_pips.count(2)
            return (_apply_collectible_post_bonuses(sc, ("顺子1-6",)), ("顺子1-6",))

        if n == 6 and core_badge not in (CoreBadgeArchetype.RESONANCE, CoreBadgeArchetype.DANCE):
            counts = Counter(sorted_pips)
            if len(counts) == 3 and all(c == 2 for c in counts.values()):
                base = self.score_table.get(sorted_pips, 1000)
                deep_rock_4_mult = 1.20 if (core_badge == CoreBadgeArchetype.DEEP_ROCK and core_badge_level >= 2) else 1.0
                sc = int(round(base * (1.0 + bmods["pair_mult"]) * deep_rock_4_mult * (1.0 + bmods["all_score_mult"]))) + bmods["per_die_bonus"] * 6
                if elixir_active and elixir_pip in sorted_pips:
                    sc += elixir_dmg * sorted_pips.count(elixir_pip)
                if sleepless_two_active:
                    sc += 100 * sorted_pips.count(2)
                return (_apply_collectible_post_bonuses(sc, ("三对",)), ("三对",))

        # 2. Best partition of `sorted_pips` into atomic scoring combos via memoized DFS
        counts = Counter(sorted_pips)
        memo: Dict[Tuple[int, ...], Optional[Tuple[int, Tuple[str, ...]]]] = {}

        def _count_key(c: Counter, rem_elix: int) -> Tuple[int, ...]:
            return tuple(c[p] for p in range(1, 7)) + (rem_elix,)

        def _solve(c: Counter, rem_elix: int) -> Optional[Tuple[int, Tuple[str, ...]]]:
            key = _count_key(c, rem_elix)
            if key in memo:
                return memo[key]
            if all(v == 0 for v in key[:6]):
                memo[key] = (0, ())
                return (0, ())

            best: Optional[Tuple[int, Tuple[str, ...]]] = None

            def _try(used: Tuple[int, ...], gain: int, label: str, elix_cost: int = 0):
                nonlocal best
                if elix_cost > rem_elix:
                    return
                nxt = Counter(c)
                for p in used:
                    nxt[p] -= 1
                    if nxt[p] < 0:
                        return
                # Non-single combos containing elixir_pip also consume per-die triggers (up to rem_elix)
                extra = 0
                next_rem_elix = rem_elix - elix_cost
                if elixir_active and elix_cost == 0 and elixir_pip in used and next_rem_elix > 0:
                    used_e = min(used.count(elixir_pip), next_rem_elix)
                    extra += elixir_dmg * used_e
                    next_rem_elix -= used_e
                sub = _solve(nxt, next_rem_elix)
                if sub is None:
                    return
                if sleepless_two_active and label != "不夜2" and 2 in used:
                    extra += 100 * used.count(2)
                total = gain + extra + sub[0]
                if best is None or total > best[0]:
                    best = (total, (label,) + sub[1])

            # Straights
            if core_badge == CoreBadgeArchetype.DANCE:
                dance_st_mult = (1.20 if core_badge_level >= 2 else 1.0) + bmods["straight_mult"]
                for straight, pts in DANCE_STRAIGHT_SCORES.items():
                    if all(c[p] >= 1 for p in straight):
                        adj = int(round(pts * dance_st_mult))
                        _try(straight, adj, f"顺子{straight[0]}-{straight[-1]}")
            else:
                deep_rock_4_mult = 1.20 if (core_badge == CoreBadgeArchetype.DEEP_ROCK and core_badge_level >= 2) else 1.0
                for straight, default_pts in (((1, 2, 3, 4, 5), 500), ((2, 3, 4, 5, 6), 750)):
                    if all(c[p] >= 1 for p in straight):
                        base_pts = self.score_table.get(straight, default_pts)
                        adj = int(round(base_pts * (1.0 + bmods["straight_mult"]) * deep_rock_4_mult))
                        _try(straight, adj, f"顺子{straight[0]}-{straight[-1]}")

            # Of-a-kind / Pairs
            for pip in range(1, 7):
                cnt = c[pip]
                if cnt <= 0:
                    continue

                if core_badge == CoreBadgeArchetype.RESONANCE:
                    if cnt >= 2:
                        adj = int(round(PAIR_SCORE_RESONANCE[pip] * (1.0 + bmods["pair_mult"])))
                        _try((pip, pip), adj, f"对子{pip}")
                elif core_badge != CoreBadgeArchetype.DANCE:
                    for k in range(3, cnt + 1):
                        combo = (pip,) * k
                        default_pts = BASE_THREE_KIND[pip] * (2 ** (k - 3))
                        pts = self.score_table.get(combo, default_pts)
                        dr_mult = 1.20 if (core_badge == CoreBadgeArchetype.DEEP_ROCK and core_badge_level >= 2 and k >= 4) else 1.0
                        adj = int(round(pts * (1.0 + bmods["pair_mult"]) * dr_mult))
                        _try(combo, adj, f"{k}个{pip}")

                # Single 1 / 5 (深岩徽记 L1 verified from config: 单1 +50, 单5 +25)
                if pip == 1:
                    pts = self.score_table.get((1,), 100) + bmods["single_1_bonus"]
                    if core_badge == CoreBadgeArchetype.DEEP_ROCK:
                        pts += 50
                    _try((1,), pts, "单1")
                elif pip == 5:
                    pts = self.score_table.get((5,), 50) + bmods["single_5_bonus"]
                    if core_badge == CoreBadgeArchetype.DEEP_ROCK:
                        pts += 25
                    _try((5,), pts, "单5")
                elif elixir_active and pip == elixir_pip and rem_elix > 0:
                    # 灵药徽记: 每颗灵药点数消耗1次触发上限(L1/L2=3, L3=4)，单选不加分但对敌造成75/100直伤
                    _try((pip,), elixir_dmg, f"灵药{pip}", elix_cost=1)
                elif sleepless_two_active and pip == 2:
                    # 不夜徽记(收益标记>=3, 每回合首投): 2点可作为单方块选取，获得100分
                    _try((2,), 100, "不夜2")

            memo[key] = best
            return best

        res = _solve(counts, elixir_rem_triggers if elixir_active else 0)
        if res is None:
            return None
        total, labels = res
        # 聚响徽记 L2/L3 exact bonuses (gated by core_badge_level):
        # L2: >=2 pairs selected together -> +10% base score
        # L3: all selected combos are pairs -> +50 flat bonus
        if core_badge == CoreBadgeArchetype.RESONANCE and labels:
            pair_count = sum(1 for lbl in labels if lbl.startswith("对子"))
            if core_badge_level >= 2 and pair_count >= 2:
                total = int(round(total * 1.10))
            if core_badge_level >= 3 and pair_count == len(labels):
                total += 50
        # 共舞 L3: 同时选取 >=5 颗方块时额外造成 20% 分数伤害（每回合限1次）
        if core_badge == CoreBadgeArchetype.DANCE and core_badge_level >= 3 and n >= 5 and not tr.dance_l3_used:
            total = int(round(total * 1.20))
        total = int(round(total * (1.0 + bmods["all_score_mult"]))) + bmods["per_die_bonus"] * n
        # 便携燃料 (80895010): 每回合首次选取「同点」时，额外获得 120 点分数（不叠乘 pair_mult，每回合仅触发一次）
        if bmods["triple_bonus"] > 0 and not tr.first_triple_used and any("个" in lbl for lbl in labels):
            total += bmods["triple_bonus"]
        total = _apply_collectible_post_bonuses(total, labels)
        return (total, labels)

    def enumerate_choices(
        self,
        dice: List[RolledDie],
        core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
        elixir_pip: Optional[int] = None,
        weather: Optional[WeatherModifiers] = None,
        equipped_badge_ids: Tuple[int, ...] = (),
        blazing_state: bool = False,
        benefit_marks: int = 0,
        player_hp: Optional[int] = None,
        core_badge_level: int = 3,
        turn_trackers: Optional[TurnTrackers] = None,
        turn_number: int = 1,
        enemy_hp: Optional[int] = None,
    ) -> List[ComboChoice]:
        """Enumerate all valid non-empty die index subsets, honoring all 7 badges, 40 special dice, and weather."""
        n = len(dice)
        if n == 0:
            return []

        w = weather or WeatherModifiers()
        min_r = max(1, w.min_select_count)
        max_r = min(n, w.max_select_count)
        if min_r > max_r:
            return []

        choices: List[ComboChoice] = []
        seen_signatures = set()

        for r in range(min_r, max_r + 1):
            for idxs in combinations(range(n), r):
                pips = tuple(dice[i].pip for i in idxs)
                # Preserve distinct (pip, dice_id, debuffed) tuples so non-debuffed & special-die choices are never pruned!
                sig = tuple(sorted((dice[i].pip, dice[i].dice_id or 0, int(dice[i].debuffed)) for i in idxs))
                if sig in seen_signatures:
                    continue
                result = self._score_subset_with_special_legality(
                    dice=dice,
                    idxs=idxs,
                    pips=pips,
                    total_board_n=n,
                    core_badge=core_badge,
                    elixir_pip=elixir_pip,
                    weather=w,
                    equipped_badge_ids=equipped_badge_ids,
                    benefit_marks=benefit_marks,
                    core_badge_level=core_badge_level,
                    turn_trackers=turn_trackers,
                    turn_number=turn_number,
                    player_hp=player_hp,
                    enemy_hp=enemy_hp,
                )
                if result is None:
                    continue
                seen_signatures.add(sig)
                gain, labels = result
                gain = self._apply_special_dice_bonus(
                    dice=dice,
                    idxs=idxs,
                    labels=labels,
                    base_score=gain,
                    core_badge=core_badge,
                    elixir_pip=elixir_pip,
                    blazing_state=blazing_state,
                    benefit_marks=benefit_marks,
                    player_hp=player_hp,
                )
                # Weather: 单方块提高 / 其他组合降低
                if w.prefer_single_die and gain > 0:
                    if all(lbl.startswith("单") for lbl in labels):
                        gain = int(round(gain * 1.35))
                    else:
                        gain = int(round(gain * 0.70))
                # Penalize combos using debuffed dice (purple aura) or weather-penalized pips (e.g. 衡平·X)
                has_debuff = any(dice[i].debuffed or (dice[i].pip in w.penalized_pips) for i in idxs)
                if has_debuff and gain > 0:
                    mult = w.penalized_mult if w.penalized_mult < 1.0 else 0.60
                    gain = int(round(gain * mult))
                choices.append(
                    ComboChoice(
                        die_indices=idxs,
                        gain_score=gain,
                        remaining_dice=n - r,
                        combo_labels=labels,
                    )
                )

        choices.sort(key=lambda c: (c.gain_score, -c.remaining_dice), reverse=True)
        return choices

    def _score_subset_with_special_legality(
        self,
        dice: List[RolledDie],
        idxs: Tuple[int, ...],
        pips: Tuple[int, ...],
        total_board_n: int,
        core_badge: CoreBadgeArchetype,
        elixir_pip: Optional[int],
        weather: WeatherModifiers,
        equipped_badge_ids: Tuple[int, ...],
        benefit_marks: int,
        core_badge_level: int = 3,
        turn_trackers: Optional[TurnTrackers] = None,
        turn_number: int = 1,
        player_hp: Optional[int] = None,
        enemy_hp: Optional[int] = None,
    ) -> Optional[Tuple[int, Tuple[str, ...]]]:
        """Handle standard scoring PLUS special legality rules:
        - 丰饶·IV single die extra pips
        - 纯金方块 (80893026) & 黄玉方块·一/二 (80893029/80893030) single-2 legality
        - 星痕方块 (80893014) rolling 1 acting as ANY pip 1..6 wildcard!
        """
        r = len(idxs)
        if total_board_n == 1 and r == 1 and pips[0] in weather.single_die_extra_pips:
            return (0, (f"特效果{pips[0]}",))

        # Check 纯金 (80893026) / 黄玉·一 (80893029) / 黄玉·二 (80893030) single-2 legality
        if r == 1 and pips[0] == 2:
            d_id = dice[idxs[0]].dice_id
            if d_id == 80893026:
                return (50, ("纯金2",))
            if d_id == 80893029 and benefit_marks >= 1:
                return (50, ("黄玉2",))
            if d_id == 80893030 and benefit_marks >= 1:
                return (0, ("黄玉2",))

        best = self.score_exact_subset(
            pips,
            core_badge=core_badge,
            elixir_pip=elixir_pip,
            equipped_badge_ids=equipped_badge_ids,
            core_badge_level=core_badge_level,
            turn_trackers=turn_trackers,
            benefit_marks=benefit_marks,
            turn_number=turn_number,
            player_hp=player_hp,
            enemy_hp=enemy_hp,
        )

        # 星痕方块 (80893014) rolling 1 -> wildcard as any pip 1..6 (pick highest-scoring substitution!)
        star_pos = [pos for pos, i in enumerate(idxs) if dice[i].dice_id == 80893014 and dice[i].pip == 1]
        if star_pos:
            sp = star_pos[0]
            for sub_pip in (2, 3, 4, 5, 6):
                mod_pips = pips[:sp] + (sub_pip,) + pips[sp + 1 :]
                cand = self.score_exact_subset(
                    mod_pips,
                    core_badge=core_badge,
                    elixir_pip=elixir_pip,
                    equipped_badge_ids=equipped_badge_ids,
                    core_badge_level=core_badge_level,
                    turn_trackers=turn_trackers,
                    benefit_marks=benefit_marks,
                    turn_number=turn_number,
                    player_hp=player_hp,
                    enemy_hp=enemy_hp,
                )
                if cand is not None and (best is None or cand[0] > best[0]):
                    best = (cand[0], tuple(f"星痕->{sub_pip}:{lbl}" if k == 0 else lbl for k, lbl in enumerate(cand[1])))

        return best

    @staticmethod
    def _apply_special_dice_bonus(
        dice: List[RolledDie],
        idxs: Tuple[int, ...],
        labels: Tuple[str, ...],
        base_score: int,
        core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
        elixir_pip: Optional[int] = None,
        blazing_state: bool = False,
        benefit_marks: int = 0,
        player_hp: Optional[int] = None,
    ) -> int:
        if base_score < 0:
            return base_score
        bonus = 0
        mult = 1.0
        count = len(idxs)
        pips_in_combo = [dice[j].pip for j in idxs]
        has_pair_or_kind = any(
            lbl.startswith("对子") or lbl == "三对" or "个" in lbl for lbl in labels
        )
        only_pair_or_kind = bool(labels) and all(
            lbl.startswith("对子") or lbl == "三对" or "个" in lbl for lbl in labels
        )
        has_straight_or_single = any(
            "顺子" in lbl or lbl.startswith("单") for lbl in labels
        )
        all_distinct = len(set(pips_in_combo)) == len(pips_in_combo)
        low_hp = player_hp is not None and player_hp < 1800

        for i in idxs:
            d_id = dice[i].dice_id
            if not d_id:
                continue
            pip = dice[i].pip
            if d_id == 80893007 and count % 2 == 1:  # 靛青方块: 奇数选取 +10%
                mult += 0.10
            elif d_id == 80893012 and count % 2 == 0:  # 乌木方块: 偶数选取 +10%
                mult += 0.10
            elif d_id == 80893004 and all(p not in (1, 5) for p in pips_in_combo):  # 深空方块: 不含1/5点 +100
                bonus += 100
            elif d_id == 80893011 and has_pair_or_kind:  # 铸铁方块·一: 对子/三对/同点 +75
                bonus += 75
            elif d_id == 80893013 and has_pair_or_kind:  # 铸铁方块·二: 对子/三对/同点 +50
                bonus += 50
            elif d_id == 80893016 and has_straight_or_single:  # 瑰盐方块·一: 顺子/单方块 +75
                bonus += 75
            elif d_id == 80893018 and has_straight_or_single:  # 瑰盐方块·二: 顺子/单方块 +50
                bonus += 50
            elif d_id == 80893002 and pip in (2, 3, 4, 6):  # 桂冠方块: 非1/5点 +100
                bonus += 100
            elif d_id == 80893003 and pip in (1, 5):  # 翡翠方块·一
                bonus += 50
            elif d_id == 80893006 and pip == 5:  # 翡翠方块·二
                bonus += 50
            elif d_id == 80893005:  # 青金方块·一: 灵药点*20 否则 *10
                bonus += pip * (20 if elixir_pip is not None and pip == elixir_pip else 10)
            elif d_id == 80893008:  # 青金方块·二: 灵药点*12 否则 *6
                bonus += pip * (12 if elixir_pip is not None and pip == elixir_pip else 6)
            elif d_id == 80893019:  # 熔浆方块: 基础+75, 炽炎再+125, 非炽炎攒能量
                bonus += 75 + (125 if blazing_state else (55 if core_badge == CoreBadgeArchetype.FLAME else 0))
            elif d_id == 80893022 and core_badge == CoreBadgeArchetype.FLAME and not blazing_state:  # 灰岩·一: +2灼热能量
                bonus += 80
            elif d_id == 80893025 and core_badge == CoreBadgeArchetype.FLAME and not blazing_state:  # 灰岩·二: +1灼热能量
                bonus += 45
            elif d_id == 80893021 and blazing_state:  # 玛瑙·一: 炽炎直伤 pip*25
                bonus += pip * 25
            elif d_id == 80893024 and blazing_state:  # 玛瑙·二: 炽炎直伤 pip*20
                bonus += pip * 20
            elif d_id in (80893020, 80893023) and blazing_state and low_hp:  # 变彩·一/二: 炽炎回血
                bonus += pip * (30 if d_id == 80893020 else 22)
            elif d_id == 80893026 and benefit_marks > 0:  # 纯金方块: 标记*50
                bonus += benefit_marks * 50
            elif d_id == 80893031 and benefit_marks >= 2:  # 卵石·一
                bonus += 100
            elif d_id == 80893032 and benefit_marks >= 3:  # 卵石·二
                bonus += 100
            elif d_id == 80893039 and only_pair_or_kind and low_hp:  # 铅灰方块: 纯对子/同点回血
                bonus += 45
            elif d_id == 80893040 and all_distinct and low_hp:  # 深紫方块: 无重复点数回血
                bonus += 45
        return int(round(base_score * mult)) + bonus
