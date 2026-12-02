"""
Smart Webtoon Panel Extractor & Cinema 16:9 Framer.
- Strips white/black webtoon gutters.
- Splits multi-box vertical strips (e.g. top eye close-up + bottom character gasp) into
  sequential sub-shots while filtering out stray clipped speech-box slivers.
- Computes artwork focus (skin + color saturation + ink edges, ignoring white speech bubbles)
  and prepares clean 16:9 movie canvases with blurred/atmospheric wing-fill only when needed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

import cv2
import numpy as np
from PIL import Image


@dataclass
class ExtractedBox:
    image_bgr: np.ndarray          # Clean cropped panel box (BGR uint8)
    focus_xy: Tuple[float, float]  # Normalized (fx, fy) in [0, 1]
    bubble_mask: np.ndarray        # Float32 [0..1] mask of white speech bubbles/boxes


def detect_speech_bubble_mask(img_bgr: np.ndarray) -> np.ndarray:
    """
    Detect bright white speech bubbles / narration boxes so depth parallax & face warps
    keep text crisp and never mistake speech bubbles for faces or foreground characters.
    """
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)

    # White interior: high brightness, very low saturation
    white = ((gray > 235) & (hsv[:, :, 1] < 22)).astype(np.uint8) * 255
    # Close over black text letters inside the bubble
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    closed = cv2.morphologyEx(white, cv2.MORPH_CLOSE, k_close)

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    mask = np.zeros((h, w), dtype=np.float32)
    min_area = max(900, int(h * w * 0.008))
    max_area = int(h * w * 0.55)

    for idx in range(1, num_labels):
        area = stats[idx, cv2.CC_STAT_AREA]
        bw = stats[idx, cv2.CC_STAT_WIDTH]
        bh = stats[idx, cv2.CC_STAT_HEIGHT]
        if min_area <= area <= max_area and bw > 40 and bh > 30:
            mask[labels == idx] = 1.0

    if mask.max() > 0:
        mask = cv2.GaussianBlur(mask, (11, 11), 0)
    return np.clip(mask, 0.0, 1.0)


def compute_artwork_focus(img_bgr: np.ndarray, bubble_mask: np.ndarray) -> Tuple[float, float]:
    """
    Return normalized (fx, fy) snapping onto detected anime faces first (so heads are NEVER
    cropped off in 16:9 widescreen!), falling back to character skin + saturation + ink edges.
    """
    h, w = img_bgr.shape[:2]

    # Priority 1: If an anime face exists in this panel box, anchor camera on face/upper-chest!
    cascade_file = Path(__file__).resolve().parent / "models" / "lbpcascade_animeface.xml"
    if cascade_file.exists():
        cascade = cv2.CascadeClassifier(str(cascade_file))
        if not cascade.empty():
            scale = min(1.0, 640.0 / float(max(h, w)))
            small = cv2.resize(img_bgr, (max(32, int(w * scale)), max(32, int(h * scale))))
            g_small = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
            faces = cascade.detectMultiScale(g_small, scaleFactor=1.08, minNeighbors=4, minSize=(36, 36))
            best = None
            best_area = 0
            for (sx, sy, sw_f, sh_f) in faces:
                fx0, fy0 = int(sx / scale), int(sy / scale)
                fw0, fh0 = int(sw_f / scale), int(sh_f / scale)
                if float(bubble_mask[fy0:min(h, fy0 + fh0), fx0:min(w, fx0 + fw0)].mean()) > 0.30:
                    continue
                if fw0 * fh0 > best_area:
                    best_area = fw0 * fh0
                    best = (fx0, fy0, fw0, fh0)
            if best is not None:
                fx0, fy0, fw0, fh0 = best
                cx_norm = (fx0 + 0.5 * fw0) / float(w)
                # Frame slightly below eye-level so full hair + head + shoulders sit in 16:9 sweet spot
                cy_norm = (fy0 + 0.62 * fh0) / float(h)
                return float(np.clip(cx_norm, 0.18, 0.82)), float(np.clip(cy_norm, 0.18, 0.82))

    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)

    not_bubble = 1.0 - bubble_mask
    not_black = (gray > 18).astype(np.float32)
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    skin = (
        cv2.inRange(hsv, (0, 22, 70), (26, 185, 255)).astype(np.float32) / 255.0
    )
    edges = cv2.Canny(gray, 60, 150).astype(np.float32) / 255.0

    # Slight upper-half bias so standing characters prefer upper torso/head over legs
    upper_bias = np.linspace(1.25, 0.75, h, dtype=np.float32)[:, None]
    weights = not_bubble * not_black * (0.35 + 1.4 * sat + 2.2 * skin + 0.8 * edges) * upper_bias
    total = float(weights.sum())
    if total < 1e-3:
        return 0.5, 0.42

    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)
    fy = float((weights.sum(axis=1) * ys).sum() / total)
    fx = float((weights.sum(axis=0) * xs).sum() / total)
    return float(np.clip(fx, 0.15, 0.85)), float(np.clip(fy, 0.15, 0.85))


def _is_mostly_speech_sliver(box_bgr: np.ndarray) -> bool:
    """Reject tiny clipped top/bottom narration-box remnants (mostly pure white + text)."""
    h, w = box_bgr.shape[:2]
    if h < 110:
        return True
    gray = cv2.cvtColor(box_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(box_bgr, cv2.COLOR_BGR2HSV)
    white_ratio = float(((gray > 238) & (hsv[:, :, 1] < 20)).mean())
    color_ratio = float((hsv[:, :, 1] > 32).mean())
    if white_ratio > 0.72 and color_ratio < 0.08:
        return True
    return False


def extract_artwork_boxes(panel_path: Path, max_subshots: int = 2) -> List[ExtractedBox]:
    """
    Extract 1 or 2 clean artwork sub-panels from a raw vertical webtoon strip,
    removing pure-white/black horizontal gutters and stray speech-box slivers.
    """
    with Image.open(panel_path) as pil_img:
        rgb = np.array(pil_img.convert("RGB"))
    img_bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    h, w = img_bgr.shape[:2]

    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)

    # A row is "gutter" if >= 94% of pixels are pure white (>243, low sat)
    row_white = ((gray > 243) & (hsv[:, :, 1] < 15)).mean(axis=1)
    is_art_row = row_white < 0.94

    # Bridge small internal white gaps (< 28px) so single panels stay intact,
    # while real inter-panel gutters (>= 35px) split cleanly into sub-shots.
    spans: List[Tuple[int, int]] = []
    in_span = False
    start_y = 0
    for y, active in enumerate(is_art_row):
        if active and not in_span:
            start_y = y
            in_span = True
        elif not active and in_span:
            spans.append((start_y, y))
            in_span = False
    if in_span:
        spans.append((start_y, h))

    merged: List[Tuple[int, int]] = []
    for s, e in spans:
        if merged and (s - merged[-1][1]) < 34:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))

    valid_boxes: List[np.ndarray] = []
    for s, e in merged:
        if (e - s) < max(110, int(h * 0.09)):
            continue
        crop = img_bgr[s:e, :].copy()
        # Also trim pure-white left/right margins if present
        cg = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        chsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        col_white = ((cg > 243) & (chsv[:, :, 1] < 15)).mean(axis=0)
        xs = np.where(col_white < 0.96)[0]
        if len(xs) > 40:
            crop = crop[:, int(xs[0]):int(xs[-1]) + 1]
        if not _is_mostly_speech_sliver(crop):
            valid_boxes.append(crop)

    if not valid_boxes:
        valid_boxes = [img_bgr]

    # Keep the largest / main boxes (in top-to-bottom reading order) up to max_subshots
    if len(valid_boxes) > max_subshots:
        ranked = sorted(
            enumerate(valid_boxes),
            key=lambda item: item[1].shape[0] * item[1].shape[1],
            reverse=True,
        )[:max_subshots]
        valid_boxes = [b for _, b in sorted(ranked, key=lambda x: x[0])]

    results: List[ExtractedBox] = []
    for box in valid_boxes:
        bmask = detect_speech_bubble_mask(box)
        fx, fy = compute_artwork_focus(box, bmask)
        results.append(ExtractedBox(image_bgr=box, focus_xy=(fx, fy), bubble_mask=bmask))
    return results


def compose_cinema_plate(
    box: ExtractedBox,
    canvas_w: int = 1920,
    canvas_h: int = 1080,
    overscan: float = 1.12,
) -> Tuple[np.ndarray, np.ndarray, Tuple[float, float]]:
    """
    Prepare a high-res overscanned 16:9 plate `(plate_bgr, plate_bubble_mask, focus_xy)`
    ready for 2.5D GPU parallax rendering:
    - If the panel aspect ratio is reasonably close to widescreen/square (>= 0.68),
      scales to fill width with focus-aware vertical framing so artwork fills 100% edge-to-edge!
    - If the panel is a very tall full-body portrait (< 0.68), builds an atmospheric dark
      depth-matched cinema backdrop + crisp foreground panel with soft edge blend so heads
      and feet aren't chopped off.
    """
    target_w = int(round(canvas_w * overscan))
    target_h = int(round(canvas_h * overscan))

    src = box.image_bgr
    bmask = box.bubble_mask
    sh, sw = src.shape[:2]
    fx, fy = box.focus_xy
    aspect = sw / max(1.0, float(sh))

    if aspect >= 0.66:
        # Full-bleed widescreen cinema crop centered on artwork focus (ignoring white bubbles)
        scale = max(target_w / float(sw), target_h / float(sh))
        nw = max(target_w, int(round(sw * scale)))
        nh = max(target_h, int(round(sh * scale)))
        resized = cv2.resize(src, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
        rmask = cv2.resize(bmask, (nw, nh), interpolation=cv2.INTER_LINEAR)

        cx = int(round(fx * nw))
        cy = int(round(fy * nh))
        x0 = int(np.clip(cx - target_w // 2, 0, nw - target_w))
        y0 = int(np.clip(cy - target_h // 2, 0, nh - target_h))

        plate = resized[y0:y0 + target_h, x0:x0 + target_w].copy()
        pmask = rmask[y0:y0 + target_h, x0:x0 + target_w].copy()
        nfx = float(np.clip((cx - x0) / float(target_w), 0.15, 0.85))
        nfy = float(np.clip((cy - y0) / float(target_h), 0.15, 0.85))
        return plate, pmask, (nfx, nfy)

    # Tall vertical portrait shot: fill ~76% width or full height + dark atmospheric cinema wings
    bg_scale = max(target_w / float(sw), target_h / float(sh))
    bg_w = max(target_w, int(round(sw * bg_scale)))
    bg_h = max(target_h, int(round(sh * bg_scale)))
    bg = cv2.resize(src, (bg_w, bg_h), interpolation=cv2.INTER_LINEAR)
    bx0 = (bg_w - target_w) // 2
    by0 = int(np.clip(int(fy * bg_h) - target_h // 2, 0, bg_h - target_h))
    bg = bg[by0:by0 + target_h, bx0:bx0 + target_w]
    bg = cv2.GaussianBlur(bg, (0, 0), sigmaX=28, sigmaY=28)
    bg = np.clip(bg.astype(np.float32) * 0.34, 0, 255).astype(np.uint8)

    # Scale foreground to fit comfortably with generous width (~62% of 16:9 width if possible)
    fg_scale = max(target_h / float(sh), (target_w * 0.60) / float(sw))
    fg_w = min(target_w, int(round(sw * fg_scale)))
    fg_h = int(round(sh * fg_scale))
    fg = cv2.resize(src, (fg_w, fg_h), interpolation=cv2.INTER_LANCZOS4)
    fmask = cv2.resize(bmask, (fg_w, fg_h), interpolation=cv2.INTER_LINEAR)

    # Crop vertically around focus if fg_h > target_h
    if fg_h > target_h:
        fy0 = int(np.clip(int(fy * fg_h) - target_h // 2, 0, fg_h - target_h))
        fg = fg[fy0:fy0 + target_h, :]
        fmask = fmask[fy0:fy0 + target_h, :]
        nfy = float(np.clip((fy * fg_h - fy0) / float(target_h), 0.15, 0.85))
        fg_h = target_h
    else:
        nfy = fy

    ox = (target_w - fg_w) // 2
    oy = (target_h - fg_h) // 2

    plate = bg.copy()
    pmask = np.zeros((target_h, target_w), dtype=np.float32)

    # Soft feathered lateral border blend
    alpha = np.ones((fg_h, fg_w), dtype=np.float32)
    feather = min(28, max(8, fg_w // 28))
    ramp = np.linspace(0.0, 1.0, feather, dtype=np.float32)
    alpha[:, :feather] *= ramp[None, :]
    alpha[:, -feather:] *= ramp[None, ::-1]

    roi = plate[oy:oy + fg_h, ox:ox + fg_w].astype(np.float32)
    blended = roi * (1.0 - alpha[:, :, None]) + fg.astype(np.float32) * alpha[:, :, None]
    plate[oy:oy + fg_h, ox:ox + fg_w] = np.clip(blended, 0, 255).astype(np.uint8)
    pmask[oy:oy + fg_h, ox:ox + fg_w] = fmask

    # Subtle dark panel pillar shadow
    nfx = float(np.clip((ox + fx * fg_w) / float(target_w), 0.2, 0.8))
    return plate, pmask, (nfx, nfy)

