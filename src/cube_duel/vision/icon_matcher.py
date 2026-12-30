# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Lightweight Alpha-Masked IconMatcher using compiled cube_duel/data/icon_bank.npz."""
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    from ..engine.rules_loader import RulesRepository
except ImportError:
    from engine.rules_loader import RulesRepository
from .regions import Point, Rect

DEFAULT_ICON_BANK_PATH = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "data" / "icon_bank.npz"
DEFAULT_DICE_NET_PATH = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "data" / "dice_net.npz"


def extract_dice_features(patch_bgr: np.ndarray) -> np.ndarray:
    """Extract 96-dim lighting- & pip-robust material/color/spatial descriptor (matches train_dice_net.py)."""
    if patch_bgr.size == 0 or patch_bgr.ndim != 3:
        return np.zeros(96, dtype=np.float32)
    h, w = patch_bgr.shape[:2]
    ys = np.linspace(0, h - 1, 24).astype(np.int32)
    xs = np.linspace(0, w - 1, 24).astype(np.int32)
    rgb = patch_bgr[np.ix_(ys, xs)][:, :, ::-1].astype(np.float32) / 255.0
    inner = rgb[2:22, 2:22, :]
    r, g, b = inner[:, :, 0], inner[:, :, 1], inner[:, :, 2]

    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn
    sat = np.where(mx > 1e-6, diff / (mx + 1e-6), 0.0)
    val = mx

    hue = np.zeros_like(mx)
    nz = diff > 1e-5
    rm = nz & (mx == r)
    gm = nz & (mx == g) & (~rm)
    bm = nz & (~rm) & (~gm)
    hue[rm] = ((g[rm] - b[rm]) / diff[rm]) % 6.0
    hue[gm] = ((b[gm] - r[gm]) / diff[gm]) + 2.0
    hue[bm] = ((r[bm] - g[bm]) / diff[bm]) + 4.0
    hue = (hue / 6.0) % 1.0

    flat_rgb = inner.reshape(-1, 3)
    p25 = np.percentile(flat_rgb, 25, axis=0)
    p50 = np.percentile(flat_rgb, 50, axis=0)
    p75 = np.percentile(flat_rgb, 75, axis=0)
    mean_rgb = flat_rgb.mean(axis=0)
    std_rgb = flat_rgb.std(axis=0)
    chroma = mean_rgb / (mean_rgb.sum() + 1e-5)
    g18 = inner[1:19, 1:19, :].reshape(3, 6, 3, 6, 3).mean(axis=(1, 3)).reshape(-1)

    valid = val > 0.06
    if not np.any(valid):
        valid = np.ones_like(val, dtype=bool)
    h_hist, _ = np.histogram(hue[valid], bins=16, range=(0.0, 1.0), weights=sat[valid])
    s_hist, _ = np.histogram(sat[valid], bins=6, range=(0.0, 1.0))
    v_hist, _ = np.histogram(val[valid], bins=6, range=(0.0, 1.0))
    h_hist = h_hist / (h_hist.sum() + 1e-6)
    s_hist = s_hist / (s_hist.sum() + 1e-6)
    v_hist = v_hist / (v_hist.sum() + 1e-6)

    h_unw, _ = np.histogram(hue[valid], bins=12, range=(0.0, 1.0))
    h_unw = h_unw / (h_unw.sum() + 1e-6)
    special = np.array([
        float(np.mean(val < 0.28)),
        float(np.mean(val > 0.72)),
        float(np.mean(sat < 0.18)),
        float(np.mean(sat > 0.45)),
        float(np.mean((r > 0.52) & (g > 0.36) & ((r - b) > 0.18))),
        float(np.mean((r > 0.55) & (g > 0.48) & ((r - b) > 0.20))),
        float(np.mean((b > 0.35) & ((b - r) > 0.08))),
        float(np.mean((g > 0.35) & ((g - r) > 0.05) & ((g - b) > 0.02))),
        float(np.mean((r > 0.48) & ((r - g) > 0.12) & ((r - b) > 0.12))),
        float(np.mean((b > 0.42) & (r > 0.35) & ((b - g) > 0.08))),
        float(np.mean(np.abs(np.diff(val, axis=1))) + np.mean(np.abs(np.diff(val, axis=0)))),
    ], dtype=np.float32)
    return np.concatenate([p25, p50, p75, mean_rgb, std_rgb, chroma, g18, h_hist, s_hist, v_hist, h_unw, special]).astype(np.float32)


