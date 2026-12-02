"""
Audio-Driven Anime Lip-Sync & Eye-Blink Rig for 2D Manhwa Panels.
- Decodes per-scene voice audio (`.mp3` / `.wav`) via FFmpeg/soundfile into a 30 FPS
  syllable-accurate speech envelope.
- Detects unmasked anime faces (`lbpcascade_animeface.xml` + skin/mask verification).
- Automatically synthesizes 3 crisp 2D anime viseme states (`Closed`, `Half-Open`, `Open`)
  whether the source panel's mouth was drawn OPEN or CLOSED, plus local jaw mesh motion!
- Animates natural periodic anime eye-blinks even during non-speaking reactions.
"""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np


MODELS_DIR = Path(__file__).resolve().parent / "models"
CASCADE_PATH = MODELS_DIR / "lbpcascade_animeface.xml"


def extract_voice_envelope(
    audio_path: Optional[Path],
    duration: float,
    fps: int = 30,
    ffmpeg_exe: str = r"C:\ffmpeg\bin\ffmpeg.exe",
) -> np.ndarray:
    """
    Compute a normalized `[0..1]` per-frame vocal syllable envelope of length `ceil(duration * fps)`.
    Uses speech-band emphasis so consonants/pauses dip cleanly to 0 (closing the mouth between words)
    while vowels pop cleanly to 0.5–1.0.
    """
    n_frames = max(1, int(math.ceil(duration * fps)))
    if audio_path is None or not Path(audio_path).exists():
        return np.zeros(n_frames, dtype=np.float32)

    samples: Optional[np.ndarray] = None
    sr = 16000

    # Fast, reliable decode via FFmpeg raw float32 mono pipe
    if Path(ffmpeg_exe).exists():
        cmd = [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel", "error",
            "-i", str(audio_path),
            "-vn",
            "-ac", "1",
            "-ar", str(sr),
            "-af", "highpass=f=180,lowpass=f=3400",
            "-f", "f32le",
            "-",
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=15)
        if res.returncode == 0 and len(res.stdout) >= 4:
            samples = np.frombuffer(res.stdout, dtype=np.float32).copy()

    if samples is None or len(samples) == 0:
        try:
            import librosa

            y, _ = librosa.load(str(audio_path), sr=sr, mono=True)
            samples = y.astype(np.float32)
        except Exception:
            return np.zeros(n_frames, dtype=np.float32)

    hop = max(1, int(round(sr / float(fps))))
    env = np.zeros(n_frames, dtype=np.float32)
    for i in range(n_frames):
        s = i * hop
        e = min(len(samples), s + hop)
        if s < len(samples) and e > s:
            chunk = samples[s:e]
            env[i] = float(np.sqrt(np.mean(chunk * chunk) + 1e-9))

    p95 = float(np.percentile(env, 95)) if env.max() > 0 else 0.0
    if p95 < 1e-4:
        return np.zeros(n_frames, dtype=np.float32)

    # Gate background noise floor so silent pauses truly close the mouth
    noise_gate = p95 * 0.16
    norm = np.clip((env - noise_gate) / max(1e-5, p95 - noise_gate), 0.0, 1.0)

    # Light asymmetric smoothing (fast attack, natural syllable release)
    smoothed = np.zeros_like(norm)
    cur = 0.0
    for i, val in enumerate(norm):
        if val >= cur:
            cur = 0.68 * val + 0.32 * cur
        else:
            cur = 0.42 * val + 0.58 * cur
        smoothed[i] = cur

    return smoothed.astype(np.float32)


@dataclass
class AnimeFaceRig:
    """Precomputed 2D anime viseme & blink patches on the overscanned cinema plate."""
    face_box: Tuple[int, int, int, int]       # (fx, fy, fw, fh)
    roi_box: Tuple[int, int, int, int]        # (rx0, ry0, rx1, ry1) face+chin region
    base_roi: np.ndarray                      # Original plate ROI (BGR uint8)
    closed_roi: np.ndarray                    # Mouth-closed state ROI
    half_roi: np.ndarray                      # Mouth-half-open state ROI
    open_roi: np.ndarray                      # Mouth-open state ROI
    wide_roi: np.ndarray                      # Mouth-wide-open state ROI
    blink_roi: Optional[np.ndarray]           # Closed-eyelid patch over eye band
    eye_band: Optional[Tuple[int, int, int, int]]  # Relative to roi_box: (ex0, ey0, ex1, ey1)
    was_drawn_open: bool


