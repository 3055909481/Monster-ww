# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Core data models for Cube Duel (FateDice) automation."""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class CoreBadgeArchetype(str, Enum):
    FATE = "fate"            # 80894001 命运徽记
    DEEP_ROCK = "deep_rock"  # 80894002 深岩徽记
    ELIXIR = "elixir"        # 80894003 灵药徽记
    RESONANCE = "resonance"  # 80894004 聚响徽记
    DANCE = "dance"          # 80894005 共舞徽记
    FLAME = "flame"          # 80894006 热焰徽记
    SLEEPLESS = "sleepless"  # 80894007 不夜徽记


ARCHETYPE_BY_CORE_BADGE_ID: Dict[int, CoreBadgeArchetype] = {
    80894001: CoreBadgeArchetype.FATE,
    80894002: CoreBadgeArchetype.DEEP_ROCK,
    80894003: CoreBadgeArchetype.ELIXIR,
    80894004: CoreBadgeArchetype.RESONANCE,
    80894005: CoreBadgeArchetype.DANCE,
    80894006: CoreBadgeArchetype.FLAME,
    80894007: CoreBadgeArchetype.SLEEPLESS,
}

ARCHETYPE_BY_NAME: Dict[str, CoreBadgeArchetype] = {
    "命运徽记": CoreBadgeArchetype.FATE,
    "深岩徽记": CoreBadgeArchetype.DEEP_ROCK,
    "灵药徽记": CoreBadgeArchetype.ELIXIR,
    "聚响徽记": CoreBadgeArchetype.RESONANCE,
    "共舞徽记": CoreBadgeArchetype.DANCE,
    "热焰徽记": CoreBadgeArchetype.FLAME,
    "不夜徽记": CoreBadgeArchetype.SLEEPLESS,
}

CORE_BADGE_CN: Dict[CoreBadgeArchetype, str] = {v: k for k, v in ARCHETYPE_BY_NAME.items()}


class BattlePhase(str, Enum):
    OUT_OF_BATTLE = "out_of_battle"
    LOADING_VS = "loading_vs"
    PLAYER_ROLL = "player_roll"
    PLAYER_SELECT = "player_select"
    ENEMY_TURN = "enemy_turn"
    ANIMATION_WAIT = "animation_wait"
    VICTORY = "victory"
    VICTORY_NEXT = "victory_next"
    DEFEAT = "defeat"
    POPUP_CLICK_CONTINUE = "popup_click_continue"
    POPUP_TUTORIAL = "popup_tutorial"
    UNKNOWN = "unknown"


class ActionType(str, Enum):
    ROLL = "roll"
    REROLL = "reroll"
    SETTLE = "settle"
    WAIT = "wait"


@dataclass(frozen=True)
class BadgeEffectSpec:
    badge_id: int
    name: str
    single_1_bonus: int = 0
    single_5_bonus: int = 0
    per_die_bonus: int = 0
    straight_mult: float = 0.0
    pair_mult: float = 0.0
    triple_bonus: int = 0
    all_score_mult: float = 0.0
    settle_low_threshold: int = 0
    settle_low_bonus: int = 0
    settle_high_threshold: int = 0
    settle_high_mult: float = 0.0
    hot_dice_bonus: int = 0
    bust_keep_ratio: float = 0.0


@dataclass(frozen=True)
class CoreBadgeDef:
    id: int
    name: str
    rarity: int
    archetype: CoreBadgeArchetype
    obtainable: bool
    effect_desc: str = ""
    proper_vals: Tuple[str, ...] = ()
    icon_file: str = ""


@dataclass(frozen=True)
class DiceDef:
    id: int
    name: str
    rarity: int
    is_red: bool
    max_count: int
    is_default: bool
    suit_id: int
    face_points: Tuple[int, ...]
    face_probs: Tuple[int, ...]
    special_face: Tuple[int, ...]
    proper_vals: Tuple[str, ...]
    desc: str
    archetype_tags: Tuple[str, ...] = ()
    icon_file: str = ""


@dataclass(frozen=True)
class BadgeDef:
    id: int
    name: str
    rarity: int
    proper_vals: Tuple[str, ...]
    desc: str
    archetype_tags: Tuple[str, ...] = ()
    icon_file: str = ""
    effect_spec: Optional[BadgeEffectSpec] = None


@dataclass(frozen=True)
class RolledDie:
    index: int
    pip: int
    center: Tuple[float, float]
    selected: bool = False
    dice_id: Optional[int] = None
    debuffed: bool = False


