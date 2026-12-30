# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Parse FateDice special effect (特殊效果 / dicegameweather) text into rule modifiers."""
import re

from .models import WeatherModifiers

# Normalize Roman numerals that OCR often confuses (Ⅰ/I/1, Ⅱ/II, Ⅲ/III, Ⅳ/IV, Ⅴ/V, Ⅶ/VII, Ⅷ/VIII)
ROMAN_FOLD = str.maketrans({
    "Ⅰ": "I",
    "Ⅱ": "II",
    "Ⅲ": "III",
    "Ⅳ": "IV",
    "Ⅴ": "V",
    "Ⅵ": "VI",
    "Ⅶ": "VII",
    "Ⅷ": "VIII",
    "Ⅸ": "IX",
    "Ⅹ": "X",
    "·": "",
    "・": "",
    ".": "",
    " ": "",
})


def _norm(text: str) -> str:
    s = (text or "").translate(ROMAN_FOLD).upper()
    # Fix common OCR garbles of Roman III (e.g. "IⅧI" -> "IVIIII", "ILL", "111", "I川")
    s = re.sub(r"(?:IVIIII|I川|川|ILL|LII|111)$", "III", s)
    return s


def parse_weather(name_text: str, desc_text: str = "") -> WeatherModifiers:
    """Parse OCR'd special effect name and/or rule description into structured WeatherModifiers."""
    raw_name = (name_text or "").strip()
    n = _norm(raw_name)
    d = (desc_text or "").replace(" ", "")

    min_select = 1
    max_select = 10
    min_settle = 0
    single_extra = ()
    avoid_one = False
    avoid_even = False
    high_bust = False
    reroll_halve = False
    need_hot_kill = False
    penalized_pips = ()
    penalized_mult = 1.0
    prefer_hot_dice = False
    prefer_single_die = False
    odd_turn_penalty = False
    early_turns_penalty = False
    odd_turn_penalty_pct = 0.0
    early_turns_penalty_pct = 0.0
    no_hot_dice_penalty_pct = 0.0
    disable_badges = False
    damage_cap_active = False
    select_self_damage = False
    avoid_pair_triple_damage = False

    # 1. 倾覆·Ⅰ: 每次选取方块的数量必须大于1
    if n in ("倾覆I", "倾覆1") or "必须大于1" in d or "仅1枚可以选取" in d:
        min_select = 2

    # 2. 律令·Ⅲ: 每次选取的方块数量不能多于4枚
    if n in ("律令III", "律令3") or "不能多于4" in d or "多于4枚" in d:
        max_select = 4

    # 3. 焚燃·Ⅴ: 单回合分数小于500结算清空
    if n in ("焚燃V", "焚燃5") or ("小于500" in d and "清空" in d):
        min_settle = 500

    # 4. 丰饶·IV: 剩余1枚方块时投掷出2或6点可单选
    if n in ("丰饶IV", "丰饶4") or "2或6点" in d:
        single_extra = (2, 6)

    # 5. 焚燃·Ⅷ: 正好选取1枚方块受到300点伤害
    if n in ("焚燃VIII", "焚燃8") or "正好选取1枚" in d or "仅选取1枚" in d:
        avoid_one = True

    # 6. 倾覆·Ⅶ: 选取偶数个方块受到444点伤害
    if n in ("倾覆VII", "倾覆7") or "偶数个方块" in d or "444点" in d:
        avoid_even = True

    # 7. 焚燃·Ⅰ / 衡平·Ⅷ: 空掷受到500点伤害
    if n in ("焚燃I", "焚燃1", "衡平VIII", "衡平8") or ("空掷" in d and "500点" in d):
        high_bust = True

    # 8. 焚燃·Ⅲ: 每次重投30%概率分数减半
    if n in ("焚燃III", "焚燃3") or ("分数减半" in d) or ("重投" in d and "减半" in d):
        reroll_halve = True

    # 9. 倾覆·Ⅱ: 除非触发连击，否则对手生命值无法降至1点以下
    if n in ("倾覆II", "倾覆2") or "降低至1点以下" in d:
        need_hot_kill = True

    # 10. 衡平·Ⅹ: 包含1点和5点的所有分数组合基础分数降低
    if n in ("衡平X", "衡平10") or (("1点" in d and "5点" in d) and "降低" in d):
        penalized_pips = (1, 5)
        penalized_mult = 0.55

    # 11. 未触发连击结算降低 / 连击额外提高 (含丰饶·X、40110)
    if ("未能触发" in d and "连击" in d) or n in ("丰饶X", "丰饶10"):
        prefer_hot_dice = True
        if "未能触发" in d and "降低" in d:
            m_nh = re.search(r"降低(\d{1,2})%", d)
            no_hot_dice_penalty_pct = (int(m_nh.group(1)) / 100.0) if m_nh else 0.40

    # 12. 单方块基础分提高、其他组合降低
    if "单方块" in d and "其他分数组合" in d and "降低" in d:
        prefer_single_die = True

    # 13. 律令·Ⅺ: 奇数回合获得的所有分数降低15% (结算时生效)
    if n in ("律令XI", "律令11") or ("奇数回合" in d and "降低" in d):
        odd_turn_penalty = True
        m_odd = re.search(r"奇数回合.*?降低(\d{1,2})%", d)
        odd_turn_penalty_pct = (int(m_odd.group(1)) / 100.0) if m_odd else 0.15

    # 14. 丰饶·XII: 前两回合所有分数降低30% (结算时生效)
    if n in ("丰饶XII", "丰饶12") or ("前两回合" in d and "降低" in d):
        early_turns_penalty = True
        m_early = re.search(r"前两回合.*?降低(\d{1,2})%", d)
        early_turns_penalty_pct = (int(m_early.group(1)) / 100.0) if m_early else 0.30

    # 15. 倾覆·Ⅳ: 对手无视我方装备的「残象徽记」和「收藏品」效果
    if n in ("倾覆IV", "倾覆4") or ("无视我方" in d and ("徽记" in d or "收藏品" in d)):
        disable_badges = True

    # 16. 律令·Ⅶ: 对手单次受到的伤害有上限封顶
    if n in ("律令VII", "律令7") or ("单次受到" in d and "只会受到" in d):
        damage_cap_active = True

    # 17. 焚燃·Ⅵ: 每次完成选取时自身受到伤害
    if n in ("焚燃VI", "焚燃6") or ("每次完成选取" in d and "伤害" in d):
        select_self_damage = True

    # 18. 40406: 选取同点/三对/对子时自身受到伤害
    if ("同点" in d and "对子" in d and "自身受到" in d and "伤害" in d):
        avoid_pair_triple_damage = True

    # Extract concise display name if name_text has leading/trailing OCR noise (e.g. "44衡平·IV" -> "衡平·IV")
    display_name = raw_name
    m_name = re.search(r"(衡平|倾覆|律令|焚燃|丰饶)[·・.]?[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX\d]+", raw_name or "")
    if m_name:
        display_name = m_name.group(0)
    elif not display_name and d:
        m = re.search(r"(衡平|倾覆|律令|焚燃|丰饶)[·・.]?[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX\d]+", d)
        if m:
            display_name = m.group(0)

    return WeatherModifiers(
        name=display_name,
        min_select_count=min_select,
        max_select_count=max_select,
        min_settle_score=min_settle,
        single_die_extra_pips=single_extra,
        avoid_select_one=avoid_one,
        avoid_even_select=avoid_even,
        high_bust_penalty=high_bust,
        reroll_halve_risk=reroll_halve,
        require_hot_dice_to_kill=need_hot_kill,
        penalized_pips=penalized_pips,
        penalized_mult=penalized_mult,
        prefer_hot_dice=prefer_hot_dice,
        prefer_single_die=prefer_single_die,
        odd_turn_penalty=odd_turn_penalty,
        early_turns_penalty=early_turns_penalty,
        odd_turn_penalty_pct=odd_turn_penalty_pct,
        early_turns_penalty_pct=early_turns_penalty_pct,
        no_hot_dice_penalty_pct=no_hot_dice_penalty_pct,
        disable_badges=disable_badges,
        damage_cap_active=damage_cap_active,
        select_self_damage=select_self_damage,
        avoid_pair_triple_damage=avoid_pair_triple_damage,
    )
