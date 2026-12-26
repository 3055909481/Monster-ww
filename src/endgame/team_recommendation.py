"""按当前账号当前 3 人配队自动推荐轴（纯函数，无 Qt 依赖）。

核心规则：
- 只做**精确 3 人配队匹配**（规范化后集合完全相等）；
- **找不到精确匹配时一律返回 None，绝不硬推或兜底**；
- 多份匹配时优先顺序：轮椅 > 普通 > 内置 > 进阶 > 其它（过滤刷图 4C 轴），
  其次本地可用优先、命座要求满足优先、版本号较新优先。
"""
import re

from src.char.CustomCharLoader import normalize_team

RECOMMENDED_SUFFIX = '（推荐）'

_KIND_RANK = {
    'wheelchair': 0,
    'normal': 1,
    'native': 2,
    'generic': 2,
    'advanced': 3,
    'own': 4,
    'fill': 5,
    'farm': 99,
}


def format_recommended_label(label: str) -> str:
    """在显示文本后追加「（推荐）」，避免重复拼接。"""
    text = str(label or '')
    if text.endswith(RECOMMENDED_SUFFIX):
        return text
    return f'{text}{RECOMMENDED_SUFFIX}'


def _safe_normalize_team(team):
    if not team:
        return None
    if isinstance(team, str):
        parts = [p.strip() for p in re.split(r'[,，/、__]+', team) if p.strip()]
    else:
        parts = list(team)
    if len(parts) != 3:
        return None
    try:
        return normalize_team(parts)
    except (ValueError, TypeError):
        return None


def teams_match_exact(team_a, team_b) -> bool:
    """两侧规范化后都恰好为 3 名不同角色且集合完全相等。"""
    norm_a = _safe_normalize_team(team_a)
    norm_b = _safe_normalize_team(team_b)
    return norm_a is not None and norm_b is not None and norm_a == norm_b


def _entry_team(entry):
    if isinstance(entry, dict):
        if 'members' in entry and entry['members']:
            return entry['members']
        if 'team_classes' in entry and entry['team_classes']:
            return entry['team_classes']
        raw = entry.get('team')
        if raw:
            return raw
        return None
    return getattr(entry, 'members', None) or getattr(entry, 'team', None)


def _infer_kind(entry) -> str:
    if isinstance(entry, dict):
        kind = str(entry.get('kind') or '').strip().lower()
        if kind:
            return kind
        text = ' '.join(
            str(entry.get(k) or '') for k in ('name', 'description', 'title', 'filename')
        ).casefold()
    else:
        kind = str(getattr(entry, 'kind', '') or '').strip().lower()
        if kind:
            return kind
        text = ' '.join(
            str(getattr(entry, k, '') or '') for k in ('name', 'title', 'description', 'filename')
        ).casefold()
    if any(kw in text for kw in ('4c', '速刷', '刷图', '单人刷', '刷声骸')):
        return 'farm'
    if any(kw in text for kw in ('轮椅', '輪椅', '高容错', '高容錯')):
        return 'wheelchair'
    if any(kw in text for kw in ('椰果', '极限', '極限', '进阶', '進階')):
        return 'advanced'
    return 'normal'


def _version_tuple(version_str):
    nums = [int(x) for x in re.findall(r'\d+', str(version_str or ''))]
    return tuple(nums) if nums else (0,)


def _parse_chain_req(entry) -> dict:
    """尝试从条目文本或字段提取命座要求 {char_key: min_chain}（简化容错）。"""
    if isinstance(entry, dict):
        req = entry.get('chains')
        if isinstance(req, dict):
            return {str(k).casefold(): int(v) for k, v in req.items() if isinstance(v, (int, float))}
    else:
        req = getattr(entry, 'chains', None)
        if isinstance(req, dict):
            return {str(k).casefold(): int(v) for k, v in req.items() if isinstance(v, (int, float))}
    return {}


def _roster_chains(roster) -> dict:
    """从 roster 对象/字典中提取 {char_name_lower: chain}。"""
    if not roster:
        return {}
    mapping = {}
    items = None
    if isinstance(roster, dict):
        items = roster.items()
    elif hasattr(roster, 'owned') and isinstance(roster.owned, dict):
        items = roster.owned.items()
    if not items:
        return {}
    for name, info in items:
        if isinstance(info, dict):
            chain = info.get('chain', info.get('constellation', 0))
        elif hasattr(info, 'chain'):
            chain = info.chain
        elif isinstance(info, (int, float)):
            chain = info
        else:
            chain = 0
        try:
            mapping[str(name).casefold()] = int(chain or 0)
        except (TypeError, ValueError):
            mapping[str(name).casefold()] = 0
    return mapping


def _chains_satisfied(entry, roster_map) -> bool:
    if not roster_map:
        return True
    reqs = _parse_chain_req(entry)
    for key, min_c in reqs.items():
        if roster_map.get(key, 0) < min_c:
            return False
    return True


def pick_recommended_team_key(current_team, team_keys):
    """在本地队伍列表 `team_keys` 中查找与 `current_team` 精确 3 人匹配的队伍 key。找不到返回 None。"""
    target = _safe_normalize_team(current_team)
    if target is None or not team_keys:
        return None
    for key in team_keys:
        if _safe_normalize_team(key) == target:
            return key
    return None


def _entry_id(entry, index):
    if isinstance(entry, dict):
        for k in ('filename', 'id', 'value', 'name'):
            val = entry.get(k)
            if val:
                return val
        return index
    for k in ('filename', 'id', 'value', 'name'):
        val = getattr(entry, k, None)
        if val:
            return val
    return index


def pick_recommended_workshop_entry(current_team, entries, roster=None):
    """仅筛选与 `current_team` 精确 3 人匹配的工坊条目，返回最优条目标识；找不到返回 None。"""
    target = _safe_normalize_team(current_team)
    if target is None or not entries:
        return None
    matched = []
    roster_map = _roster_chains(roster)
    for idx, entry in enumerate(entries):
        if not teams_match_exact(target, _entry_team(entry)):
            continue
        kind = _infer_kind(entry)
        if kind == 'farm':
            continue
        local = bool(entry.get('local') if isinstance(entry, dict) else getattr(entry, 'local', False))
        ver = entry.get('version', '') if isinstance(entry, dict) else getattr(entry, 'version', '')
        chains_ok = _chains_satisfied(entry, roster_map)
        score_key = (
            0 if chains_ok else 1,
            _KIND_RANK.get(kind, 10),
            0 if local else 1,
            tuple(-x for x in _version_tuple(ver)),
            idx,
        )
        matched.append((score_key, _entry_id(entry, idx)))
    if not matched:
        return None
    matched.sort(key=lambda pair: pair[0])
    return matched[0][1]


def pick_recommended_axis_choice(current_team, choices):
    """仅筛选与 `current_team` 精确 3 人匹配的 `AxisChoice`，返回最优 `choice.value`；找不到返回 None。"""
    target = _safe_normalize_team(current_team)
    if target is None or not choices:
        return None
    matched = []
    for idx, choice in enumerate(choices):
        team = getattr(choice, 'team', None)
        if not teams_match_exact(target, team):
            continue
        kind = str(getattr(choice, 'kind', '') or '').strip().lower() or _infer_kind(choice)
        if kind == 'farm':
            continue
        local = bool(getattr(choice, 'local', False))
        value = getattr(choice, 'value', None)
        if value is None:
            continue
        score_key = (
            _KIND_RANK.get(kind, 10),
            0 if local else 1,
            idx,
        )
        matched.append((score_key, value))
    if not matched:
        return None
    matched.sort(key=lambda pair: pair[0])
    return matched[0][1]
