"""Pure parsing and merge helpers for scanning the in-game Resonator roster."""

import re

import cv2
import numpy as np

from src.endgame.characters import ROVER, ROVER_FORMS, all_characters, match_member
from src.endgame.roster import MAX_CHAIN, RosterBook

REF_WIDTH = 2560
# 共鸣链界面 6 个节点在 2560x1440 下的大致中心比例坐标
CHAIN_NODE_RATIOS = (
    (0.615, 0.250),
    (0.715, 0.340),
    (0.750, 0.480),
    (0.715, 0.625),
    (0.615, 0.720),
    (0.510, 0.625),
)

_IGNORED_LABELS = frozenset({
    '属性', '屬性', '武器', '声骸', '聲骸', '共鸣链', '共鳴鏈', '技能', '等级', '等級',
    '共鸣者', '共鳴者', '详情', '詳情', '档案', '檔案', '资料', '資料', '突破', '培养', '培養',
    '已激活', '未激活', '解锁', '解鎖',
})
_EXPLICIT_CHAIN_RE = re.compile(r'(\d)\s*[/／]\s*6|([0-6])\s*链|([0-6])\s*鏈')


def parse_resonator_name(texts):
    """Extract canonical character class name from Resonator-screen OCR boxes/strings."""
    known = all_characters()
    for item in texts or ():
        raw = getattr(item, 'name', item)
        text = str(raw or '').strip()
        if not text or text in _IGNORED_LABELS:
            continue
        cleaned = re.sub(r'Lv\.?\s*\d+|\d+级|\d+級', '', text, flags=re.IGNORECASE).strip()
        if not cleaned or cleaned in _IGNORED_LABELS:
            continue
        matched = match_member(cleaned, known)
        if matched is not None:
            return matched
        if '漂泊者' in cleaned:
            return ROVER
    return None


def parse_chain_count(texts):
    """Extract explicit chain count (0..6) from OCR texts if present, else None."""
    joined = ' '.join(str(getattr(item, 'name', item) or '').strip() for item in (texts or ()))
    match = _EXPLICIT_CHAIN_RE.search(joined)
    if match:
        digit = next((g for g in match.groups() if g is not None), None)
        if digit is not None:
            return max(0, min(MAX_CHAIN, int(digit)))
    activated = len(re.findall(r'已激活|已解[锁鎖]', joined))
    if activated > 0:
        return max(0, min(MAX_CHAIN, activated))
    return None


def count_lit_chain_nodes(frame, ratios=CHAIN_NODE_RATIOS, patch_radius=18, sat_min=45, val_min=145):
    """Count lit Resonance Chain nodes (0..6) from a Resonator Chain screen frame."""
    if frame is None or not hasattr(frame, 'shape') or len(frame.shape) < 2:
        return None
    height, width = frame.shape[:2]
    if height <= 0 or width <= 0:
        return None
    radius = max(4, int(round(patch_radius * width / REF_WIDTH)))
    lit = 0
    for rx, ry in ratios:
        cx = int(round(rx * width))
        cy = int(round(ry * height))
        x1, x2 = max(0, cx - radius), min(width, cx + radius + 1)
        y1, y2 = max(0, cy - radius), min(height, cy + radius + 1)
        if x2 <= x1 or y2 <= y1:
            continue
        patch = frame[y1:y2, x1:x2]
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        lit_mask = (hsv[:, :, 1] >= sat_min) & (hsv[:, :, 2] >= val_min)
        if float(np.mean(lit_mask)) >= 0.12:
            lit += 1
    return min(MAX_CHAIN, lit)


def merge_scanned_roster(existing_book, scanned, replace_owned=True):
    """Merge ``{class_name: chain_or_none}`` into ``RosterBook``."""
    base = existing_book if isinstance(existing_book, RosterBook) else RosterBook()
    chains = dict(base.chains)
    rover_chains = dict(base.rover_chains)
    members = set() if replace_owned else set(base.members)
    rover_forms = set(ROVER_FORMS) if not base.rover_forms else set(base.rover_forms)

    for class_name, chain in (scanned or {}).items():
        if class_name == ROVER:
            if chain is not None:
                val = max(0, min(MAX_CHAIN, int(chain)))
                for form in rover_forms:
                    rover_chains[form] = val
            continue
        members.add(class_name)
        if chain is not None:
            chains[class_name] = max(0, min(MAX_CHAIN, int(chain)))

    return RosterBook(
        chains=chains,
        rover_chains=rover_chains,
        members=members,
        rover_forms=rover_forms,
    )