def _crop_norm(frame: np.ndarray, rect: Rect) -> np.ndarray:
    h, w = frame.shape[:2]
    x1 = max(0, min(w - 1, int(rect[0] * w)))
    y1 = max(0, min(h - 1, int(rect[1] * h)))
    x2 = max(x1 + 1, min(w, int(rect[2] * w)))
    y2 = max(y1 + 1, min(h, int(rect[3] * h)))
    return frame[y1:y2, x1:x2]


def _bgr_to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img.astype(np.float32)
    return (0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]).astype(np.float32)


def _resize_gray(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    h, w = img.shape[:2]
    if h == out_h and w == out_w:
        return img.astype(np.float32)
    ys = np.linspace(0, h - 1, out_h)
    xs = np.linspace(0, w - 1, out_w)
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (ys - y0)[:, None]
    wx = (xs - x0)[None, :]
    top = img[y0][:, x0] * (1.0 - wx) + img[y0][:, x1] * wx
    bot = img[y1][:, x0] * (1.0 - wx) + img[y1][:, x1] * wx
    return (top * (1.0 - wy) + bot * wy).astype(np.float32)


def _masked_ncc_score(patch_gray: np.ndarray, tmpl_gray: np.ndarray, mask: np.ndarray) -> float:
    """Compute normalized cross-correlation strictly over foreground mask pixels (mask > 0)."""
    m = mask > 0
    if not np.any(m):
        return -1.0
    p = patch_gray[m]
    t = tmpl_gray[m]
    p_zero = p - p.mean()
    t_zero = t - t.mean()
    denom = float(np.sqrt(np.sum(p_zero * p_zero) * np.sum(t_zero * t_zero))) + 1e-6
    return float(np.sum(p_zero * t_zero) / denom)


def _bgr_patch_hsv_hist(patch_bgr: np.ndarray) -> np.ndarray:
    """Compute 24-dim HSV material signature for a BGR patch (matching build_icon_bank.py)."""
    if patch_bgr.size == 0 or patch_bgr.ndim != 3:
        return np.zeros(24, dtype=np.float32)
    rgb = patch_bgr[:, :, ::-1].astype(np.float32) / 255.0
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn
    sat = np.where(mx > 1e-6, diff / (mx + 1e-6), 0.0)
    val = mx

    hue = np.zeros_like(mx)
    nz = diff > 1e-5
    r_m = nz & (mx == r)
    g_m = nz & (mx == g) & (~r_m)
    b_m = nz & (~r_m) & (~g_m)
    hue[r_m] = ((g[r_m] - b[r_m]) / diff[r_m]) % 6.0
    hue[g_m] = ((b[g_m] - r[g_m]) / diff[g_m]) + 2.0
    hue[b_m] = ((r[b_m] - g[b_m]) / diff[b_m]) + 4.0
    hue = (hue / 6.0) % 1.0

    # Exclude extreme shadow pixels; keep die face material pixels
    valid = val > 0.08
    if not np.any(valid):
        valid = np.ones_like(val, dtype=bool)
    h_vals = hue[valid]
    s_vals = sat[valid]
    v_vals = val[valid]

    h_hist, _ = np.histogram(h_vals, bins=16, range=(0.0, 1.0), weights=s_vals)
    s_hist, _ = np.histogram(s_vals, bins=4, range=(0.0, 1.0))
    v_hist, _ = np.histogram(v_vals, bins=4, range=(0.0, 1.0))
    return np.concatenate([
        h_hist / (h_hist.sum() + 1e-6),
        s_hist / (s_hist.sum() + 1e-6),
        v_hist / (v_hist.sum() + 1e-6),
    ]).astype(np.float32)


class IconMatcher:
    """Alpha-Masked NCC + HSV material matcher for Core Badges, Collectibles, and Dice."""

    def __init__(self, bank_path: Optional[Path] = None, rules: Optional[RulesRepository] = None):
        self.bank_path = Path(bank_path) if bank_path else DEFAULT_ICON_BANK_PATH
        self.rules = rules or RulesRepository()
        self.loaded = False

        self.core_badge_ids: List[int] = []
        self.core_badge_grays: Optional[np.ndarray] = None
        self.core_badge_masks: Optional[np.ndarray] = None

        self.badge_ids: List[int] = []
        self.badge_grays: Optional[np.ndarray] = None
        self.badge_rgbs: Optional[np.ndarray] = None
        self.badge_masks: Optional[np.ndarray] = None

        self.dice_icon_names: List[str] = []
        self.dice_rgbs: Optional[np.ndarray] = None
        self.dice_masks: Optional[np.ndarray] = None
        self.dice_hists: Optional[np.ndarray] = None
        self._icon_to_dice_ids: Dict[str, List[int]] = {}
        self._dice_id_to_icon_idx: Dict[int, int] = {}
        self._net_loaded = False
        self._net_mean: Optional[np.ndarray] = None
        self._net_std: Optional[np.ndarray] = None
        self._net_W1: Optional[np.ndarray] = None
        self._net_b1: Optional[np.ndarray] = None
        self._net_W2: Optional[np.ndarray] = None
        self._net_b2: Optional[np.ndarray] = None
        self._net_W3: Optional[np.ndarray] = None
        self._net_b3: Optional[np.ndarray] = None

        self._load()
        self._load_dice_net()

    def _load(self) -> None:
        if not self.bank_path.exists():
            return
        data = np.load(self.bank_path, allow_pickle=False)
        self.core_badge_ids = [int(x) for x in data["core_badge_ids"]]
        self.core_badge_grays = data["core_badge_grays"].astype(np.float32)
        self.core_badge_masks = data["core_badge_masks"]
        self.core_badge_edges = np.array(
            [self._grad_mag(g) for g in self.core_badge_grays], dtype=np.float32
        )

        self.badge_ids = [int(x) for x in data["badge_ids"]]
        self.badge_grays = data["badge_grays"].astype(np.float32)
        self.badge_rgbs = data["badge_rgbs"].astype(np.float32) if "badge_rgbs" in data else None
        self.badge_masks = data["badge_masks"]

        self.dice_icon_names = [str(x) for x in data["dice_icon_names"]]
        self.dice_rgbs = data["dice_rgbs"].astype(np.float32)
        self.dice_masks = data["dice_masks"]
        self.dice_hists = data["dice_hists"].astype(np.float32)

        icon_idx_map = {name: i for i, name in enumerate(self.dice_icon_names)}
        for d in self.rules.all_dice():
            if d.icon_file:
                self._icon_to_dice_ids.setdefault(d.icon_file, []).append(d.id)
                if d.icon_file in icon_idx_map:
                    self._dice_id_to_icon_idx[d.id] = icon_idx_map[d.icon_file]
        self.loaded = True

    def _load_dice_net(self) -> None:
        if not DEFAULT_DICE_NET_PATH.exists():
            return
        try:
            nd = np.load(DEFAULT_DICE_NET_PATH, allow_pickle=False)
            self._net_mean = nd["feat_mean"].astype(np.float32)
            self._net_std = nd["feat_std"].astype(np.float32)
            self._net_W1 = nd["W1"].astype(np.float32)
            self._net_b1 = nd["b1"].astype(np.float32)
            self._net_W2 = nd["W2"].astype(np.float32)
            self._net_b2 = nd["b2"].astype(np.float32)
            self._net_W3 = nd["W3"].astype(np.float32)
            self._net_b3 = nd["b3"].astype(np.float32)
            self._net_loaded = True
        except Exception:
            self._net_loaded = False

    def predict_dice_net_probs(self, patch_bgr: np.ndarray) -> Optional[np.ndarray]:
        """Pure-numpy 3-layer MLP forward pass (<0.3ms) returning 29-class probability distribution."""
        if not self._net_loaded or patch_bgr.size == 0:
            return None
        x = (extract_dice_features(patch_bgr) - self._net_mean) / self._net_std
        a1 = np.maximum(0.0, x @ self._net_W1 + self._net_b1)
        a2 = np.maximum(0.0, a1 @ self._net_W2 + self._net_b2)
        logits = a2 @ self._net_W3 + self._net_b3
        logits = logits - float(logits.max())
        ex = np.exp(logits)
        return (ex / (float(ex.sum()) + 1e-8)).astype(np.float32)

    def _best_masked_match(
        self,
        roi_bgr: np.ndarray,
        ids: List[int],
        grays: np.ndarray,
        masks: np.ndarray,
        shifts: Tuple[int, ...] = (-3, 0, 3),
    ) -> Tuple[Optional[int], float]:
        if roi_bgr.size == 0 or not ids:
            return None, -1.0
        th, tw = grays.shape[1], grays.shape[2]
        roi_gray = _bgr_to_gray(roi_bgr)
        # Resize ROI to slightly larger than template to allow small centering shifts
        pad = max(abs(s) for s in shifts)
        base = _resize_gray(roi_gray, th + 2 * pad, tw + 2 * pad)

        best_id = None
        best_score = -1.0
        for dy in shifts:
            for dx in shifts:
                y0 = pad + dy
                x0 = pad + dx
                sub = base[y0 : y0 + th, x0 : x0 + tw]
                for i, item_id in enumerate(ids):
                    sc = _masked_ncc_score(sub, grays[i], masks[i])
                    if sc > best_score:
                        best_score = sc
                        best_id = item_id
        return best_id, best_score

    @staticmethod
    def _grad_mag(gray: np.ndarray) -> np.ndarray:
        gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
        gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
        return np.hypot(gx, gy)

    def match_core_badge(
        self, frame: np.ndarray, roi: Rect, threshold: float = 0.24
    ) -> Tuple[Optional[int], float]:
        """Multi-scale grayscale + edge-gradient NCC matcher robust to L2/L3 glow and aura effects."""
        if not self.loaded or frame is None or self.core_badge_grays is None:
            return None, -1.0
        patch = _crop_norm(frame, roi)
        if patch.size == 0 or not self.core_badge_ids:
            return None, -1.0
        th, tw = self.core_badge_grays.shape[1], self.core_badge_grays.shape[2]
        pg = _bgr_to_gray(patch)
        pe = self._grad_mag(pg)
        best_per_id: Dict[int, float] = {}
        for scale in (0.92, 1.0, 1.08):
            sh, sw = int(round(th * scale)), int(round(tw * scale))
            pad = 6
            bg_g = _resize_gray(pg, sh + 2 * pad, sw + 2 * pad)
            bg_e = _resize_gray(pe, sh + 2 * pad, sw + 2 * pad)
            cy0 = (bg_g.shape[0] - th) // 2
            cx0 = (bg_g.shape[1] - tw) // 2
            for dy in (-4, -2, 0, 2, 4):
                for dx in (-4, -2, 0, 2, 4):
                    y0 = max(0, min(bg_g.shape[0] - th, cy0 + dy))
                    x0 = max(0, min(bg_g.shape[1] - tw, cx0 + dx))
                    sg = bg_g[y0 : y0 + th, x0 : x0 + tw]
                    se = bg_e[y0 : y0 + th, x0 : x0 + tw]
                    for i, cid in enumerate(self.core_badge_ids):
                        m = self.core_badge_masks[i]
                        sc_g = _masked_ncc_score(sg, self.core_badge_grays[i], m)
                        sc_e = _masked_ncc_score(se, self.core_badge_edges[i], m)
                        sc = 0.50 * sc_g + 0.50 * sc_e
                        if sc > best_per_id.get(cid, -1.0):
                            best_per_id[cid] = sc
        ranked = sorted(((sc, cid) for cid, sc in best_per_id.items()), reverse=True)
        if not ranked:
            return None, -1.0
        top1_sc, top1_id = ranked[0]
        top2_sc = ranked[1][0] if len(ranked) > 1 else -1.0
        margin = top1_sc - top2_sc
        if top1_sc >= threshold and (margin >= 0.06 or top1_sc >= 0.34):
            return top1_id, top1_sc
        return None, top1_sc

    def match_collectible(
        self, frame: np.ndarray, roi: Rect, threshold: float = 0.52
    ) -> Tuple[Optional[int], float]:
        if not self.loaded or frame is None or self.badge_grays is None:
            return None, -1.0
        patch = _crop_norm(frame, roi)
        if patch.size == 0:
            return None, -1.0
        if self.badge_rgbs is not None and patch.ndim == 3:
            th, tw = self.badge_rgbs.shape[1], self.badge_rgbs.shape[2]
            pad = 3
            p_r = _resize_gray(patch[:, :, 2].astype(np.float32), th + 2 * pad, tw + 2 * pad)
            p_g = _resize_gray(patch[:, :, 1].astype(np.float32), th + 2 * pad, tw + 2 * pad)
            p_b = _resize_gray(patch[:, :, 0].astype(np.float32), th + 2 * pad, tw + 2 * pad)
            best_id: Optional[int] = None
            best_score = -1.0
            for dy in (-3, 0, 3):
                for dx in (-3, 0, 3):
                    sr = p_r[pad + dy : pad + dy + th, pad + dx : pad + dx + tw]
                    sg = p_g[pad + dy : pad + dy + th, pad + dx : pad + dx + tw]
                    sb = p_b[pad + dy : pad + dy + th, pad + dx : pad + dx + tw]
                    for i, bid in enumerate(self.badge_ids):
                        m = self.badge_masks[i] > 0
                        ncc = (
                            _masked_ncc_score(sr, self.badge_rgbs[i, :, :, 0], m)
                            + _masked_ncc_score(sg, self.badge_rgbs[i, :, :, 1], m)
                            + _masked_ncc_score(sb, self.badge_rgbs[i, :, :, 2], m)
                        ) / 3.0
                        l1 = (
                            float(np.mean(np.abs(sr[m] - self.badge_rgbs[i, :, :, 0][m])))
                            + float(np.mean(np.abs(sg[m] - self.badge_rgbs[i, :, :, 1][m])))
                            + float(np.mean(np.abs(sb[m] - self.badge_rgbs[i, :, :, 2][m])))
                        ) / (3.0 * 255.0)
                        col_sim = max(0.0, 1.0 - l1 * 2.2)
                        sc = 0.55 * ncc + 0.45 * col_sim
                        if sc > best_score:
                            best_score = sc
                            best_id = bid
            return (best_id, best_score) if best_score >= threshold else (None, best_score)

        bid, sc = self._best_masked_match(
            patch, self.badge_ids, self.badge_grays, self.badge_masks, shifts=(-3, 0, 3)
        )
        return (bid, sc) if sc >= threshold else (None, sc)

    @staticmethod
    def _detect_cell_rarity_tier(rarity_patch_bgr: np.ndarray) -> Optional[int]:
        """Distinguish Purple (R4 -> ·一) vs Blue (R3 -> ·二) cell background glow in 装备调整."""
        if rarity_patch_bgr.size == 0 or rarity_patch_bgr.ndim != 3:
            return None
        p = rarity_patch_bgr.astype(np.int16)
        b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        # Purple glow has both high R and high B with lower G; Blue glow has B >> R
        purple_score = float(np.mean((r > 100) & (b > 110) & (r - g > 20) & (b - g > 20)))
        blue_score = float(np.mean((b > 110) & (b - r > 25)))
        if purple_score > blue_score + 0.02 and purple_score > 0.03:
            return 4
        if blue_score > purple_score + 0.02 and blue_score > 0.03:
            return 3
        return None

    def match_loadout_dice_cell(
        self,
        frame: np.ndarray,
        icon_roi: Rect,
        rarity_roi: Rect,
        ocr_label: str = "",
        threshold: float = 0.55,
    ) -> Tuple[Optional[int], float]:
        """Identify a die in the 4x4 loadout grid via color-aware RGB similarity + HSV hist + rarity + OCR."""
        if not self.loaded or frame is None or self.dice_rgbs is None:
            return None, -1.0
        patch_bgr = _crop_norm(frame, icon_roi)
        if patch_bgr.size == 0:
            return None, -1.0
        # Resize BGR -> RGB to 48x48
        th, tw = self.dice_rgbs.shape[1], self.dice_rgbs.shape[2]
        patch_rgb = np.stack([
            _resize_gray(patch_bgr[:, :, 2].astype(np.float32), th, tw),
            _resize_gray(patch_bgr[:, :, 1].astype(np.float32), th, tw),
            _resize_gray(patch_bgr[:, :, 0].astype(np.float32), th, tw),
        ], axis=2)
        patch_hist = _bgr_patch_hsv_hist(patch_bgr)
        ph_norm = float(np.linalg.norm(patch_hist)) + 1e-6

        best_idx = None
        best_score = -1.0
        for i in range(len(self.dice_icon_names)):
            m = self.dice_masks[i] > 0
            # Color L1 similarity on foreground die pixels (preserves true brightness & hue!)
            diff = np.mean(np.abs(patch_rgb[m] - self.dice_rgbs[i][m])) / 255.0
            rgb_sim = max(0.0, 1.0 - diff * 2.2)
            ref_h = self.dice_hists[i]
            hist_sim = float(np.dot(patch_hist, ref_h) / (ph_norm * (float(np.linalg.norm(ref_h)) + 1e-6)))
            sc = 0.65 * rgb_sim + 0.35 * hist_sim
            if sc > best_score:
                best_score = sc
                best_idx = i

        if best_idx is None or best_score < threshold:
            return None, best_score
        sc = best_score

        icon_name = self.dice_icon_names[best_idx]
        candidates = self._icon_to_dice_ids.get(icon_name, [])
        if not candidates:
            return None, sc
        if len(candidates) == 1:
            return candidates[0], sc

        # Disambiguate shared icon pair (·一 R4 purple vs ·二 R3 blue)
        cleaned = (ocr_label or "").replace(" ", "")
        if "·一" in cleaned or "一" in cleaned[-2:]:
            for d_id in candidates:
                if self.rules.dice[d_id].rarity == 4:
                    return d_id, sc
        if "·二" in cleaned or "二" in cleaned[-2:]:
            for d_id in candidates:
                if self.rules.dice[d_id].rarity == 3:
                    return d_id, sc

        rarity = self._detect_cell_rarity_tier(_crop_norm(frame, rarity_roi))
        if rarity is not None:
            for d_id in candidates:
                if self.rules.dice[d_id].rarity == rarity:
                    return d_id, sc

        # Default to higher rarity if ambiguous
        candidates_sorted = sorted(candidates, key=lambda i: self.rules.dice[i].rarity, reverse=True)
        return candidates_sorted[0], sc

    def _score_3d_die_vs_icon(
        self, patch_bgr: np.ndarray, icon_idx: int, net_probs: Optional[np.ndarray] = None
    ) -> float:
        """Combined DiceNet neural probability + HSV histogram + mean RGB color similarity."""
        if patch_bgr.size == 0 or self.dice_hists is None or self.dice_rgbs is None:
            return 0.0
        hist = _bgr_patch_hsv_hist(patch_bgr)
        h_norm = float(np.linalg.norm(hist)) + 1e-6
        ref_h = self.dice_hists[icon_idx]
        hsv_sim = float(np.dot(hist, ref_h) / (h_norm * (float(np.linalg.norm(ref_h)) + 1e-6)))

        rgb = patch_bgr[:, :, ::-1].astype(np.float32)
        p_mean = rgb.reshape(-1, 3).mean(axis=0)
        m = self.dice_masks[icon_idx] > 0
        t_mean = self.dice_rgbs[icon_idx][m].mean(axis=0) if np.any(m) else self.dice_rgbs[icon_idx].reshape(-1, 3).mean(axis=0)
        rgb_diff = float(np.mean(np.abs(p_mean - t_mean))) / 255.0
        rgb_sim = max(0.0, 1.0 - rgb_diff * 2.0)
        base_sim = 0.55 * hsv_sim + 0.45 * rgb_sim

        if net_probs is None and self._net_loaded:
            net_probs = self.predict_dice_net_probs(patch_bgr)
        if net_probs is not None and icon_idx < len(net_probs):
            return 0.65 * float(net_probs[icon_idx]) + 0.35 * base_sim
        return base_sim

    def match_battle_3d_die(
        self,
        frame: np.ndarray,
        die_center: Point,
        candidate_dice_ids: Tuple[int, ...],
        min_similarity: float = 0.50,
    ) -> Tuple[Optional[int], float]:
        """Identify a 3D die on the battle board strictly within `candidate_dice_ids` (prior pruning)."""
        if not self.loaded or frame is None or self.dice_hists is None or not candidate_dice_ids:
            return None, 0.0
        cx, cy = die_center
        roi: Rect = (
            max(0.0, cx - 0.020),
            max(0.0, cy - 0.032),
            min(1.0, cx + 0.020),
            min(1.0, cy + 0.032),
        )
        patch = _crop_norm(frame, roi)
        best_id = None
        best_sim = -1.0
        for d_id in dict.fromkeys(candidate_dice_ids):
            icon_idx = self._dice_id_to_icon_idx.get(d_id)
            if icon_idx is None:
                continue
            sim = self._score_3d_die_vs_icon(patch, icon_idx)
            if sim > best_sim:
                best_sim = sim
                best_id = d_id

        return (best_id, best_sim) if best_sim >= min_similarity else (None, best_sim)

    def match_battle_3d_dice_pool(
        self,
        frame: np.ndarray,
        die_centers: List[Point],
        equipped_dice_pool: Tuple[int, ...],
        min_similarity: float = 0.20,
    ) -> List[Optional[int]]:
        """Globally assign 3D board dice 1-to-1 against `equipped_dice_pool` respecting exact multiplicities."""
        n_dice = len(die_centers)
        if not self.loaded or frame is None or not die_centers or not equipped_dice_pool:
            return [None] * n_dice

        pool = [d_id for d_id in equipped_dice_pool if d_id in self._dice_id_to_icon_idx]
        if not pool:
            return [None] * n_dice

        patches = []
        for cx, cy in die_centers:
            roi: Rect = (
                max(0.0, cx - 0.020),
                max(0.0, cy - 0.032),
                min(1.0, cx + 0.020),
                min(1.0, cy + 0.032),
            )
            patches.append(_crop_norm(frame, roi))

        n_pool = len(pool)
        scores = np.zeros((n_dice, n_pool), dtype=np.float32)
        for i, patch in enumerate(patches):
            probs = self.predict_dice_net_probs(patch)
            cache: Dict[int, float] = {}
            for j, d_id in enumerate(pool):
                if d_id not in cache:
                    cache[d_id] = self._score_3d_die_vs_icon(patch, self._dice_id_to_icon_idx[d_id], net_probs=probs)
                scores[i, j] = cache[d_id]

        assigned: List[Optional[int]] = [None] * n_dice
        if n_dice <= n_pool <= 6:
            # Exact max-weight 1-to-1 matching (at most 6! = 720 states -> <0.2ms)
            best_total = -1.0
            best_perm: Tuple[int, ...] = ()
            used = [False] * n_pool
            cur: List[int] = []

            def _dfs(idx: int, total: float) -> None:
                nonlocal best_total, best_perm
                if idx == n_dice:
                    if total > best_total:
                        best_total = total
                        best_perm = tuple(cur)
                    return
                seen_ids = set()
                for j in range(n_pool):
                    if used[j] or pool[j] in seen_ids:
                        continue
                    seen_ids.add(pool[j])
                    used[j] = True
                    cur.append(j)
                    _dfs(idx + 1, total + float(scores[idx, j]))
                    cur.pop()
                    used[j] = False

            _dfs(0, 0.0)
            for i, j in enumerate(best_perm):
                if float(scores[i, j]) >= min_similarity:
                    assigned[i] = pool[j]
            return assigned

        # Greedy descending fallback when extra dice are present (e.g. 7-dice 丰饶·V)
        pairs = sorted(
            ((float(scores[i, j]), i, j) for i in range(n_dice) for j in range(n_pool)),
            reverse=True,
        )
        used_i, used_j = set(), set()
        for sc, i, j in pairs:
            if sc < min_similarity:
                break
            if i in used_i or j in used_j:
                continue
            assigned[i] = pool[j]
            used_i.add(i)
            used_j.add(j)

        # Unmatched extra dice (e.g. weather-added plain white die) fall back to open pool + 80893001
        fallback_cands = tuple(dict.fromkeys(tuple(pool) + (80893001,)))
        for i in range(n_dice):
            if assigned[i] is None:
                did, _ = self.match_battle_3d_die(frame, die_centers[i], fallback_cands, min_similarity=min_similarity)
                assigned[i] = did
        return assigned

    def identify_board_dice_open_set(
        self,
        frame: np.ndarray,
        die_centers: List[Point],
        min_similarity: float = 0.52,
    ) -> List[Optional[int]]:
        """Identify all 3D dice on the board directly without a pre-saved loadout pool (max 1 Legendary R6)."""
        n_dice = len(die_centers)
        if not self.loaded or frame is None or not die_centers or self.dice_hists is None:
            return [None] * n_dice

        icon_reps: List[Tuple[int, int, bool]] = []
        for icon_idx, icon_name in enumerate(self.dice_icon_names):
            cands = self._icon_to_dice_ids.get(icon_name, [])
            if not cands:
                continue
            rep_id = max(cands, key=lambda did: self.rules.dice[did].rarity)
            is_red = self.rules.dice[rep_id].is_red
            icon_reps.append((icon_idx, rep_id, is_red))

        per_die_ranked: List[List[Tuple[float, int, bool]]] = []
        for cx, cy in die_centers:
            roi: Rect = (
                max(0.0, cx - 0.020),
                max(0.0, cy - 0.032),
                min(1.0, cx + 0.020),
                min(1.0, cy + 0.032),
            )
            patch = _crop_norm(frame, roi)
            probs = self.predict_dice_net_probs(patch)
            ranked: List[Tuple[float, int, bool]] = []
            for icon_idx, rep_id, is_red in icon_reps:
                sc = self._score_3d_die_vs_icon(patch, icon_idx, net_probs=probs)
                ranked.append((sc, rep_id, is_red))
            ranked.sort(key=lambda x: x[0], reverse=True)
            per_die_ranked.append(ranked)

        assigned: List[Optional[int]] = [None] * n_dice
        red_claims: List[Tuple[float, int, int]] = []
        for i, ranked in enumerate(per_die_ranked):
            if ranked and ranked[0][0] >= min_similarity:
                sc, rep_id, is_red = ranked[0]
                if is_red:
                    red_claims.append((sc, i, rep_id))
                else:
                    assigned[i] = rep_id

        if red_claims:
            red_claims.sort(reverse=True)
            _, best_i, best_id = red_claims[0]
            assigned[best_i] = best_id
            for _, i, _ in red_claims[1:]:
                for sc, rep_id, is_red in per_die_ranked[i]:
                    if (not is_red) and sc >= min_similarity:
                        assigned[i] = rep_id
                        break

        return assigned

    def scan_challenge_detail_dice(
        self, frame: np.ndarray, slot_xs: Tuple[float, ...], slot_y: float
    ) -> Tuple[int, ...]:
        """Passively read the player's 6 crisp 2D dice hexagons on 挑战详情 (with max-1-red + rarity check)."""
        if not self.loaded or frame is None or frame.ndim != 3:
            return ()
        icon_reps: List[Tuple[int, str, int, bool]] = []
        for icon_idx, icon_name in enumerate(self.dice_icon_names):
            cands = self._icon_to_dice_ids.get(icon_name, [])
            if not cands:
                continue
            rep_id = max(cands, key=lambda did: self.rules.dice[did].rarity)
            icon_reps.append((icon_idx, icon_name, rep_id, self.rules.dice[rep_id].is_red))

        per_slot: List[List[Tuple[float, str, int, bool]]] = []
        patches = []
        for cx in slot_xs:
            roi: Rect = (cx - 0.014, slot_y - 0.025, cx + 0.014, slot_y + 0.025)
            patch = _crop_norm(frame, roi)
            patches.append(patch)
            probs = self.predict_dice_net_probs(patch)
            ranked: List[Tuple[float, str, int, bool]] = []
            for icon_idx, icon_name, rep_id, is_red in icon_reps:
                sc = self._score_3d_die_vs_icon(patch, icon_idx, net_probs=probs)
                ranked.append((sc, icon_name, rep_id, is_red))
            ranked.sort(key=lambda x: x[0], reverse=True)
            per_slot.append(ranked)

        chosen: List[Optional[int]] = [None] * len(slot_xs)
        red_claims: List[Tuple[float, int, int]] = []
        for i, ranked in enumerate(per_slot):
            if not ranked or ranked[0][0] < 0.30:
                continue
            sc, icon_name, rep_id, is_red = ranked[0]
            if is_red:
                red_claims.append((sc, i, rep_id))
            else:
                chosen[i] = self._resolve_pair_rarity(icon_name, patches[i], rep_id)

        if red_claims:
            red_claims.sort(reverse=True)
            _, best_i, best_id = red_claims[0]
            chosen[best_i] = best_id
            for _, i, _ in red_claims[1:]:
                for sc, icon_name, rep_id, is_red in per_slot[i]:
                    if not is_red:
                        chosen[i] = self._resolve_pair_rarity(icon_name, patches[i], rep_id)
                        break

        return tuple(d for d in chosen if d is not None)

    def _resolve_pair_rarity(self, icon_name: str, patch_bgr: np.ndarray, default_id: int) -> int:
        cands = self._icon_to_dice_ids.get(icon_name, [])
        if len(cands) <= 1:
            return default_id
        rarity = self._detect_cell_rarity_tier(patch_bgr)
        if rarity is not None:
            for d_id in cands:
                if self.rules.dice[d_id].rarity == rarity:
                    return d_id
        return default_id
