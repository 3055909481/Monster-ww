# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Runtime O(1) Bellman DP value-table loader and evaluator for FateDice (V3 P1)."""
from itertools import product
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .models import CoreBadgeArchetype, RolledDie, TurnTrackers, WeatherModifiers

DEFAULT_DP_TABLES_PATH = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "data" / "dp_tables.npz"

_CACHED_BANKS: Dict[str, "DpTableBank"] = {}


class DpTableBank:
    """Loads precomputed `dp_tables.npz` and provides O(1) interpolated Bellman R(t, k) / V(t, k) lookups."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else DEFAULT_DP_TABLES_PATH
        self.loaded: bool = False
        self.score_step: int = 25
        self.score_cap: int = 4000
        self.num_bins: int = 161
        self._R: Dict[str, np.ndarray] = {}
        self._V: Dict[str, np.ndarray] = {}
        self._B: Dict[str, np.ndarray] = {}
        self._load()

    @classmethod
    def get_default(cls) -> "DpTableBank":
        key = str(DEFAULT_DP_TABLES_PATH)
        bank = _CACHED_BANKS.get(key)
        if bank is None:
            bank = cls(DEFAULT_DP_TABLES_PATH)
            _CACHED_BANKS[key] = bank
        return bank

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = np.load(self.path, allow_pickle=False)
            self.score_step = int(data["score_step"])
            self.score_cap = int(data["score_cap"])
            self.num_bins = self.score_cap // self.score_step + 1
            for name in data.files:
                if name.startswith("R_"):
                    self._R[name[2:]] = data[name].astype(np.float64)
                elif name.startswith("V_"):
                    self._V[name[2:]] = data[name].astype(np.float64)
                elif name.startswith("B_"):
                    self._B[name[2:]] = data[name].astype(np.float64)
            self.loaded = bool(self._R)
        except Exception:
            self.loaded = False

    def resolve_key(
        self,
        core_badge: CoreBadgeArchetype,
        level: int = 3,
        blazing_state: bool = False,
    ) -> str:
        lv = max(1, min(3, int(level or 3)))
        if core_badge == CoreBadgeArchetype.DEEP_ROCK:
            cand = f"deep_rock_{lv}"
        elif core_badge == CoreBadgeArchetype.RESONANCE:
            cand = f"resonance_{lv}"
        elif core_badge == CoreBadgeArchetype.DANCE:
            cand = f"dance_{lv}"
        elif core_badge == CoreBadgeArchetype.FLAME and blazing_state:
            cand = f"flame_blazing_{lv}"
        else:
            cand = "fate_1"
        return cand if cand in self._R else "fate_1"

    def bust_prob(
        self,
        k: int,
        core_badge: CoreBadgeArchetype,
        level: int = 3,
        blazing_state: bool = False,
    ) -> float:
        k_idx = max(1, min(6, k)) - 1
        key = self.resolve_key(core_badge, level, blazing_state)
        arr = self._B.get(key)
        if arr is not None:
            return float(arr[k_idx])
        return 0.0

    def _interp(self, table: np.ndarray, k_idx: int, score: float) -> float:
        if score <= 0.0:
            return float(table[k_idx, 0])
        if score >= self.score_cap:
            # Extrapolate continuously using exact top-end slope clamped to [0, 1]
            slope = (table[k_idx, -1] - table[k_idx, -2]) / float(self.score_step)
            slope = max(0.0, min(1.0, float(slope)))
            return float(table[k_idx, -1] + slope * (score - self.score_cap))
        idx_f = score / float(self.score_step)
        lo = int(idx_f)
        hi = min(lo + 1, self.num_bins - 1)
        frac = idx_f - lo
        return float(table[k_idx, lo] * (1.0 - frac) + table[k_idx, hi] * frac)

    def roll_ev(
        self,
        projected_score: float,
        k: int,
        core_badge: CoreBadgeArchetype,
        level: int = 3,
        blazing_state: bool = False,
    ) -> float:
        """Exact expected turn score if we REROLL `k` (1..6) fair dice from `projected_score`."""
        k_idx = max(1, min(6, k)) - 1
        key = self.resolve_key(core_badge, level, blazing_state)
        return self._interp(self._R[key], k_idx, float(projected_score))

    def state_value(
        self,
        projected_score: float,
        k: int,
        core_badge: CoreBadgeArchetype,
        level: int = 3,
        blazing_state: bool = False,
    ) -> float:
        """Exact optimal value V(t, k) = max(t, R(t, k)) for `k` in 0..6 (k=0 -> Hot Dice 6)."""
        eff_k = 6 if k <= 0 else min(6, k)
        key = self.resolve_key(core_badge, level, blazing_state)
        return self._interp(self._V[key], eff_k - 1, float(projected_score))

    def has_built_in_hot_bonus(self, core_badge: CoreBadgeArchetype, level: int) -> bool:
        return core_badge == CoreBadgeArchetype.DEEP_ROCK and int(level or 3) >= 3


UNIFORM_6 = (1.0 / 6.0,) * 6


def die_face_distribution(
    die: RolledDie,
    rules,
    core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
    elixir_pip: Optional[int] = None,
    benefit_marks: int = 0,
    hot_dice_triggered: bool = False,
) -> Tuple[float, ...]:
    """Return exact 6-face probability tuple (P(1)..P(6)) for a die in the reroll pool."""
    did = die.dice_id
    if not did:
        return UNIFORM_6
    # 深黄方块 (80893035): rolling 1/5 locks to that face on reroll
    if did == 80893035 and die.pip in (1, 5):
        probs = [0.0] * 6
        probs[die.pip - 1] = 1.0
        return tuple(probs)
    # 钻石方块·一 (80893027): with >=2 benefit marks, guaranteed 1 or 5
    if did == 80893027 and benefit_marks >= 2:
        return (0.5, 0.0, 0.0, 0.0, 0.5, 0.0)
    # 桂冠方块 (80893002): under ELIXIR before Hot Dice, guaranteed elixir_pip
    if did == 80893002 and core_badge == CoreBadgeArchetype.ELIXIR and elixir_pip in (2, 3, 4, 6) and not hot_dice_triggered:
        probs = [0.0] * 6
        probs[elixir_pip - 1] = 1.0
        return tuple(probs)

    d_def = rules.dice.get(did) if rules else None
    if not d_def or not d_def.face_points or not d_def.face_probs:
        return UNIFORM_6
    acc = [0.0] * 6
    total = 0.0
    for pt, wt in zip(d_def.face_points, d_def.face_probs):
        if 1 <= pt <= 6 and wt > 0:
            acc[pt - 1] += float(wt)
            total += float(wt)
    if total <= 0.0:
        return UNIFORM_6
    return tuple(v / total for v in acc)


def has_nonuniform_or_special_reroll(
    rem_dice: Sequence[RolledDie],
    rules,
    core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
    elixir_pip: Optional[int] = None,
    benefit_marks: int = 0,
    hot_dice_triggered: bool = False,
) -> bool:
    """Return True if any remaining die has non-uniform face_probs or special reroll mechanics."""
    special_ids = {80893009, 80893010, 80893014, 80893015, 80893017, 80893035, 80893027, 80893002}
    for d in rem_dice:
        if d.dice_id in special_ids:
            return True
        dist = die_face_distribution(d, rules, core_badge, elixir_pip, benefit_marks, hot_dice_triggered)
        if any(abs(p - 1.0 / 6.0) > 1e-3 for p in dist):
            return True
    return False


def evaluate_remaining_dice_exact(
    dp: DpTableBank,
    scoring,
    rem_dice: Sequence[RolledDie],
    carry_score: float,
    core_badge: CoreBadgeArchetype,
    core_badge_level: int = 3,
    blazing_state: bool = False,
    elixir_pip: Optional[int] = None,
    benefit_marks: int = 0,
    hot_dice_triggered: bool = False,
    equipped_badge_ids: Tuple[int, ...] = (),
    weather: Optional[WeatherModifiers] = None,
    enemy_hp: Optional[int] = None,
    hot_bonus: int = 0,
    bust_keep: float = 0.0,
    turn_trackers: Optional[TurnTrackers] = None,
) -> Tuple[float, float, float]:
    """Exact probability-distribution enumeration for 1..3 remaining dice (<=216 outcomes, <2ms).

    Computes exact `(expected_value, bust_prob, next_roll_lethal_prob)` honoring per-die `face_probs`,
    Dark Gold copy, Twin Obsidian 50% pair-match, Star Scar wildcard, Deep Yellow lock, Diamond guarantee,
    and Laurel Elixir guarantee!
    """
    k = len(rem_dice)
    assert 1 <= k <= 3
    w = weather or WeatherModifiers()
    rules = scoring.rules
    built_in_hot = 450 if dp.has_built_in_hot_bonus(core_badge, core_badge_level) else 0
    total_hot_bonus = hot_bonus + built_in_hot
    blazing_pip_mult = (20.0 if core_badge_level >= 2 else 15.0) if (core_badge == CoreBadgeArchetype.FLAME and blazing_state) else 0.0

    rem_ids = [d.dice_id for d in rem_dice]
    dg_positions = [i for i, did in enumerate(rem_ids) if did == 80893009 and not hot_dice_triggered]
    obs_positions = [i for i, did in enumerate(rem_ids) if did == 80893010]
    star_mask = tuple(did == 80893014 for did in rem_ids)

    dists = [
        die_face_distribution(d, rules, core_badge, elixir_pip, benefit_marks, hot_dice_triggered)
        for d in rem_dice
    ]

    outcomes: Dict[Tuple[int, ...], float] = {}
    if dg_positions and k >= 2:
        dg_idx = dg_positions[0]
        other_idxs = [i for i in range(k) if i != dg_idx]
        other_dists = [dists[i] for i in other_idxs]
        other_obs = len(other_idxs) == 2 and all(rem_ids[i] == 80893010 for i in other_idxs)
        for vals in product(range(1, 7), repeat=len(other_idxs)):
            p = 1.0
            for d_i, v in enumerate(vals):
                p *= other_dists[d_i][v - 1]
            if other_obs:
                p *= 0.5
            if p <= 1e-12:
                continue
            for copy_v in vals:
                full = [0] * k
                for oi, v in zip(other_idxs, vals):
                    full[oi] = v
                full[dg_idx] = copy_v
                key = tuple(full)
                outcomes[key] = outcomes.get(key, 0.0) + p / len(vals)
        if other_obs:
            obs_dist = other_dists[0]
            for v in range(1, 7):
                p = 0.5 * obs_dist[v - 1]
                if p <= 1e-12:
                    continue
                full = (v,) * k
                outcomes[full] = outcomes.get(full, 0.0) + p
    elif len(obs_positions) >= 2 and k in (2, 3):
        o0, o1 = obs_positions[0], obs_positions[1]
        for vals in product(range(1, 7), repeat=k):
            p = 1.0
            for d_i, v in enumerate(vals):
                p *= dists[d_i][v - 1]
            if p > 1e-12:
                outcomes[vals] = outcomes.get(vals, 0.0) + 0.5 * p
        obs_dist = dists[o0]
        if k == 2:
            for v in range(1, 7):
                p = 0.5 * obs_dist[v - 1]
                if p > 1e-12:
                    outcomes[(v, v)] = outcomes.get((v, v), 0.0) + p
        else:
            third = [i for i in range(3) if i not in (o0, o1)][0]
            for v in range(1, 7):
                pv = 0.5 * obs_dist[v - 1]
                if pv <= 1e-12:
                    continue
                for v3 in range(1, 7):
                    p = pv * dists[third][v3 - 1]
                    if p <= 1e-12:
                        continue
                    full = [0, 0, 0]
                    full[o0] = v
                    full[o1] = v
                    full[third] = v3
                    key = tuple(full)
                    outcomes[key] = outcomes.get(key, 0.0) + p
    else:
        for vals in product(range(1, 7), repeat=k):
            p = 1.0
            for d_i, v in enumerate(vals):
                p *= dists[d_i][v - 1]
            if p > 1e-12:
                outcomes[vals] = outcomes.get(vals, 0.0) + p

    has_star = any(star_mask)
    opt_cache: Dict[Tuple, Tuple[Tuple[int, int], ...]] = {}

    def _get_options(vals: Tuple[int, ...]) -> Tuple[Tuple[int, int], ...]:
        if has_star:
            sig = tuple(sorted((vals[i], 1 if star_mask[i] else 0) for i in range(k)))
        else:
            sig = tuple(sorted(vals))
        cached = opt_cache.get(sig)
        if cached is not None:
            return cached
        syn_dice = [
            RolledDie(index=i, pip=vals[i], center=(0.0, 0.0), dice_id=(80893014 if star_mask[i] else None))
            for i in range(k)
        ]
        choices = scoring.enumerate_choices(
            syn_dice,
            core_badge=core_badge,
            elixir_pip=elixir_pip,
            weather=w,
            equipped_badge_ids=equipped_badge_ids,
            blazing_state=blazing_state,
            benefit_marks=benefit_marks,
            core_badge_level=core_badge_level,
            turn_trackers=turn_trackers,
        )
        best_by_rem: Dict[int, int] = {}
        for c in choices:
            if c.gain_score > best_by_rem.get(c.remaining_dice, -1):
                best_by_rem[c.remaining_dice] = c.gain_score
        res = tuple((g, r) for r, g in best_by_rem.items())
        opt_cache[sig] = res
        return res

    expected_v = 0.0
    bust_prob = 0.0
    lethal_prob = 0.0
    check_lethal = (
        enemy_hp is not None
        and enemy_hp > 0
        and not w.damage_cap_active
        and not (w.require_hot_dice_to_kill and not hot_dice_triggered)
    )

    for vals, prob in outcomes.items():
        opts = _get_options(vals)
        if not opts:
            bust_prob += prob
            if bust_keep > 0.0:
                expected_v += prob * (carry_score * bust_keep)
            continue
        roll_extra = sum(vals) * blazing_pip_mult
        best_val = -1e18
        can_kill = False
        for gain, rem_after in opts:
            t_after = carry_score + gain + roll_extra
            if check_lethal and t_after >= enemy_hp and t_after >= w.min_settle_score:
                can_kill = True
            if rem_after == 0:
                v = dp.state_value(t_after + total_hot_bonus, 6, core_badge, core_badge_level, blazing_state)
            else:
                v = dp.state_value(t_after, rem_after, core_badge, core_badge_level, blazing_state)
            if w.damage_cap_active:
                v = min(v, 1650.0)
            if v > best_val:
                best_val = v
        expected_v += prob * best_val
        if can_kill:
            lethal_prob += prob

    return expected_v, bust_prob, lethal_prob


def nonuniform_pool_ev_lift(
    rem_dice: Sequence[RolledDie],
    rules,
    core_badge: CoreBadgeArchetype,
    elixir_pip: Optional[int] = None,
    benefit_marks: int = 0,
    hot_dice_triggered: bool = False,
) -> float:
    """Principled EV lift for 4..6 remaining dice derived directly from each die's face_probs delta."""
    lift = 0.0
    rem_ids = [d.dice_id for d in rem_dice if d.dice_id]
    for d in rem_dice:
        dist = die_face_distribution(d, rules, core_badge, elixir_pip, benefit_marks, hot_dice_triggered)
        p15 = dist[0] + dist[4]
        weight_15 = 320.0 if core_badge == CoreBadgeArchetype.DEEP_ROCK else 180.0
        lift += (p15 - 1.0 / 3.0) * weight_15
        if core_badge == CoreBadgeArchetype.DEEP_ROCK:
            p_odd = dist[0] + dist[2] + dist[4]
            lift += max(0.0, p_odd - 0.5) * 160.0
        if d.dice_id == 80893014:
            lift += 55.0
        if d.dice_id == 80893035 and d.pip in (1, 5):
            lift += 65.0
    if not hot_dice_triggered and 80893009 in rem_ids:
        lift += 160.0 if core_badge == CoreBadgeArchetype.RESONANCE else 90.0
    if core_badge == CoreBadgeArchetype.RESONANCE and rem_ids.count(80893010) >= 2:
        lift += 90.0
    if core_badge == CoreBadgeArchetype.DANCE and (rem_ids.count(80893015) >= 2 or rem_ids.count(80893017) >= 2):
        lift += 75.0
    return lift
