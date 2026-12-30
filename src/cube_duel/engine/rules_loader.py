# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Load and index compiled FateDice rules from data/fatedice_rules.json."""
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .models import (
    ARCHETYPE_BY_CORE_BADGE_ID,
    BadgeDef,
    BadgeEffectSpec,
    CoreBadgeArchetype,
    CoreBadgeDef,
    DiceDef,
)

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "data" / "fatedice_rules.json"


def _infer_tags(desc: str) -> Tuple[str, ...]:
    tags = []
    if "灵药" in desc:
        tags.append(CoreBadgeArchetype.ELIXIR.value)
    if "炽炎" in desc or "灼热能量" in desc:
        tags.append(CoreBadgeArchetype.FLAME.value)
    if "收益标记" in desc or "徽记任务" in desc:
        tags.append(CoreBadgeArchetype.SLEEPLESS.value)
    if "对子" in desc or "同点" in desc or "相同结果" in desc:
        tags.append(CoreBadgeArchetype.RESONANCE.value)
    if "顺子" in desc or "相邻结果" in desc or "不同点数" in desc:
        tags.append(CoreBadgeArchetype.DANCE.value)
    if "1\\5点" in desc or "1/5点" in desc or "1或5点" in desc or "单方块" in desc:
        tags.append(CoreBadgeArchetype.DEEP_ROCK.value)
    if not tags:
        tags.append("universal")
    return tuple(dict.fromkeys(tags))


class RulesRepository:
    def __init__(self, rules_path: Optional[Path] = None):
        path = Path(rules_path) if rules_path else DEFAULT_RULES_PATH
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.meta: dict = raw.get("meta", {})
        self.dice_equip_max: int = int(self.meta.get("dice_equip_max", 6))
        self.red_dice_equip_max: int = int(self.meta.get("red_dice_equip_max", 1))
        self.badge_equip_max: int = int(self.meta.get("badge_equip_max", 3))

        self.core_badges: Dict[int, CoreBadgeDef] = {}
        self.core_badges_by_name: Dict[str, CoreBadgeDef] = {}
        for cb in raw.get("core_badges", []):
            cb_id = int(cb["id"])
            if cb_id not in ARCHETYPE_BY_CORE_BADGE_ID:
                continue
            levels = cb.get("levels") or []
            l1 = levels[0] if levels else {}
            item = CoreBadgeDef(
                id=cb_id,
                name=cb["name"],
                rarity=int(cb.get("rarity", 1)),
                archetype=ARCHETYPE_BY_CORE_BADGE_ID[cb_id],
                obtainable=bool(cb.get("obtainable", True)),
                effect_desc=l1.get("effect_desc", ""),
                proper_vals=tuple(str(v) for v in l1.get("proper_vals", [])),
                icon_file=cb.get("icon_file", ""),
            )
            self.core_badges[cb_id] = item
            self.core_badges_by_name[item.name] = item

        self.dice: Dict[int, DiceDef] = {}
        self.dice_by_name: Dict[str, DiceDef] = {}
        for d in raw.get("dice", []):
            item = DiceDef(
                id=int(d["id"]),
                name=d["name"],
                rarity=int(d.get("rarity", 1)),
                is_red=bool(d.get("is_red", False)),
                max_count=int(d.get("max_count", 1)),
                is_default=bool(d.get("is_default", False)),
                suit_id=int(d.get("suit_id", 0)),
                face_points=tuple(int(x) for x in d.get("face_points", [1, 2, 3, 4, 5, 6])),
                face_probs=tuple(int(x) for x in d.get("face_probs", [1000] * 6)),
                special_face=tuple(int(x) for x in d.get("special_face", [0])),
                proper_vals=tuple(str(x) for x in d.get("proper_vals", [])),
                desc=d.get("desc", ""),
                archetype_tags=_infer_tags(d.get("desc", "")),
                icon_file=d.get("icon_file", ""),
            )
            self.dice[item.id] = item
            self.dice_by_name[item.name] = item

        self.badges: Dict[int, BadgeDef] = {}
        self.badges_by_name: Dict[str, BadgeDef] = {}
        for b in raw.get("badges", []):
            es = b.get("effect_spec") or {}
            spec = BadgeEffectSpec(
                badge_id=int(b["id"]),
                name=b["name"],
                single_1_bonus=int(es.get("single_1_bonus", 0)),
                single_5_bonus=int(es.get("single_5_bonus", 0)),
                per_die_bonus=int(es.get("per_die_bonus", 0)),
                straight_mult=float(es.get("straight_mult", 0.0)),
                pair_mult=float(es.get("pair_mult", 0.0)),
                triple_bonus=int(es.get("triple_bonus", 0)),
                all_score_mult=float(es.get("all_score_mult", 0.0)),
                settle_low_threshold=int(es.get("settle_low_threshold", 0)),
                settle_low_bonus=int(es.get("settle_low_bonus", 0)),
                settle_high_threshold=int(es.get("settle_high_threshold", 0)),
                settle_high_mult=float(es.get("settle_high_mult", 0.0)),
                hot_dice_bonus=int(es.get("hot_dice_bonus", 0)),
                bust_keep_ratio=float(es.get("bust_keep_ratio", 0.0)),
            )
            item = BadgeDef(
                id=int(b["id"]),
                name=b["name"],
                rarity=int(b.get("rarity", 1)),
                proper_vals=tuple(str(x) for x in b.get("proper_vals", [])),
                desc=b.get("desc", ""),
                archetype_tags=_infer_tags(b.get("desc", "")),
                icon_file=b.get("icon_file", ""),
                effect_spec=spec,
            )
            self.badges[item.id] = item
            self.badges_by_name[item.name] = item

        # Map sorted tuple of points -> base score from dicegamescorelist.json
        self.score_table: Dict[Tuple[int, ...], int] = {}
        for s in raw.get("score_list", []):
            key = tuple(sorted(int(p) for p in s["points"]))
            self.score_table[key] = int(s["score"])

    def find_dice_by_name(self, name: str) -> Optional[DiceDef]:
        cleaned = (name or "").strip().replace(" ", "")
        if cleaned in self.dice_by_name:
            return self.dice_by_name[cleaned]
        for k, v in self.dice_by_name.items():
            if k in cleaned or cleaned in k:
                return v
        return None

    def find_badge_by_name(self, name: str) -> Optional[BadgeDef]:
        cleaned = (name or "").strip().replace(" ", "")
        if cleaned in self.badges_by_name:
            return self.badges_by_name[cleaned]
        for k, v in self.badges_by_name.items():
            if k in cleaned or cleaned in k:
                return v
        return None

    def all_dice(self) -> List[DiceDef]:
        return list(self.dice.values())

    def all_badges(self) -> List[BadgeDef]:
        return list(self.badges.values())
