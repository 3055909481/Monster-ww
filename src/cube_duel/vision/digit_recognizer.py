# Copyright (c) 2026 Ryshcyn <https://github.com/Ryshcyn/cube-duel>
# Licensed under the MIT License; see LICENSE in this directory.
# app-runtime 定制增量保留原作者署名，详见 README.md 与 docs/plugins.md。

"""Dedicated 0-9 Art-Deco digit recognizer for FateDice Score & HP ROIs (V3 P1.5).

Replaces generic OCR on TURN_SCORE_VALUE, PLAYER_HP, and ENEMY_HP to eliminate 3<->5 font
misreads while running in <1 ms using pure numpy (zero extra dependencies).
"""
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .regions import Rect

DEFAULT_DIGIT_BANK_PATH = Path(__file__).resolve().parents[3] / "assets" / "cube_duel" / "data" / "digit_bank.npz"

TMPL_W = 16
TMPL_H = 24


def _crop_norm(frame: np.ndarray, rect: Rect) -> np.ndarray:
    h, w = frame.shape[:2]
    x1 = max(0, min(w - 1, int(rect[0] * w)))
    y1 = max(0, min(h - 1, int(rect[1] * h)))
    x2 = max(x1 + 1, min(w, int(rect[2] * w)))
    y2 = max(y1 + 1, min(h, int(rect[3] * h)))
    return frame[y1:y2, x1:x2]