def _warp_vertical_pinch(
    patch: np.ndarray,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    squeeze: float,
    chin_shift: float = 0.0,
) -> np.ndarray:
    """
    Smooth local 2D radial warp on an ROI patch:
    - `squeeze > 0` pinches upper & lower lips toward `cy` (closing an open mouth)
    - `squeeze < 0` parts lips away from `cy` (opening a mouth)
    - `chin_shift` shifts the lower jaw smoothly (+ down, - up).
    """
    h, w = patch.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    nx = (xx - cx) / max(4.0, rx)
    ny = (yy - cy) / max(4.0, ry)
    r2 = nx * nx + ny * ny
    weight = np.exp(-r2 * 1.35)

    # Inverse mapping for cv2.remap: to move pixels toward cy, sample further from cy
    dy_pinch = (yy - cy) * squeeze * weight

    # Smooth jaw drop/lift below mouth center
    jaw_nx = (xx - cx) / max(6.0, rx * 1.55)
    jaw_ny = np.clip((yy - cy) / max(6.0, ry * 2.4), 0.0, 1.5)
    jaw_w = np.exp(-(jaw_nx * jaw_nx) * 0.9) * np.exp(-((jaw_ny - 0.55) ** 2) * 1.8) * (yy > cy - ry * 0.2)
    dy_jaw = -chin_shift * jaw_w

    map_x = xx
    map_y = np.clip(yy + dy_pinch + dy_jaw, 0.0, h - 1.0).astype(np.float32)
    return cv2.remap(patch, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _estimate_skin_bgr(face_bgr: np.ndarray) -> np.ndarray:
    """Estimate clean cheek/chin anime skin BGR color from bright low-to-mid saturation pixels."""
    h, w = face_bgr.shape[:2]
    sub = face_bgr[int(h * 0.42):int(h * 0.85), int(w * 0.18):int(w * 0.82)]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    # Anime skin: warm hue, light-to-medium value, non-white, non-dark-ink
    mask = (
        (hsv[:, :, 2] > 105)
        & (hsv[:, :, 2] < 245)
        & (hsv[:, :, 1] > 12)
        & (hsv[:, :, 1] < 155)
        & ((hsv[:, :, 0] <= 26) | (hsv[:, :, 0] >= 165))
    )
    if int(mask.sum()) >= 30:
        med = np.median(sub[mask], axis=0)
        return med.astype(np.uint8)
    # Fallback to median bright pixel
    bright = hsv[:, :, 2] > 110
    if int(bright.sum()) >= 20:
        return np.median(sub[bright], axis=0).astype(np.uint8)
    return np.array([175, 185, 215], dtype=np.uint8)


def _estimate_ink_bgr(face_bgr: np.ndarray) -> Tuple[int, int, int]:
    """Estimate the dark anime line-art color of the panel."""
    gray = cv2.cvtColor(face_bgr, cv2.COLOR_BGR2GRAY)
    dark = face_bgr[gray < 65]
    if len(dark) >= 20:
        c = np.percentile(dark, 25, axis=0)
        return int(c[0]), int(c[1]), int(c[2])
    return (28, 24, 30)


def build_face_rig_for_plate(
    plate_bgr: np.ndarray,
    bubble_mask: np.ndarray,
) -> Optional[AnimeFaceRig]:
    """
    Detect primary unmasked anime face on `plate_bgr` and pre-synthesize crisp
    Closed / Half / Open / Wide mouth viseme patches + Eyelid Blink patch.
    Returns `None` if no clear unmasked character face is visible.
    """
    if not CASCADE_PATH.exists():
        return None

    cascade = cv2.CascadeClassifier(str(CASCADE_PATH))
    if cascade.empty():
        return None

    ph, pw = plate_bgr.shape[:2]
    # Run detector at half resolution for speed & scale stability
    scale = 0.5
    small = cv2.resize(plate_bgr, (int(pw * scale), int(ph * scale)), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(gray)

    faces = cascade.detectMultiScale(
        gray,
        scaleFactor=1.08,
        minNeighbors=4,
        minSize=(48, 48),
    )
    if len(faces) == 0:
        return None

    # Pick largest valid face that is NOT inside a speech bubble and HAS unmasked lower-face skin
    best_face: Optional[Tuple[int, int, int, int]] = None
    best_score = 0.0

    for (sx, sy, sw, sh) in faces:
        fx, fy, fw, fh = int(sx / scale), int(sy / scale), int(sw / scale), int(sh / scale)
        fx = max(0, fx)
        fy = max(0, fy)
        fw = min(pw - fx, fw)
        fh = min(ph - fy, fh)
        if fw < 90 or fh < 90:
            continue

        # Reject if heavily overlapping a white speech bubble
        b_ratio = float(bubble_mask[fy:fy + fh, fx:fx + fw].mean())
        if b_ratio > 0.28:
            continue

        # Verify lower face (mouth/chin area) has real skin (rejects ninja/assassin cloth masks!)
        lower = plate_bgr[fy + int(fh * 0.55):fy + int(fh * 0.94), fx + int(fw * 0.22):fx + int(fw * 0.78)]
        if lower.size == 0:
            continue
        lhsv = cv2.cvtColor(lower, cv2.COLOR_BGR2HSV)
        skin_mask = (
            (lhsv[:, :, 2] > 95)
            & (lhsv[:, :, 2] < 246)
            & (lhsv[:, :, 1] > 12)
            & (lhsv[:, :, 1] < 165)
            & ((lhsv[:, :, 0] <= 28) | (lhsv[:, :, 0] >= 162))
        )
        skin_ratio = float(skin_mask.mean())
        if skin_ratio < 0.20:
            continue

        score = float(fw * fh) * (0.5 + skin_ratio)
        if score > best_score:
            best_score = score
            best_face = (fx, fy, fw, fh)

    if best_face is None:
        return None

    fx, fy, fw, fh = best_face
    # Expand ROI slightly below chin for smooth jaw motion
    rx0 = max(0, fx - int(fw * 0.08))
    ry0 = max(0, fy - int(fh * 0.05))
    rx1 = min(pw, fx + fw + int(fw * 0.08))
    ry1 = min(ph, fy + fh + int(fh * 0.16))

    base_roi = plate_bgr[ry0:ry1, rx0:rx1].copy()
    rh, rw = base_roi.shape[:2]

    # Mouth search zone inside ROI — strictly above the chin outline (0.62..0.81 of face box)
    mx0 = (fx - rx0) + int(fw * 0.33)
    mx1 = (fx - rx0) + int(fw * 0.67)
    my0 = (fy - ry0) + int(fh * 0.62)
    my1 = min(rh - 6, (fy - ry0) + int(fh * 0.81))

    if mx1 - mx0 < 14 or my1 - my0 < 10:
        return None

    mouth_zone = base_roi[my0:my1, mx0:mx1]
    skin_bgr = _estimate_skin_bgr(base_roi)
    ink_bgr = _estimate_ink_bgr(base_roi)

    # Smooth perimeter feather mask so ROI updates NEVER create a visible rectangular edge
    perim_mask = np.ones((rh, rw), dtype=np.float32)
    pad = max(6, min(18, min(rh, rw) // 10))
    ramp = np.linspace(0.0, 1.0, pad, dtype=np.float32)
    perim_mask[:pad, :] *= ramp[:, None]
    perim_mask[-pad:, :] *= ramp[::-1, None]
    perim_mask[:, :pad] *= ramp[None, :]
    perim_mask[:, -pad:] *= ramp[None, ::-1]

    def _feather_to_base(cand: np.ndarray) -> np.ndarray:
        blended = (
            base_roi.astype(np.float32) * (1.0 - perim_mask[:, :, None])
            + cand.astype(np.float32) * perim_mask[:, :, None]
        )
        return np.clip(blended, 0, 255).astype(np.uint8)

    # Detect whether the drawn mouth is OPEN (dark/red cavity or teeth block) vs CLOSED (thin line)
    m_gray = cv2.cvtColor(mouth_zone, cv2.COLOR_BGR2GRAY)
    m_hsv = cv2.cvtColor(mouth_zone, cv2.COLOR_BGR2HSV)

    # Non-skin dark cavity or reddish tongue pixels inside central mouth search box
    cavity = (
        (m_gray < 90)
        | ((m_hsv[:, :, 0] > 160) & (m_hsv[:, :, 1] > 45) & (m_gray < 165))
        | ((m_hsv[:, :, 0] < 12) & (m_hsv[:, :, 1] > 75) & (m_gray < 155))
    ).astype(np.uint8)

    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    cavity_mass = cv2.morphologyEx(cavity, cv2.MORPH_OPEN, k_open)
    cavity_ratio = float(cavity_mass.mean())

    mzh, mzw = mouth_zone.shape[:2]

    if cavity_ratio >= 0.065:
        # --- CASE A: Panel mouth is DRAWN OPEN ---
        # Pure smooth 2D lip-pinch & jaw-lift mesh deformation (preserves 100% original line art, zero drawn bars!)
        ys, xs = np.where(cavity_mass > 0)
        mcx = mx0 + float(np.median(xs))
        mcy = my0 + float(np.median(ys))
        m_rx = clamp_val(float(np.percentile(xs, 90) - np.percentile(xs, 10)) * 0.72, 10.0, fw * 0.18)
        m_ry = clamp_val(float(np.percentile(ys, 90) - np.percentile(ys, 10)) * 0.78, 7.0, fh * 0.13)

        open_roi = base_roi.copy()
        wide_roi = _feather_to_base(
            _warp_vertical_pinch(
                base_roi, mcx, mcy, m_rx * 1.18, m_ry * 1.25, squeeze=-0.20, chin_shift=max(1.8, fh * 0.015)
            )
        )
        half_roi = _feather_to_base(
            _warp_vertical_pinch(
                base_roi, mcx, mcy, m_rx * 1.25, m_ry * 1.35, squeeze=0.45, chin_shift=-max(1.2, fh * 0.011)
            )
        )
        closed_pinched = _warp_vertical_pinch(
            base_roi, mcx, mcy, m_rx * 1.30, m_ry * 1.45, squeeze=0.82, chin_shift=-max(2.0, fh * 0.018)
        )
        slit_mask = np.zeros((rh, rw), dtype=np.float32)
        cv2.ellipse(
            slit_mask,
            (int(round(mcx)), int(round(mcy))),
            (max(3, int(round(m_rx * 0.65))), max(2, int(round(m_ry * 0.28)))),
            0.0, 0.0, 360.0, 1.0, -1,
        )
        slit_mask = cv2.GaussianBlur(slit_mask, (0, 0), sigmaX=max(2.0, m_rx * 0.20))
        local_skin = np.empty_like(closed_pinched)
        local_skin[:, :] = skin_bgr
        closed_soft = (
            closed_pinched.astype(np.float32) * (1.0 - slit_mask[:, :, None] * 0.65)
            + local_skin.astype(np.float32) * (slit_mask[:, :, None] * 0.65)
        )
        closed_roi = _feather_to_base(np.clip(closed_soft, 0, 255).astype(np.uint8))
        was_drawn_open = True

    else:
        # --- CASE B: Panel mouth is DRAWN CLOSED (thin line on skin) ---
        central = m_gray[int(mzh * 0.15):int(mzh * 0.85), int(mzw * 0.18):int(mzw * 0.82)]
        if central.size > 0:
            row_dark = (255.0 - central.astype(np.float32)).mean(axis=1)
            rel_y = int(np.argmax(row_dark)) + int(mzh * 0.15)
            col_dark = (255.0 - central.astype(np.float32)).mean(axis=0)
            rel_x = int(np.argmax(col_dark)) + int(mzw * 0.18)
        else:
            rel_x, rel_y = mzw // 2, mzh // 2

        mcx = float(mx0 + clamp_val(rel_x, mzw * 0.32, mzw * 0.68))
        mcy = float(my0 + clamp_val(rel_y, mzh * 0.25, mzh * 0.75))
        m_rx = clamp_val(fw * 0.075, 7.0, 28.0)
        m_ry = clamp_val(fh * 0.042, 4.0, 18.0)

        closed_roi = base_roi.copy()

        def _make_open_mouth(open_scale: float, jaw_px: float, show_teeth: bool) -> np.ndarray:
            canvas = _warp_vertical_pinch(
                base_roi, mcx, mcy, m_rx * 1.4, m_ry * 1.6, squeeze=-0.22 * open_scale, chin_shift=jaw_px
            )
            rx_px = max(4, int(round(m_rx * (0.78 + 0.14 * open_scale))))
            ry_px = max(2, int(round(m_ry * open_scale)))
            cx_i, cy_i = int(round(mcx)), int(round(mcy + jaw_px * 0.35))

            overlay = canvas.copy()
            cavity_bgr = (46, 40, 92)
            tongue_bgr = (78, 72, 148)
            cv2.ellipse(overlay, (cx_i, cy_i), (rx_px, ry_px), 0, 0, 360, cavity_bgr, -1, cv2.LINE_AA)
            if ry_px >= 5:
                cv2.ellipse(
                    overlay,
                    (cx_i, cy_i + max(1, ry_px // 3)),
                    (max(2, int(rx_px * 0.72)), max(2, int(ry_px * 0.52))),
                    0, 0, 180, tongue_bgr, -1, cv2.LINE_AA,
                )
            if show_teeth and ry_px >= 6:
                cv2.ellipse(
                    overlay,
                    (cx_i, cy_i - max(1, int(ry_px * 0.55))),
                    (max(2, int(rx_px * 0.76)), max(1, int(ry_px * 0.28))),
                    0, 0, 360, (232, 234, 240), -1, cv2.LINE_AA,
                )
            thick = max(1, int(round(fw / 135.0)))
            cv2.ellipse(overlay, (cx_i, cy_i), (rx_px, ry_px), 0, 0, 360, ink_bgr, thick, cv2.LINE_AA)
            return _feather_to_base(cv2.addWeighted(overlay, 0.90, canvas, 0.10, 0))

        half_roi = _make_open_mouth(0.46, max(1.0, fh * 0.009), show_teeth=False)
        open_roi = _make_open_mouth(0.82, max(1.8, fh * 0.015), show_teeth=True)
        wide_roi = _make_open_mouth(1.05, max(2.6, fh * 0.022), show_teeth=True)
        was_drawn_open = False

    # --- Precompute Natural Anime Eye-Blink Patch ---
    ex0 = max(0, (fx - rx0) + int(fw * 0.14))
    ex1 = min(rw, (fx - rx0) + int(fw * 0.86))
    ey0 = max(0, (fy - ry0) + int(fh * 0.30))
    ey1 = min(rh, (fy - ry0) + int(fh * 0.53))

    blink_roi: Optional[np.ndarray] = None
    eye_band: Optional[Tuple[int, int, int, int]] = None
    if (ex1 - ex0) > 28 and (ey1 - ey0) > 12:
        eband = base_roi[ey0:ey1, ex0:ex1].copy()
        eh, ew = eband.shape[:2]
        # Fold upper eyelid skin smoothly down to lower lash line (78% height)
        yy_e, xx_e = np.mgrid[0:eh, 0:ew].astype(np.float32)
        # Sample from upper brow/lid skin + draw closed lash curve
        blink_patch = np.empty_like(eband)
        blink_patch[:, :] = skin_bgr
        upper_strip = cv2.GaussianBlur(eband[:max(2, eh // 3), :], (0, 0), sigmaX=4.0)
        upper_stretched = cv2.resize(upper_strip, (ew, eh), interpolation=cv2.INTER_LINEAR)
        blink_patch = (0.55 * blink_patch.astype(np.float32) + 0.45 * upper_stretched.astype(np.float32)).astype(np.uint8)

        lash_y = int(eh * 0.74)
        lash_thick = max(2, int(round(fw / 95.0)))
        # Left & right closed eyelash arcs
        cv2.line(blink_patch, (int(ew * 0.08), lash_y), (int(ew * 0.38), lash_y + 1), ink_bgr, lash_thick, cv2.LINE_AA)
        cv2.line(blink_patch, (int(ew * 0.62), lash_y + 1), (int(ew * 0.92), lash_y), ink_bgr, lash_thick, cv2.LINE_AA)

        # Feather edges of eye band so blink blends invisibly into hair/nose
        feath = np.ones((eh, ew), dtype=np.float32)
        fy_r = max(2, eh // 4)
        fx_r = max(4, ew // 10)
        feath[:fy_r, :] *= np.linspace(0, 1, fy_r, dtype=np.float32)[:, None]
        feath[-fy_r:, :] *= np.linspace(1, 0, fy_r, dtype=np.float32)[:, None]
        feath[:, :fx_r] *= np.linspace(0, 1, fx_r, dtype=np.float32)[None, :]
        feath[:, -fx_r:] *= np.linspace(1, 0, fx_r, dtype=np.float32)[None, :]

        blink_roi = (
            eband.astype(np.float32) * (1.0 - feath[:, :, None] * 0.92)
            + blink_patch.astype(np.float32) * (feath[:, :, None] * 0.92)
        ).astype(np.uint8)
        eye_band = (ex0, ey0, ex1, ey1)

    return AnimeFaceRig(
        face_box=(fx, fy, fw, fh),
        roi_box=(rx0, ry0, rx1, ry1),
        base_roi=base_roi,
        closed_roi=closed_roi,
        half_roi=half_roi,
        open_roi=open_roi,
        wide_roi=wide_roi,
        blink_roi=blink_roi,
        eye_band=eye_band,
        was_drawn_open=was_drawn_open,
    )


def clamp_val(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def compose_animated_face_roi(
    rig: AnimeFaceRig,
    t: float,
    voice_amp: float,
    is_character_speaking: bool,
    blink_seed: float = 0.0,
) -> np.ndarray:
    """
    Produce the per-frame animated ROI `(rh, rw, 3)` combining:
    1) Audio-synced anime lip-sync viseme blending when `is_character_speaking=True`
    2) Periodic natural 4-frame anime eye blink (~every 3.2s)
    """
    if is_character_speaking:
        # Classic crisp anime viseme tiers with smooth cross-blend on transitions
        if voice_amp < 0.12:
            roi = rig.closed_roi.copy()
        elif voice_amp < 0.42:
            alpha = (voice_amp - 0.12) / 0.30
            roi = cv2.addWeighted(rig.closed_roi, 1.0 - alpha, rig.half_roi, alpha, 0)
        elif voice_amp < 0.78:
            alpha = (voice_amp - 0.42) / 0.36
            roi = cv2.addWeighted(rig.half_roi, 1.0 - alpha, rig.open_roi, alpha, 0)
        else:
            alpha = min(1.0, (voice_amp - 0.78) / 0.22)
            roi = cv2.addWeighted(rig.open_roi, 1.0 - alpha, rig.wide_roi, alpha, 0)
    else:
        # Character is listening (Narrator or Nano speaking): keep original expression
        # with subtle breathing lip tension if drawn open
        if rig.was_drawn_open:
            breath = 0.22 + 0.18 * math.sin(2.0 * math.pi * 0.65 * t)
            roi = cv2.addWeighted(rig.open_roi, 1.0 - breath, rig.half_roi, breath, 0)
        else:
            roi = rig.base_roi.copy()

    # Periodic natural anime eye blink (~every 3.25 seconds, 0.15s blink duration)
    if rig.blink_roi is not None and rig.eye_band is not None:
        cycle = (t + blink_seed) % 3.25
        if 1.15 <= cycle <= 1.31:
            # Triangle pulse 0 -> 1 -> 0 across 160ms
            mid = 1.23
            blink_w = max(0.0, 1.0 - abs(cycle - mid) / 0.08)
            ex0, ey0, ex1, ey1 = rig.eye_band
            cur_eye = roi[ey0:ey1, ex0:ex1]
            roi[ey0:ey1, ex0:ex1] = cv2.addWeighted(cur_eye, 1.0 - blink_w, rig.blink_roi, blink_w, 0)

    return roi

