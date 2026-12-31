# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Battle screen phase recognition, diamond pip detection, and HUD OCR."""
import re
import struct
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    from ..engine.models import (
        ARCHETYPE_BY_CORE_BADGE_ID,
        ARCHETYPE_BY_NAME,
        BattlePhase,
        BattleState,
        CoreBadgeArchetype,
        RolledDie,
        WeatherModifiers,
    )
    from ..engine.weather_parser import parse_weather
except ImportError:
    from engine.models import (
        ARCHETYPE_BY_CORE_BADGE_ID,
        ARCHETYPE_BY_NAME,
        BattlePhase,
        BattleState,
        CoreBadgeArchetype,
        RolledDie,
        WeatherModifiers,
    )
    from engine.weather_parser import parse_weather
from .digit_recognizer import DigitRecognizer
from .icon_matcher import IconMatcher
from .regions import BattleRegions, Rect

DIGIT_RE = re.compile(r"\d+")
PIP_RE = re.compile(r"[1-6]")

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "templates"


def _crop_norm(frame: np.ndarray, rect: Rect) -> np.ndarray:
    h, w = frame.shape[:2]
    x1 = max(0, min(w - 1, int(rect[0] * w)))
    y1 = max(0, min(h - 1, int(rect[1] * h)))
    x2 = max(x1 + 1, min(w, int(rect[2] * w)))
    y2 = max(y1 + 1, min(h, int(rect[3] * h)))
    return frame[y1:y2, x1:x2]


def _badge_red_ratio(red: np.ndarray) -> float:
    """Ignore warm wood grain outside the diamond while keeping the full patch as denominator."""
    h, w = red.shape
    y, x = np.ogrid[:h, :w]
    diamond = np.abs(y - h // 2) + np.abs(x - w // 2) <= min(h, w) // 2
    return float(np.mean(red & diamond))


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img.astype(np.float32)
    # Works for both BGR (OpenCV/AppRuntime) and RGB (PIL) with negligible difference for white-on-dark digits
    return (0.299 * img[:, :, 2] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 0]).astype(np.float32)


def _ncc_match(search_gray: np.ndarray, tmpl_gray: np.ndarray) -> np.ndarray:
    """Pure-numpy normalized cross-correlation (fallback when cv2 is unavailable offline)."""
    try:
        import cv2
        return cv2.matchTemplate(search_gray.astype(np.float32), tmpl_gray.astype(np.float32), cv2.TM_CCOEFF_NORMED)
    except Exception:
        pass
    th, tw = tmpl_gray.shape
    sh, sw = search_gray.shape
    if sh < th or sw < tw:
        return np.zeros((1, 1), dtype=np.float32)
    t_mean = tmpl_gray.mean()
    t_zero = tmpl_gray - t_mean
    t_norm = float(np.sqrt(np.sum(t_zero * t_zero))) + 1e-6

    # Sliding window view via stride_tricks (fast for small 100px-tall pip band)
    shape = (sh - th + 1, sw - tw + 1, th, tw)
    strides = search_gray.strides + search_gray.strides
    windows = np.lib.stride_tricks.as_strided(search_gray, shape=shape, strides=strides)
    w_mean = windows.mean(axis=(2, 3), keepdims=True)
    w_zero = windows - w_mean
    w_norm = np.sqrt(np.sum(w_zero * w_zero, axis=(2, 3))) + 1e-6
    num = np.sum(w_zero * t_zero, axis=(2, 3))
    return (num / (w_norm * t_norm)).astype(np.float32)


def _ocr_text(task, rect: Rect) -> str:
    """Read concatenated OCR text inside a normalized rectangle using AppRuntime task.ocr()."""
    if not hasattr(task, "ocr"):
        return ""
    try:
        boxes = task.ocr(rect[0], rect[1], rect[2], rect[3])
    except TypeError:
        try:
            boxes = task.ocr(box=task.box_of_screen(rect[0], rect[1], rect[2], rect[3]))
        except Exception:
            return ""
    except Exception:
        return ""
    if not boxes:
        return ""
    return "".join(getattr(b, "name", "") or "" for b in boxes).strip()


def _parse_int(text: str) -> Optional[int]:
    cleaned = (text or "").replace(",", "").replace(" ", "")
    m = DIGIT_RE.search(cleaned)
    return int(m.group(0)) if m else None


def _load_png_rgb(path: Path) -> np.ndarray:
    """Load an uncompressed/standard 8-bit RGB/RGBA PNG using cv2, PIL, or pure-stdlib fallback."""
    try:
        import cv2
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is not None:
            return img[:, :, ::-1]
    except Exception:
        pass
    try:
        from PIL import Image
        return np.asarray(Image.open(path).convert("RGB"))
    except Exception:
        pass

    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Not a PNG file: {path}")
    pos = 8
    idat = bytearray()
    w = h = color_type = 0
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, _, color_type = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    bpp = 3 if color_type == 2 else 4
    data = zlib.decompress(bytes(idat))
    stride = w * bpp
    out = np.zeros((h, w, bpp), dtype=np.uint8)
    raw_rows = np.frombuffer(data, dtype=np.uint8).reshape(h, stride + 1)
    for y in range(h):
        ftype = int(raw_rows[y, 0])
        row = raw_rows[y, 1:].copy()
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (int(row[i]) + int(row[i - bpp])) & 0xFF
        elif ftype == 2 and y > 0:
            row = ((row.astype(np.uint16) + out[y - 1].reshape(-1)) & 0xFF).astype(np.uint8)
        elif ftype == 3:
            up = out[y - 1].reshape(-1) if y > 0 else np.zeros(stride, dtype=np.uint8)
            for i in range(stride):
                left = int(row[i - bpp]) if i >= bpp else 0
                row[i] = (int(row[i]) + ((left + int(up[i])) >> 1)) & 0xFF
        elif ftype == 4:
            up = out[y - 1].reshape(-1) if y > 0 else np.zeros(stride, dtype=np.uint8)
            for i in range(stride):
                a = int(row[i - bpp]) if i >= bpp else 0
                b = int(up[i])
                c = int(up[i - bpp]) if (y > 0 and i >= bpp) else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (int(row[i]) + pr) & 0xFF
        out[y] = row.reshape(w, bpp)
    return out[:, :, :3]