def _resize_bilinear(img: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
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


def _grad_mag(img: np.ndarray) -> np.ndarray:
    gx = np.abs(np.diff(img, axis=1, prepend=img[:, :1]))
    gy = np.abs(np.diff(img, axis=0, prepend=img[:1, :]))
    return np.hypot(gx, gy).astype(np.float32)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    az = a - float(a.mean())
    bz = b - float(b.mean())
    denom = float(np.sqrt(np.sum(az * az) * np.sum(bz * bz))) + 1e-6
    return float(np.sum(az * bz) / denom)


def _connected_components(binary: np.ndarray) -> List[Tuple[int, int, int, int, np.ndarray]]:
    """Return list of (x0, y0, x1, y1, local_mask_uint8) for 4-connected foreground components."""
    h, w = binary.shape
    visited = np.zeros((h, w), dtype=bool)
    comps: List[Tuple[int, int, int, int, np.ndarray]] = []
    for y in range(h):
        for x in range(w):
            if not binary[y, x] or visited[y, x]:
                continue
            q = deque([(y, x)])
            visited[y, x] = True
            pixels = []
            min_x = max_x = x
            min_y = max_y = y
            while q:
                cy, cx = q.popleft()
                pixels.append((cy, cx))
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and binary[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        q.append((ny, nx))
            if len(pixels) < 12:
                continue
            ch = max_y - min_y + 1
            cw = max_x - min_x + 1
            local = np.zeros((ch, cw), dtype=np.float32)
            for py, px in pixels:
                local[py - min_y, px - min_x] = 1.0
            comps.append((min_x, min_y, max_x + 1, max_y + 1, local))
    return comps


class DigitRecognizer:
    """Fast pure-numpy 0-9 digit recognizer with dedicated upper-half 3-vs-5 disambiguation."""

    def __init__(self, bank_path: Optional[Path] = None):
        self.bank_path = Path(bank_path) if bank_path else DEFAULT_DIGIT_BANK_PATH
        self.loaded: bool = False
        self.masks: Optional[np.ndarray] = None    # (10, 24, 16)
        self.edges: Optional[np.ndarray] = None    # (10, 24, 16)
        self.aspects: Optional[np.ndarray] = None  # (10,)
        self._load()

    def _load(self) -> None:
        if not self.bank_path.exists():
            return
        try:
            data = np.load(self.bank_path, allow_pickle=False)
            self.masks = data["masks"].astype(np.float32)
            self.edges = data["edges"].astype(np.float32)
            self.aspects = data["aspects"].astype(np.float32)
            self.loaded = self.masks.shape == (10, TMPL_H, TMPL_W)
        except Exception:
            self.loaded = False

    def classify_mask(self, local_mask: np.ndarray, aspect: float) -> Tuple[int, float]:
        """Classify a single tight-cropped foreground binary/float mask into digit 0..9 and confidence."""
        assert self.masks is not None and self.edges is not None and self.aspects is not None
        m = _resize_bilinear(local_mask.astype(np.float32), TMPL_H, TMPL_W)
        e = _grad_mag(m)
        scores = np.zeros(10, dtype=np.float32)
        for d in range(10):
            s_m = _ncc(m, self.masks[d])
            s_e = _ncc(e, self.edges[d])
            asp_pen = min(0.18, abs(aspect - float(self.aspects[d])) * 0.25)
            scores[d] = 0.62 * s_m + 0.38 * s_e - asp_pen

        ranked = np.argsort(scores)[::-1]
        best_d = int(ranked[0])
        second_d = int(ranked[1])
        best_sc = float(scores[best_d])

        # Dedicated upper-half (rows 0..8) geometric tie-breaker whenever 3 and 5 are close!
        # In the Art-Deco font: 3 extends to upper-right with a left notch at rows 3-5,
        # whereas 5 drops down the upper-left edge with an open upper-right corner.
        if {best_d, second_d} == {3, 5} or (best_d in (3, 5) and abs(float(scores[3]) - float(scores[5])) < 0.22):
            u_m = m[:8, :]
            u3 = _ncc(u_m, self.masks[3, :8, :])
            u5 = _ncc(u_m, self.masks[5, :8, :])
            if u3 > u5 + 0.04:
                best_d = 3
                best_sc = max(float(scores[3]), 0.5 * float(scores[3]) + 0.5 * u3)
            elif u5 > u3 + 0.04:
                best_d = 5
                best_sc = max(float(scores[5]), 0.5 * float(scores[5]) + 0.5 * u5)

        return best_d, best_sc

    def _split_wide_component(
        self, x0: int, y0: int, x1: int, y1: int, local: np.ndarray, median_h: float
    ) -> List[Tuple[int, int, int, int, np.ndarray]]:
        """Split two touching digits horizontally at the minimum-ink column valley near center."""
        ch, cw = local.shape
        aspect = cw / float(max(1, ch))
        if aspect <= 0.88 or cw < 14:
            return [(x0, y0, x1, y1, local)]
        # Number of expected touching digits (usually 2)
        n_parts = max(2, min(4, int(round(aspect / 0.56))))
        col_sum = local.sum(axis=0)
        cuts = [0]
        for k in range(1, n_parts):
            center = int(round(cw * k / n_parts))
            lo = max(cuts[-1] + 4, center - max(3, cw // (n_parts * 4)))
            hi = min(cw - 4, center + max(3, cw // (n_parts * 4)))
            if lo < hi:
                split_x = lo + int(np.argmin(col_sum[lo:hi]))
                cuts.append(split_x)
        cuts.append(cw)
        out = []
        for a, b in zip(cuts[:-1], cuts[1:]):
            sub = local[:, a:b]
            ys, xs = np.where(sub > 0)
            if len(ys) < 10:
                continue
            sy0, sy1 = int(ys.min()), int(ys.max()) + 1
            sx0, sx1 = int(xs.min()), int(xs.max()) + 1
            out.append((x0 + a + sx0, y0 + sy0, x0 + a + sx1, y0 + sy1, sub[sy0:sy1, sx0:sx1]))
        return out or [(x0, y0, x1, y1, local)]

    def read_int_from_patch(
        self,
        patch_bgr: np.ndarray,
        min_conf: float = 0.50,
        min_digit_h_ratio: float = 0.20,
        max_digit_h_ratio: float = 0.94,
        ignore_left_icon: bool = False,
    ) -> Tuple[Optional[int], float]:
        """Extract and read a multi-digit integer from a BGR/RGB ROI patch.

        Returns `(value, min_char_confidence)` or `(None, 0.0)` when no reliable number is found.
        """
        if not self.loaded or patch_bgr is None or patch_bgr.size == 0:
            return None, 0.0

        h, w = patch_bgr.shape[:2]
        if h < 10 or w < 8:
            return None, 0.0

        # Foreground extraction: max-channel works identically for green-outlined score & white HP
        max_ch = patch_bgr.max(axis=2).astype(np.float32) if patch_bgr.ndim == 3 else patch_bgr.astype(np.float32)
        bg = float(np.percentile(max_ch, 25))
        peak = float(np.percentile(max_ch, 99))
        if peak - bg < 35.0:
            return None, 0.0

        # Try two thresholds if needed (moderate captures outlined strokes, high separates bright white HP from glow)
        best_result: Tuple[Optional[int], float] = (None, 0.0)
        for frac in (0.34, 0.48, 0.24):
            thr = bg + max(28.0, (peak - bg) * frac)
            binary = max_ch >= thr
            raw_comps = _connected_components(binary)
            if not raw_comps:
                continue

            # Filter out tiny specks, wide HP bars, and border artifacts
            min_h = max(8, int(h * min_digit_h_ratio))
            max_h = max(min_h + 2, int(h * max_digit_h_ratio))
            cands = []
            for x0, y0, x1, y1, loc in raw_comps:
                ch, cw = y1 - y0, x1 - x0
                if ch < min_h or ch > max_h:
                    continue
                asp = cw / float(ch)
                if asp < 0.16 or asp > 2.4:
                    continue
                cands.append((x0, y0, x1, y1, loc))
            if not cands:
                continue

            # Group candidates on the dominant text line by height & vertical center
            heights = [c[3] - c[1] for c in cands]
            # Prefer tallest consistent cluster (digits are usually the main tall glyph row)
            med_h = float(np.median(heights))
            # Split any wide touching-digit blobs
            split_cands = []
            for x0, y0, x1, y1, loc in cands:
                split_cands.extend(self._split_wide_component(x0, y0, x1, y1, loc, med_h))

            # Classify each candidate and keep valid digits aligned on a single horizontal line
            scored = []
            for x0, y0, x1, y1, loc in split_cands:
                ch, cw = y1 - y0, x1 - x0
                asp = cw / float(max(1, ch))
                if asp < 0.18 or asp > 0.92:
                    continue
                d, sc = self.classify_mask(loc, asp)
                if sc >= min_conf:
                    scored.append((x0, y0, x1, y1, d, sc))
            if not scored:
                continue

            # If HP ROI has a heart icon on the far left that somehow scored weakly, drop outlier-height/distant left item
            scored.sort(key=lambda item: item[0])
            if len(scored) >= 2:
                # Filter to the largest vertically-aligned group (same row & similar height)
                best_group = []
                for anchor in scored:
                    ah = anchor[3] - anchor[1]
                    acy = 0.5 * (anchor[1] + anchor[3])
                    grp = [
                        s for s in scored
                        if 0.72 * ah <= (s[3] - s[1]) <= 1.35 * ah
                        and abs(0.5 * (s[1] + s[3]) - acy) <= 0.30 * ah
                    ]
                    if (len(grp), sum(g[5] for g in grp)) > (len(best_group), sum(g[5] for g in best_group)):
                        best_group = grp
                scored = sorted(best_group, key=lambda item: item[0])

            if ignore_left_icon and len(scored) >= 2:
                # Heart icon sits to the left of digits with a noticeably larger gap than inter-digit spacing
                gaps = [scored[i + 1][0] - scored[i][2] for i in range(len(scored) - 1)]
                med_w = float(np.median([s[2] - s[0] for s in scored]))
                if gaps and gaps[0] > max(med_w * 0.95, 10.0) and scored[0][5] < 0.72:
                    scored = scored[1:]

            if not scored:
                continue
            val = int("".join(str(s[4]) for s in scored))
            min_sc = min(s[5] for s in scored)
            avg_sc = sum(s[5] for s in scored) / len(scored)
            # Prefer higher minimum character confidence (and reasonable digit count)
            if best_result[0] is None or (min_sc + 0.3 * avg_sc) > best_result[1]:
                best_result = (val, min_sc + 0.3 * avg_sc)
                if min_sc >= 0.78:
                    return val, min_sc

        if best_result[0] is not None:
            return best_result[0], min(1.0, best_result[1] / 1.3)
        return None, 0.0

    def read_int(
        self,
        frame: Optional[np.ndarray],
        rect: Rect,
        min_conf: float = 0.52,
        ignore_left_icon: bool = False,
    ) -> Tuple[Optional[int], float]:
        if frame is None or not self.loaded:
            return None, 0.0
        patch = _crop_norm(frame, rect)
        return self.read_int_from_patch(patch, min_conf=min_conf, ignore_left_icon=ignore_left_icon)