@dataclass(frozen=True)
class WeatherModifiers:
    """Active stage special effect (特殊效果) constraints parsed at battle start or mid-battle."""
    name: str = ""
    min_select_count: int = 1
    max_select_count: int = 10
    min_settle_score: int = 0
    single_die_extra_pips: Tuple[int, ...] = ()
    avoid_select_one: bool = False
    avoid_even_select: bool = False
    high_bust_penalty: bool = False
    reroll_halve_risk: bool = False
    require_hot_dice_to_kill: bool = False
    penalized_pips: Tuple[int, ...] = ()
    penalized_mult: float = 1.0
    prefer_hot_dice: bool = False
    prefer_single_die: bool = False
    odd_turn_penalty: bool = False
    early_turns_penalty: bool = False
    odd_turn_penalty_pct: float = 0.0
    early_turns_penalty_pct: float = 0.0
    no_hot_dice_penalty_pct: float = 0.0
    disable_badges: bool = False
    damage_cap_active: bool = False
    select_self_damage: bool = False
    avoid_pair_triple_damage: bool = False

    def is_non_empty(self) -> bool:
        """Return True if a known stage special effect name or any non-default rule modifier is active."""
        return bool(
            self.name.strip()
            or self.min_select_count > 1
            or self.max_select_count < 10
            or self.min_settle_score > 0
            or self.single_die_extra_pips
            or self.avoid_select_one
            or self.avoid_even_select
            or self.high_bust_penalty
            or self.reroll_halve_risk
            or self.require_hot_dice_to_kill
            or self.penalized_pips
            or self.prefer_hot_dice
            or self.prefer_single_die
            or self.odd_turn_penalty
            or self.early_turns_penalty
            or self.odd_turn_penalty_pct > 0.0
            or self.early_turns_penalty_pct > 0.0
            or self.no_hot_dice_penalty_pct > 0.0
            or self.disable_badges
            or self.damage_cap_active
            or self.select_self_damage
            or self.avoid_pair_triple_damage
        )


@dataclass
class TurnTrackers:
    """Per-turn and once-per-battle effect trackers for accurate scoring and DP evaluation."""
    select_count: int = 0
    picked_pips_mask: int = 0
    first_triple_used: bool = False
    first_4plus_used: bool = False
    first_2minus_used: bool = False
    first_4straight_used: bool = False
    first_2pairs_used: bool = False
    walkman_used: bool = False
    camera_active: bool = False
    dance_l3_used: bool = False
    elixir_triggers_used: int = 0
    is_first_roll_of_turn: bool = True
    fool_ship_used_in_battle: bool = False
    prev_turn_busted: bool = False
    heat_energy: float = 0.0

    def reset_for_new_turn(self, prev_busted: bool = False) -> None:
        self.select_count = 0
        self.picked_pips_mask = 0
        self.first_triple_used = False
        self.first_4plus_used = False
        self.first_2minus_used = False
        self.first_4straight_used = False
        self.first_2pairs_used = False
        self.walkman_used = False
        self.camera_active = False
        self.dance_l3_used = False
        self.elixir_triggers_used = 0
        self.is_first_roll_of_turn = True
        self.prev_turn_busted = prev_busted


@dataclass
class BattleState:
    phase: BattlePhase
    player_hp: Optional[int] = None
    enemy_hp: Optional[int] = None
    turn_score: int = 0
    kept_dice_count: int = 0
    active_dice: List[RolledDie] = field(default_factory=list)
    core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE
    is_speed_2x: Optional[bool] = None
    has_no_combo_hint: bool = False
    elixir_pip: Optional[int] = None
    blazing_state: bool = False
    benefit_marks: int = 0
    hot_dice_triggered: bool = False
    turn_number: int = 1
    weather: WeatherModifiers = field(default_factory=WeatherModifiers)
    core_badge_level: int = 3
    equipped_badge_ids: Tuple[int, ...] = ()
    equipped_dice_pool: Tuple[int, ...] = ()
    remaining_dice_pool: Tuple[int, ...] = ()
    turn_trackers: TurnTrackers = field(default_factory=TurnTrackers)
    settle_mod_pct: Optional[float] = None


@dataclass(frozen=True)
class ComboChoice:
    die_indices: Tuple[int, ...]
    gain_score: int
    remaining_dice: int
    combo_labels: Tuple[str, ...]


@dataclass(frozen=True)
class BattleDecision:
    action: ActionType
    select_indices: Tuple[int, ...] = ()
    expected_turn_score: int = 0
    reason: str = ""
    alternatives_summary: str = ""


@dataclass(frozen=True)
class LoadoutPlan:
    core_badge_id: int
    dice_ids: Tuple[int, ...]
    badge_ids: Tuple[int, ...]
    estimated_ev_per_turn: float
    bust_rate: float
    summary: str