class BattleRecognizer:
    """Reads FateDice battle phase, HUD Core Badge & Collectibles, active dice pips & 3D IDs, scores, and HP."""

    def __init__(self, templates_dir: Optional[Path] = None, pip_threshold: float = 0.72):
        self.templates_dir = Path(templates_dir) if templates_dir else DEFAULT_TEMPLATES_DIR
        self.pip_threshold = pip_threshold
        self._pip_templates: Dict[int, List[np.ndarray]] = {}
        self._elixir_templates: Dict[int, np.ndarray] = {}
        self._icon_matcher = IconMatcher()
        self._digit_recognizer = DigitRecognizer()
        self._load_pip_templates()
        self._load_elixir_templates()

    def _load_elixir_templates(self) -> None:
        elixir_dir = self.templates_dir / "elixir"
        if not elixir_dir.exists():
            return
        for pip_val in (2, 3, 4, 6):
            p = elixir_dir / f"elixir_{pip_val}.png"
            if not p.exists():
                continue
            try:
                from PIL import Image
                rgba = np.asarray(Image.open(p).convert("RGBA"))
                # Alpha channel captures the exact white diamond pip silhouette over the badge background
                self._elixir_templates[pip_val] = rgba[:, :, 3].astype(np.float32)
            except Exception:
                self._elixir_templates[pip_val] = _to_gray(_load_png_rgb(p))

    def detect_hud_elixir_pip(self, frame: Optional[np.ndarray], threshold: float = 0.58) -> Optional[int]:
        """Detect active 灵药点数 (2/3/4/6) emblem on bottom-left Core Badge hexagon via alpha-shape NCC."""
        if frame is None or not self._elixir_templates:
            return None
        roi = _crop_norm(frame, (0.080, 0.785, 0.122, 0.855))
        if roi.size == 0:
            return None
        roi_g = _to_gray(roi)
        scale = frame.shape[1] / 1920.0
        scores: Dict[int, float] = {}
        for pip_val, tmpl in self._elixir_templates.items():
            best_for_pip = -1.0
            for mult in (0.28, 0.34, 0.40, 0.46, 0.52):
                tw = max(10, int(round(tmpl.shape[1] * scale * mult)))
                th = max(10, int(round(tmpl.shape[0] * scale * mult)))
                if th >= roi_g.shape[0] or tw >= roi_g.shape[1]:
                    continue
                ys = np.linspace(0, tmpl.shape[0] - 1, th).astype(np.int32)
                xs = np.linspace(0, tmpl.shape[1] - 1, tw).astype(np.int32)
                t_sub = tmpl[np.ix_(ys, xs)]
                res = _ncc_match(roi_g, t_sub)
                sc = float(res.max())
                if sc > best_for_pip:
                    best_for_pip = sc
            scores[pip_val] = best_for_pip
        ranked = sorted(((sc, p) for p, sc in scores.items()), reverse=True)
        if not ranked:
            return None
        top1_sc, top1_pip = ranked[0]
        top2_sc = ranked[1][0] if len(ranked) > 1 else -1.0
        if top1_sc >= threshold and (top1_sc - top2_sc >= 0.05 or top1_sc >= 0.68):
            return top1_pip
        return None

    @staticmethod
    def has_red_invalid_selection(frame: Optional[np.ndarray], dice: List[RolledDie]) -> bool:
        """Return True if any die diamond badge currently glows coral-red (invalid combo selection)."""
        if frame is None or frame.ndim != 3 or not dice:
            return False
        h, w = frame.shape[:2]
        band_rect = BattleRegions.PIP_BAND
        band = _crop_norm(frame, band_rect)
        if band.size == 0:
            return False
        x_off = int(band_rect[0] * w)
        scale = w / 1920.0
        rad = int(round(28 * scale))
        cy_local = band.shape[0] // 2
        for d in dice:
            cx_local = int(round(d.center[0] * w)) - x_off
            patch = band[
                max(0, cy_local - rad) : min(band.shape[0], cy_local + rad),
                max(0, cx_local - rad) : min(band.shape[1], cx_local + rad),
            ]
            if patch.size == 0:
                continue
            p = patch.astype(np.int16)
            b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
            cyan_green = float(np.mean((g > 150) & (g - r > 35)))
            coral_red = _badge_red_ratio((r > 160) & (r - g > 55) & (r - b > 45))
            if coral_red > 0.08 and cyan_green < 0.04:
                return True
        return False

    def read_turn_score(self, task) -> Optional[int]:
        """Read bottom Turn Score using dedicated 0-9 DigitRecognizer first, falling back to OCR."""
        frame = getattr(task, "frame", None)
        if frame is not None and self._digit_recognizer.loaded:
            val, conf = self._digit_recognizer.read_int(
                frame, BattleRegions.TURN_SCORE_VALUE, min_conf=0.52, ignore_left_icon=False
            )
            if val is not None and conf >= 0.55:
                return val
        return _parse_int(_ocr_text(task, BattleRegions.TURN_SCORE_VALUE))

    def read_player_hp(self, task) -> Optional[int]:
        """Read Player HP using dedicated 0-9 DigitRecognizer first, falling back to OCR."""
        frame = getattr(task, "frame", None)
        if frame is not None and self._digit_recognizer.loaded:
            val, conf = self._digit_recognizer.read_int(
                frame, BattleRegions.PLAYER_HP, min_conf=0.50, ignore_left_icon=True
            )
            if val is not None and conf >= 0.52:
                return val
        return _parse_int(_ocr_text(task, BattleRegions.PLAYER_HP))

    def read_enemy_hp(self, task) -> Optional[int]:
        """Read Enemy HP using dedicated 0-9 DigitRecognizer first, falling back to OCR."""
        frame = getattr(task, "frame", None)
        if frame is not None and self._digit_recognizer.loaded:
            val, conf = self._digit_recognizer.read_int(
                frame, BattleRegions.ENEMY_HP, min_conf=0.50, ignore_left_icon=True
            )
            if val is not None and conf >= 0.52:
                return val
        return _parse_int(_ocr_text(task, BattleRegions.ENEMY_HP))

    def detect_hud_core_badge(self, frame: Optional[np.ndarray]) -> Optional[CoreBadgeArchetype]:
        """Directly identify the player's equipped Core Badge from the bottom-left HUD hexagon."""
        if frame is None or not self._icon_matcher.loaded:
            return None
        cid, sc = self._icon_matcher.match_core_badge(frame, BattleRegions.PLAYER_CORE_BADGE_ROI, threshold=0.24)
        if cid is not None and cid in ARCHETYPE_BY_CORE_BADGE_ID:
            return ARCHETYPE_BY_CORE_BADGE_ID[cid]
        return None

    @staticmethod
    def _has_hud_badge_hex(frame: np.ndarray, roi: Rect) -> bool:
        """Verify a HUD Collectible ROI actually contains a dark-interior bright-silver hex frame (not raw background)."""
        p = _crop_norm(frame, roi)
        if p.size == 0 or p.ndim != 3:
            return False
        g = _to_gray(p)
        h, w = g.shape
        if h < 10 or w < 10:
            return False
        bright_ratio = float(np.mean(g > 140.0))
        if bright_ratio < 0.11 or float(g.std()) < 42.0:
            return False
        gx = np.abs(np.diff(g, axis=1))
        mid_y = slice(int(h * 0.25), int(h * 0.75))
        strip_w = max(2, w // 5)
        edge_l = float(gx[mid_y, :strip_w].max())
        edge_r = float(gx[mid_y, -strip_w:].max())
        return min(edge_l, edge_r) >= 32.0

    def detect_hud_collectibles(self, frame: Optional[np.ndarray]) -> Tuple[int, ...]:
        """Directly identify 1, 2, or 3 equipped Collectible(s) from bottom-left HUD hex slots with empty-slot filtering."""
        if frame is None or not self._icon_matcher.loaded:
            return ()

        # 1. Probe 1-slot / 3-slot positions: (Center, Left, Right)
        found_3: List[Tuple[int, float]] = []
        for roi in BattleRegions.PLAYER_BADGE_ROIS:
            if not self._has_hud_badge_hex(frame, roi):
                continue
            bid, sc = self._icon_matcher.match_collectible(frame, roi, threshold=0.52)
            if bid is not None and all(b != bid for b, _ in found_3):
                found_3.append((bid, sc))

        if len(found_3) == 3:
            return tuple(b for b, _ in found_3)

        # 2. Also probe 2-slot centered layout: (Mid-Left, Mid-Right)
        found_2: List[Tuple[int, float]] = []
        for roi in BattleRegions.PLAYER_BADGE_ROIS_2:
            if not self._has_hud_badge_hex(frame, roi):
                continue
            bid, sc = self._icon_matcher.match_collectible(frame, roi, threshold=0.52)
            if bid is not None and all(b != bid for b, _ in found_2):
                found_2.append((bid, sc))

        if len(found_2) == 2:
            avg_2 = sum(s for _, s in found_2) / 2.0
            avg_3 = (sum(s for _, s in found_3) / len(found_3)) if found_3 else 0.0
            if len(found_3) < 2 or avg_2 > avg_3:
                return tuple(b for b, _ in found_2)

        return tuple(b for b, _ in found_3)

    def get_occupied_collectible_rois(self, frame: Optional[np.ndarray]) -> List[Rect]:
        """Return exact ROIs of bottom-left collectible hex slots (1, 2, or 3 slots)."""
        if frame is None or frame.ndim != 3:
            return []
        has_3 = [self._has_hud_badge_hex(frame, r) for r in BattleRegions.PLAYER_BADGE_ROIS]
        has_2 = [self._has_hud_badge_hex(frame, r) for r in BattleRegions.PLAYER_BADGE_ROIS_2]
        # Disambiguate 2-slot centered layout vs 3-slot layout via icon_matcher confidence when both trigger
        if all(has_2) and not all(has_3) and self._icon_matcher.loaded:
            sc2 = [self._icon_matcher.match_collectible(frame, r, threshold=0.0)[1] for r in BattleRegions.PLAYER_BADGE_ROIS_2]
            sc3 = [self._icon_matcher.match_collectible(frame, r, threshold=0.0)[1] for r in BattleRegions.PLAYER_BADGE_ROIS]
            if (sum(sc2) / 2.0) > (sum(sc3) / 3.0) + 0.04:
                return list(BattleRegions.PLAYER_BADGE_ROIS_2)
        if has_3[0] and (has_3[1] or has_3[2]):
            return [BattleRegions.PLAYER_BADGE_ROIS[1], BattleRegions.PLAYER_BADGE_ROIS[0], BattleRegions.PLAYER_BADGE_ROIS[2]]
        if all(has_2):
            return list(BattleRegions.PLAYER_BADGE_ROIS_2)
        if has_3[0]:
            return [BattleRegions.PLAYER_BADGE_ROIS[0]]
        return []

    def get_occupied_collectible_centers(self, frame: Optional[np.ndarray]) -> List[Tuple[float, float]]:
        """Return exact click centers of bottom-left collectible hex slots (1, 2, or 3 slots)."""
        return [
            (round((r[0] + r[2]) * 0.5, 4), round((r[1] + r[3]) * 0.5, 4))
            for r in self.get_occupied_collectible_rois(frame)
        ]

    def inspect_hud_by_clicking(self, task, actuator) -> Tuple[Optional[CoreBadgeArchetype], int, Tuple[int, ...]]:
        """Click fixed bottom-left Core Badge & Collectible hex centers to OCR exact names & level.

        Always dismisses an open tooltip on blank space before clicking the next icon so every
        occupied slot opens cleanly in a single click (never double-clicking the same icon).
        """
        import re
        frame = getattr(task, "frame", None)
        if frame is None:
            return None, 1, ()

        detected_cb: Optional[CoreBadgeArchetype] = None
        cb_level = 1
        found_badges: List[int] = []
        badge_name_to_id = {b.name: bid for bid, b in self._icon_matcher.rules.badges.items()}

        def _dismiss_tooltip():
            for _ in range(2):
                actuator.click_norm(task, BattleRegions.HUD_TOOLTIP_CLOSE_CLICK, after_sleep=0.26)
                actuator.refresh_frame(task)
                if not _ocr_text(task, BattleRegions.HUD_TOOLTIP_TITLE_ROI).replace(" ", ""):
                    break

        def _probe_collectible_slot(roi: Rect, click_center: Optional[Tuple[float, float]] = None) -> bool:
            """Click one fixed hex center; if a tooltip opens, match & record it and close cleanly."""
            center = click_center or (round((roi[0] + roi[2]) * 0.5, 4), round((roi[1] + roi[3]) * 0.5, 4))
            actuator.click_norm(task, center, after_sleep=0.30)
            actuator.refresh_frame(task)
            b_title = _ocr_text(task, BattleRegions.HUD_TOOLTIP_TITLE_ROI).replace(" ", "")
            if not b_title:
                return False
            matched_id = None
            for bname, bid in badge_name_to_id.items():
                if bname == b_title or bname in b_title or b_title in bname:
                    matched_id = bid
                    break
            if matched_id is None and len(b_title) >= 2:
                best_overlap = 0
                for bname, bid in badge_name_to_id.items():
                    if abs(len(bname) - len(b_title)) <= 1:
                        ov = len(set(bname) & set(b_title))
                        if ov >= max(2, len(bname) - 1) and ov > best_overlap:
                            best_overlap = ov
                            matched_id = bid
            if matched_id is None and self._icon_matcher.loaded:
                fb_id, _ = self._icon_matcher.match_collectible(frame, roi, threshold=0.45)
                if fb_id is not None:
                    matched_id = fb_id
            if matched_id is not None and matched_id not in found_badges:
                found_badges.append(matched_id)
            _dismiss_tooltip()
            return True

        # 1. Click fixed Core Badge center and OCR title + level
        actuator.click_norm(task, BattleRegions.HUD_CORE_BADGE_CLICK, after_sleep=0.26)
        actuator.refresh_frame(task)
        title_txt = _ocr_text(task, BattleRegions.HUD_TOOLTIP_TITLE_ROI).replace(" ", "")
        for cname, arch in ARCHETYPE_BY_NAME.items():
            if cname in title_txt or cname.replace("徽记", "") in title_txt:
                detected_cb = arch
                break
        if detected_cb is not None:
            body_txt = _ocr_text(task, BattleRegions.HUD_TOOLTIP_BODY_ROI)
            m_lv = re.search(r"等级\s*(\d)", body_txt)
            if m_lv:
                cb_level = max(1, min(3, int(m_lv.group(1))))
        if title_txt:
            _dismiss_tooltip()

        # 2. Directly click the 3 fixed 3-slot/1-slot hex centers (Left, Center, Right) —
        # no fragile hex brightness filtering! Empty slots simply do nothing.
        slot_left = BattleRegions.PLAYER_BADGE_ROIS[1]
        slot_center = BattleRegions.PLAYER_BADGE_ROIS[0]
        slot_right = BattleRegions.PLAYER_BADGE_ROIS[2]
        hit_left = _probe_collectible_slot(slot_left)
        hit_center = _probe_collectible_slot(slot_center)
        hit_right = _probe_collectible_slot(slot_right)

        # 3. If Center was empty (or fewer than 2 hits), probe the 2-slot hexes using safe non-overlapping
        # click points that sit 10px OUTSIDE the 1-slot Center hex so a single collectible is never clicked 3 times!
        if not hit_center or (len(found_badges) < 2 and not (hit_left and hit_right)):
            for roi2, safe_pt in zip(BattleRegions.PLAYER_BADGE_ROIS_2, BattleRegions.PLAYER_BADGE_2SLOT_SAFE_CLICKS):
                _probe_collectible_slot(roi2, click_center=safe_pt)

        return detected_cb, cb_level, tuple(found_badges)

    def _load_pip_templates(self) -> None:
        if not self.templates_dir.exists():
            return
        for p in sorted(self.templates_dir.glob("pip_*.png")):
            # Filename format: pip_<1..6>[_sel]_1920x1080_<x>_<y>.png
            parts = p.stem.split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                pip_val = int(parts[1])
                if 1 <= pip_val <= 6:
                    arr = _load_png_rgb(p)
                    self._pip_templates.setdefault(pip_val, []).append(_to_gray(arr))

    def detect_phase(self, task) -> BattlePhase:
        """Fast frequency-ordered phase classifier using targeted ROI OCR.

        When ``_in_battle`` is False, only strong Cube-Duel-specific signals are
        checked so generic game popups/HUD never trigger clicks or wasted OCR.
        """
        in_battle = bool(getattr(task, "_in_battle", False))
        task._last_challenge_start_text = ""

        # 0. Modal overlays (only while already inside a Cube Duel match)
        if in_battle:
            continue_hint = _ocr_text(task, BattleRegions.POPUP_CONTINUE_HINT)
            if "点击任意空白" in continue_hint or "点击空白" in continue_hint or "任意位置继续" in continue_hint:
                return BattlePhase.POPUP_CLICK_CONTINUE

            tut_text = _ocr_text(task, BattleRegions.TUTORIAL_LEFT_PANEL)
            if any(k in tut_text for k in ("玩法说明", "基本操作", "连击与空掷", "规则说明")):
                return BattlePhase.POPUP_TUTORIAL

        # 1. High-frequency active combat phases (PLAYER_SELECT / PLAYER_ROLL / ENEMY_TURN)
        select_prompt = _ocr_text(task, BattleRegions.SELECT_PROMPT)
        if "选择需要计分" in select_prompt:
            return BattlePhase.PLAYER_SELECT

        settle_text = _ocr_text(task, BattleRegions.SETTLE_BTN)
        if "投掷" in settle_text:
            return BattlePhase.PLAYER_ROLL
        if "结算" in settle_text:
            reroll_text = _ocr_text(task, BattleRegions.REROLL_BTN)
            if "重投" in reroll_text:
                return BattlePhase.PLAYER_SELECT

        enemy_banner = _ocr_text(task, BattleRegions.ENEMY_TURN_SCORE_LABEL)
        if "本回合得分" in enemy_banner:
            return BattlePhase.ENEMY_TURN

        # 2. Settlement screens (only while inside a Cube Duel match — avoids false triggers & idle OCR)
        if in_battle:
            next_btn_text = _ocr_text(task, BattleRegions.VICTORY_NEXT_BTN)
            if "下一步" in next_btn_text:
                stats_text = _ocr_text(task, BattleRegions.VICTORY_STATS_HEADER)
                if any(k in stats_text for k in ("数据回顾", "战斗回合", "得分统计", "装备物品", "剩余生命")):
                    return BattlePhase.VICTORY_NEXT

            victory_text = _ocr_text(task, BattleRegions.VICTORY_BANNER)
            confirm_text = _ocr_text(task, BattleRegions.RESULT_CONFIRM_BTN)
            if "获胜奖励" in victory_text or "获胜" in victory_text or ("胜利" in victory_text and "确定" in confirm_text):
                return BattlePhase.VICTORY
            title_text = _ocr_text(task, BattleRegions.RESULT_TITLE)
            if "挑战失败" in title_text or "对局失败" in title_text or ("失败" in title_text and "确定" in confirm_text):
                return BattlePhase.DEFEAT
            # 定制版增量（失败自动重开）：标题/确定读丢了也能凭结算页的「再次挑战」认出失败页。
            retry_text = _ocr_text(task, BattleRegions.RESULT_RETRY_SEARCH)
            if "再次挑战" in retry_text or "重新挑战" in retry_text:
                return BattlePhase.DEFEAT
            if "确定" in confirm_text and ("奖励" in victory_text or "对手" in _ocr_text(task, BattleRegions.RESULT_NEXT_BTN)):
                return BattlePhase.VICTORY

        # 3. Pre-battle challenge screen -> explicitly out of battle (cached for passive 6-dice scan)
        start_text = _ocr_text(task, BattleRegions.CHALLENGE_START_BTN)
        task._last_challenge_start_text = start_text
        if "开始挑战" in start_text:
            return BattlePhase.OUT_OF_BATTLE

        # 4. In-battle animation fallback (strict 1.0X / 2.0X speed control — never bare "X")
        speed_text = _ocr_text(task, BattleRegions.SPEED_BTN)
        if re.search(r"(?<![0-9A-Za-z.])[12]\.0\s*[X×](?![0-9A-Za-z])", speed_text, re.IGNORECASE):
            return BattlePhase.ANIMATION_WAIT

        return BattlePhase.OUT_OF_BATTLE

    def detect_pips_from_frame(
        self,
        frame: np.ndarray,
        equipped_dice_pool: Tuple[int, ...] = (),
        include_dice_id: bool = True,
    ) -> List[RolledDie]:
        """Detect horizontal diamond pip badges (1..6) in BattleRegions.PIP_BAND."""
        if frame is None or not self._pip_templates:
            return []

        h, w = frame.shape[:2]
        band_rect = BattleRegions.PIP_BAND
        band = _crop_norm(frame, band_rect)
        band_gray = _to_gray(band)
        scale_x = w / 1920.0
        scale_y = h / 1080.0
        scale = scale_x

        # Collect candidate detections: (score, pip_val, cx_px, cy_px, tw, th)
        candidates: List[Tuple[float, int, float, float, int, int]] = []
        for pip_val, tmpls in self._pip_templates.items():
            for tmpl in tmpls:
                t_img = tmpl
                if abs(scale_x - 1.0) > 0.02 or abs(scale_y - 1.0) > 0.02:
                    from PIL import Image
                    new_w = max(8, int(round(tmpl.shape[1] * scale_x)))
                    new_h = max(8, int(round(tmpl.shape[0] * scale_y)))
                    t_img = np.asarray(
                        Image.fromarray(tmpl.astype(np.uint8)).resize((new_w, new_h), Image.BILINEAR),
                        dtype=np.float32,
                    )
                res = _ncc_match(band_gray, t_img)
                ys, xs = np.where(res >= self.pip_threshold)
                th, tw = t_img.shape
                for y, x in zip(ys, xs):
                    candidates.append((float(res[y, x]), pip_val, float(x + tw / 2.0), float(y + th / 2.0), tw, th))

        if not candidates:
            return []

        # Non-maximum suppression by horizontal distance (~45px at 1080p)
        # Allow up to 10 dice (special effects like 丰饶·V add extra dice beyond 6!)
        min_dx = 45.0 * scale
        candidates.sort(key=lambda c: c[0], reverse=True)
        kept: List[Tuple[float, int, float, float, int, int]] = []
        for cand in candidates:
            if all(abs(cand[2] - k[2]) >= min_dx for k in kept):
                kept.append(cand)
            if len(kept) >= 10:
                break

        # Sort left-to-right
        kept.sort(key=lambda c: c[2])

        x_off = int(band_rect[0] * w)
        y_off = int(band_rect[1] * h)
        centers: List[Tuple[float, float]] = []
        selected_flags: List[bool] = []
        pips: List[int] = []
        for _, pip_val, cx_local, cy_local, tw, th in kept:
            cx_norm = (x_off + cx_local) / float(w)
            rad = int(round(28 * scale))
            patch = band[
                max(0, int(cy_local - rad)) : min(band.shape[0], int(cy_local + rad)),
                max(0, int(cx_local - rad)) : min(band.shape[1], int(cx_local + rad)),
            ]
            pips.append(pip_val)
            is_hl = self._is_badge_highlighted(patch) or self._is_die_ring_highlighted(frame, cx_norm)
            selected_flags.append(is_hl)
            centers.append((round(cx_norm, 4), BattleRegions.DICE_ROW_Y))

        matched_ids: List[Optional[int]] = [None] * len(centers)
        if include_dice_id and self._icon_matcher.loaded:
            if equipped_dice_pool:
                matched_ids = self._icon_matcher.match_battle_3d_dice_pool(frame, centers, tuple(equipped_dice_pool))
            else:
                matched_ids = self._icon_matcher.identify_board_dice_open_set(frame, centers)
            # Always run direct Dark Gold visual detector (black body + bright gold cracks) so 暗金方块 is never missed!
            dg_idx = self._detect_dark_gold_die_index(frame, centers)
            if dg_idx is not None:
                matched_ids[dg_idx] = 80893009
            # Direct visual detector for 变彩方块 (80893020): unique simultaneous vivid red + cyan-blue swirl marbling
            # (prevents red-dominant top face of 变彩方块 from being misclassified as 橙红方块!)
            if not equipped_dice_pool or any(did in (80893020, 80893023) for did in equipped_dice_pool):
                preferred_iri = 80893023 if (80893023 in equipped_dice_pool and 80893020 not in equipped_dice_pool) else 80893020
                for idx in range(len(centers)):
                    if (
                        not selected_flags[idx]
                        and matched_ids[idx] not in (80893009, 80893014, 80893020, 80893023)
                        and self._is_iridescent_die(frame, centers[idx])
                    ):
                        matched_ids[idx] = preferred_iri

        dice: List[RolledDie] = [
            RolledDie(
                index=idx,
                pip=pips[idx],
                center=centers[idx],
                selected=selected_flags[idx],
                dice_id=matched_ids[idx],
                debuffed=self._is_die_debuffed(frame, centers[idx]) if include_dice_id else False,
            )
            for idx in range(len(centers))
        ]
        return dice

    @staticmethod
    def _is_die_debuffed(frame: np.ndarray, center: Tuple[float, float]) -> bool:
        """Detect vivid purple/magenta enemy debuff aura in the OUTER ring around a 3D die.

        Excludes the inner die body so naturally purple dice (紫晶/星痕/深紫) are never falsely flagged!
        """
        cx, cy = center
        halo = _crop_norm(
            frame,
            (max(0.0, cx - 0.033), max(0.0, cy - 0.056), min(1.0, cx + 0.033), min(1.0, cy + 0.056)),
        )
        if halo.size == 0 or halo.ndim != 3:
            return False
        hh, hw = halo.shape[:2]
        if hh < 10 or hw < 10:
            return False
        ring = np.ones((hh, hw), dtype=bool)
        ring[int(hh * 0.16) : int(hh * 0.84), int(hw * 0.16) : int(hw * 0.84)] = False
        p = halo[ring].astype(np.int16)
        b, g, r = p[:, 0], p[:, 1], p[:, 2]
        glow_ratio = float(np.mean((b > 175) & (r > 135) & (b - g > 30) & (r - g > 15)))
        return glow_ratio >= 0.025

    def _detect_dark_gold_die_index(
        self, frame: np.ndarray, centers: List[Tuple[float, float]]
    ) -> Optional[int]:
        """Directly locate the unique 暗金方块 (80893009, black body + glowing gold cracks) on the board."""
        best_idx: Optional[int] = None
        best_score = 0.0
        dg_icon_idx = self._icon_matcher._dice_id_to_icon_idx.get(80893009) if self._icon_matcher.loaded else None
        for idx, (cx, cy) in enumerate(centers):
            body = _crop_norm(
                frame,
                (max(0.0, cx - 0.017), max(0.0, cy - 0.026), min(1.0, cx + 0.017), min(1.0, cy + 0.026)),
            )
            if body.size == 0 or body.ndim != 3:
                continue
            p = body.astype(np.int16)
            bb, bg, br = p[:, :, 0], p[:, :, 1], p[:, :, 2]
            dark = float(np.mean((br < 80) & (bg < 80) & (bb < 85)))
            gold = float(np.mean((br > 130) & (bg > 95) & (br - bb > 45)))
            if dark < 0.20 or gold < 0.10:
                continue
            sc = gold * 2.0 + dark * 0.3
            if dg_icon_idx is not None:
                sc += self._icon_matcher._score_3d_die_vs_icon(body, dg_icon_idx)
            if sc > best_score:
                best_score = sc
                best_idx = idx
        return best_idx

    @staticmethod
    def _is_iridescent_die(frame: np.ndarray, center: Tuple[float, float]) -> bool:
        """Detect 变彩方块 (80893020/80893023) via its unique simultaneous vivid red + cyan-blue marbling."""
        cx, cy = center
        body = _crop_norm(
            frame,
            (max(0.0, cx - 0.021), max(0.0, cy - 0.034), min(1.0, cx + 0.021), min(1.0, cy + 0.034)),
        )
        if body.size == 0 or body.ndim != 3:
            return False
        p = body.astype(np.int16)
        b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        sat_red = float(np.mean((r > 130) & (r - g > 40) & (r - b > 35)))
        sat_cyan = float(np.mean((b > 110) & (g > 105) & (b - r > 20)))
        if sat_red < 0.08 or sat_cyan < 0.015:
            return False
        rb = r - b
        return float(np.percentile(rb, 5)) <= -12.0 and float(np.percentile(rb, 95)) >= 80.0

    @staticmethod
    def _is_badge_highlighted(patch: np.ndarray) -> bool:
        """Selected diamond badges have vivid cyan-green or coral-red glowing borders (BGR input)."""
        if patch.size == 0 or patch.ndim != 3:
            return False
        p = patch.astype(np.int16)
        b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        cyan_green = float(np.mean((g > 140) & (g - r > 30)))
        # HDR / washed-out WGC fallback: bright cyan border where g still leads r noticeably
        cyan_hdr = float(np.mean((g > 155) & (g - r > 18) & (b > 120)))
        coral_red = _badge_red_ratio((r > 155) & (r - g > 50) & (r - b > 40))
        return cyan_green > 0.055 or cyan_hdr > 0.11 or coral_red > 0.075

    @staticmethod
    def _is_die_ring_highlighted(frame: np.ndarray, cx_norm: float) -> bool:
        """Detect the vivid green glowing ring directly underneath a selected 3D die (resilient to HDR/WGC color shift)."""
        if frame is None or frame.ndim != 3:
            return False
        # Sample strictly the glowing arc between the die bottom (~0.502) and its pip badge so unselected green dice never trigger.
        ring = _crop_norm(
            frame,
            (max(0.0, cx_norm - 0.024), 0.504, min(1.0, cx_norm + 0.024), 0.516),
        )
        if ring.size == 0 or ring.ndim != 3:
            return False
        p = ring.astype(np.int16)
        b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        ring_g = float(np.mean((g > 110) & (g - r >= 22) & (g >= b)))
        ring_hdr = float(np.mean((g > 130) & (g - r >= 14)))
        return ring_g >= 0.09 or ring_hdr >= 0.12

    def read_settle_modifier_pct(self, task) -> Optional[float]:
        """Read the live settle-time percentage pill on the top-right of the 结算 button (e.g. '-30%', '-20%', '+10%')."""
        txt = _ocr_text(task, BattleRegions.SETTLE_MOD_BADGE)
        if not txt:
            return None
        cleaned = txt.replace(" ", "").replace("－", "-").replace("—", "-").replace("＋", "+")
        m = re.search(r"([+-])\s*(\d{1,3})\s*%", cleaned)
        if not m:
            return None
        sign = -1.0 if m.group(1) == "-" else 1.0
        val = int(m.group(2))
        if val <= 0 or val > 200:
            return None
        return sign * (val / 100.0)

    def detect_pips_via_ocr(self, task) -> List[RolledDie]:
        """Fallback pip detector using AppRuntime OCR boxes inside PIP_BAND."""
        if not hasattr(task, "ocr"):
            return []
        rect = BattleRegions.PIP_BAND
        try:
            boxes = task.ocr(rect[0], rect[1], rect[2], rect[3]) or []
        except Exception:
            return []
        frame = getattr(task, "frame", None)
        w = frame.shape[1] if frame is not None else 1920
        items = []
        for b in boxes:
            m = PIP_RE.search(getattr(b, "name", "") or "")
            if not m:
                continue
            cx = (b.x + b.width / 2.0) / float(w)
            items.append((cx, int(m.group(0))))
        items.sort(key=lambda t: t[0])
        return [
            RolledDie(index=i, pip=p, center=(round(cx, 4), BattleRegions.DICE_ROW_Y), selected=False)
            for i, (cx, p) in enumerate(items[:10])
        ]

    def has_top_left_weather_icon(self, task) -> bool:
        """Return True if the top-left '特殊效果' icon/label is visible during battle."""
        txt = _ocr_text(task, BattleRegions.WEATHER_ICON_LABEL)
        return "特殊效果" in txt or "效果" in txt

    def read_weather_from_screen(self, task, wide_panel: bool = False) -> WeatherModifiers:
        """OCR the special effect name & rule description from the battle-start popup or top-left detail panel."""
        name_txt = _ocr_text(task, BattleRegions.WEATHER_POPUP_NAME)
        desc_txt = _ocr_text(task, BattleRegions.WEATHER_POPUP_DESC)
        if wide_panel and not desc_txt:
            desc_txt = _ocr_text(task, BattleRegions.WEATHER_PANEL_WIDE)
        elif wide_panel:
            # Also capture side-panel tooltip text if clicking top-left icon opens a left/center card
            extra = _ocr_text(task, BattleRegions.WEATHER_PANEL_WIDE)
            if extra and extra not in desc_txt:
                desc_txt = f"{desc_txt} {extra}"
        return parse_weather(name_txt, desc_txt)

    @staticmethod
    def detect_hud_blazing_state(frame: Optional[np.ndarray]) -> bool:
        """Detect fiery orange-red glow around bottom-left Core Badge when 热焰徽记 enters 炽炎状态."""
        if frame is None or frame.ndim != 3:
            return False
        patch = _crop_norm(frame, BattleRegions.PLAYER_CORE_BADGE_ROI)
        if patch.size == 0:
            return False
        p = patch.astype(np.int16)
        b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        fire_ratio = float(np.mean((r > 180) & (r - b > 85) & (g > 60)))
        return fire_ratio >= 0.14

    def read_battle_state(
        self,
        task,
        core_badge: CoreBadgeArchetype = CoreBadgeArchetype.FATE,
        weather: Optional[WeatherModifiers] = None,
        equipped_badge_ids: Tuple[int, ...] = (),
        equipped_dice_pool: Tuple[int, ...] = (),
        blazing_state: bool = False,
        benefit_marks: int = 0,
        hot_dice_triggered: bool = False,
        turn_number: int = 1,
        elixir_pip: Optional[int] = None,
        core_badge_level: int = 3,
        remaining_dice_pool: Tuple[int, ...] = (),
        turn_trackers=None,
        phase: Optional[BattlePhase] = None,
        read_settle_mod: bool = True,
    ) -> BattleState:
        if phase is None:
            phase = self.detect_phase(task)
        state = BattleState(
            phase=phase,
            core_badge=core_badge,
            weather=weather or WeatherModifiers(),
            equipped_badge_ids=equipped_badge_ids,
            equipped_dice_pool=equipped_dice_pool,
            blazing_state=blazing_state,
            benefit_marks=benefit_marks,
            hot_dice_triggered=hot_dice_triggered,
            turn_number=turn_number,
            elixir_pip=elixir_pip,
            core_badge_level=core_badge_level,
            remaining_dice_pool=remaining_dice_pool,
        )
        if turn_trackers is not None:
            state.turn_trackers = turn_trackers

        if phase not in (BattlePhase.PLAYER_ROLL, BattlePhase.PLAYER_SELECT):
            return state

        # Read 2.0X speed status
        speed_text = _ocr_text(task, BattleRegions.SPEED_BTN)
        if "2.0" in speed_text:
            state.is_speed_2x = True
        elif "1.0" in speed_text:
            state.is_speed_2x = False

        # Read Player HP & Enemy HP via dedicated 0-9 DigitRecognizer (OCR fallback)
        state.player_hp = self.read_player_hp(task)
        state.enemy_hp = self.read_enemy_hp(task)

        if phase == BattlePhase.PLAYER_SELECT:
            score_val = self.read_turn_score(task)
            state.turn_score = score_val if score_val is not None else 0
            if read_settle_mod:
                state.settle_mod_pct = self.read_settle_modifier_pct(task)
            no_combo = _ocr_text(task, BattleRegions.NO_COMBO_HINT)
            state.has_no_combo_hint = "未选中" in no_combo

            match_pool = remaining_dice_pool if remaining_dice_pool else equipped_dice_pool
            frame = getattr(task, "frame", None)
            dice = self.detect_pips_from_frame(frame, equipped_dice_pool=match_pool) if frame is not None else []
            if not dice:
                dice = self.detect_pips_via_ocr(task)
            state.active_dice = dice
            state.kept_dice_count = max(0, 6 - len(dice))

        return state
