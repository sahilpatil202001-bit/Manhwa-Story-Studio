"""
High-CTR YouTube Thumbnail Designer & Channel Banner Studio.
Automates visual contrast grading, face/action crop scoring (penalizing speech bubbles),
neon aura glows, dynamic speed lines, multi-panel split/hero layouts,
HarfBuzz/DirectWrite-shaped 3D Hindi & English typography (via FFmpeg libass or Pillow),
and YouTube 2560x1440 channel banner generation.
"""

from __future__ import annotations

import math
import random
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat
from manhwa_studio.logging_config import get_logger
from manhwa_studio.schemas import SceneManifest
from manhwa_studio.studio_pro.series_manager import SeriesProfile

logger = get_logger("manhwa_studio.pro.thumbnail")


COLOR_THEMES: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    "crimson_fire": {
        "primary": (255, 45, 30),
        "secondary": (255, 195, 0),
        "glow": (255, 70, 20),
        "badge_bg": (210, 15, 30),
        "badge_border": (255, 220, 60),
        "hook_line1": (255, 230, 30),
        "hook_line2": (255, 255, 255),
        "accent": (255, 90, 0),
    },
    "electric_blue": {
        "primary": (0, 215, 255),
        "secondary": (255, 225, 0),
        "glow": (0, 170, 255),
        "badge_bg": (10, 85, 210),
        "badge_border": (0, 240, 255),
        "hook_line1": (255, 230, 0),
        "hook_line2": (185, 245, 255),
        "accent": (0, 230, 255),
    },
    "purple_demon": {
        "primary": (195, 50, 255),
        "secondary": (255, 215, 0),
        "glow": (170, 30, 255),
        "badge_bg": (125, 15, 195),
        "badge_border": (235, 140, 255),
        "hook_line1": (255, 225, 40),
        "hook_line2": (250, 220, 255),
        "accent": (215, 80, 255),
    },
    "gold_imperial": {
        "primary": (255, 200, 20),
        "secondary": (255, 60, 30),
        "glow": (255, 175, 0),
        "badge_bg": (185, 25, 25),
        "badge_border": (255, 225, 70),
        "hook_line1": (255, 230, 50),
        "hook_line2": (255, 255, 255),
        "accent": (255, 215, 0),
    },
    "emerald_poison": {
        "primary": (20, 245, 135),
        "secondary": (255, 230, 0),
        "glow": (0, 210, 110),
        "badge_bg": (10, 140, 75),
        "badge_border": (90, 255, 175),
        "hook_line1": (255, 235, 40),
        "hook_line2": (220, 255, 235),
        "accent": (40, 255, 150),
    },
}


def score_artwork_crop(crop: Image.Image) -> float:
    """
    Score a cropped region for YouTube thumbnail appeal:
    - Rewards rich colors, character skin/face tones, and crisp illustration edges
    - Heavily penalizes white comic speech bubbles, dark empty title cards, and solid backgrounds.
    """
    small = crop.convert("RGB").resize((160, 90), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32)

    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    val = max_c
    safe_max = np.where(max_c > 1e-3, max_c, 1.0)
    sat = np.where(max_c > 1e-3, ((max_c - min_c) / safe_max) * 255.0, 0.0)

    # 1. Detect white/light-grey speech bubbles (high brightness, low saturation)
    white_bubble_ratio = float(np.mean((val > 205) & (sat < 38)))
    # 2. Detect pure black / empty dark void
    dark_void_ratio = float(np.mean(val < 28))
    # 3. Detect uniform flat background (where >55% of pixels have very low local variance)
    gray = 0.299 * r + 0.587 * g + 0.114 * b
    gy, gx = np.gradient(gray)
    edge_mag = np.hypot(gx, gy)
    flat_ratio = float(np.mean(edge_mag < 3.5))

    if white_bubble_ratio > 0.22 or dark_void_ratio > 0.62 or flat_ratio > 0.72:
        return -999.0

    # 4. Detect vibrant mid-tones & character skin/face tones
    vibrant_ratio = float(np.mean((sat > 65) & (val > 45) & (val < 235)))
    skin_mask = (r > 95) & (g > 55) & (b > 40) & (r > g) & (g > b) & ((r - b) > 22) & (sat > 25) & (sat < 170)
    skin_ratio = float(np.mean(skin_mask))

    mean_sat = float(np.mean(sat))
    mean_edge = float(np.mean(edge_mag))
    contrast_std = float(np.std(gray))

    score = (
        (mean_sat * 1.35)
        + (mean_edge * 2.4)
        + (contrast_std * 1.1)
        + (vibrant_ratio * 95.0)
        + (skin_ratio * 110.0)
        - (white_bubble_ratio * 340.0)
        - (dark_void_ratio * 150.0)
        - (flat_ratio * 120.0)
    )
    return score


def _rgb_to_ass_bgr(rgb: Tuple[int, int, int], alpha: int = 0) -> str:
    """Convert (R, G, B) and optional alpha (0=opaque, 255=transparent) to ASS &HAABBGGRR&."""
    r, g, b = rgb
    if alpha > 0:
        return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}&"
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def burn_harfbuzz_hindi_hook(
    img: Image.Image,
    hook_lines: List[str],
    line1_color: Tuple[int, int, int],
    line2_color: Tuple[int, int, int],
    glow_color: Tuple[int, int, int],
) -> Image.Image:
    """
    Render complex Devanagari Hindi hook text using FFmpeg's libass (HarfBuzz + DirectWrite),
    guaranteeing 100% accurate Hindi matras (`ि`, `ी`, half-consonants like `फ्त`, `क्ट`)
    plus a soft neon outer glow, thick black stroke, and 3D drop shadow.
    Automatically adapts font size and bottom-margin placement for both 16:9 horizontal
    thumbnails (1280x720) and 9:16 vertical Shorts/Reels covers (1080x1920).
    """
    from manhwa_studio.studio_pro.audio_director import AudioDirector

    ffmpeg_bin = AudioDirector._resolve_media_tool("ffmpeg")
    if not hook_lines:
        return img

    w, h = img.size
    is_vertical = h > w
    scale = (w / 1080.0) if is_vertical else (w / 1280.0)
    font_sz_1 = int((76 if len(hook_lines) == 1 else 68) * scale) if is_vertical else int((68 if len(hook_lines) == 1 else 58) * scale)
    font_sz_2 = int(72 * scale) if is_vertical else int(62 * scale)
    hx = (w // 2) if is_vertical else int(46 * scale)
    align_tag = r"\an2" if is_vertical else r"\an1"

    # For 9:16 Shorts/Reels, place hook ~280px above bottom so YT Shorts channel handle/title overlay doesn't cover it
    bottom_pad = int(280 * scale) if is_vertical else int(26 * scale)
    line_gap = int(86 * scale) if is_vertical else int(76 * scale)

    if len(hook_lines) == 1:
        pos_list = [(hx, h - bottom_pad, hook_lines[0], font_sz_1, line1_color)]
    else:
        pos_list = [
            (hx, h - bottom_pad - line_gap, hook_lines[0], font_sz_1, line1_color),
            (hx, h - bottom_pad, hook_lines[1], font_sz_2, line2_color),
        ]

    ass_glow = _rgb_to_ass_bgr(glow_color)
    events: List[str] = []
    for px, py, txt, fsz, col_rgb in pos_list:
        safe_txt = txt.replace("\\", "").replace("{", "").replace("}", "")
        ass_fill = _rgb_to_ass_bgr(col_rgb)
        outline_w = max(5, int(6 * scale))
        glow_w = max(8, int(10 * scale))
        shadow_d = max(4, int(5 * scale))

        # Layer 0: Soft Outer Neon Aura Glow
        events.append(
            f"Dialogue: 0,0:00:00.00,0:00:05.00,HindiHook,,0,0,0,,"
            f"{{{align_tag}\\pos({px},{py})\\fs{fsz}\\1c{ass_glow}\\3c{ass_glow}\\bord{glow_w}\\shad0\\blur6\\3a&H55&}}{safe_txt}"
        )
        # Layer 1: Crisp 3D Extruded Shadow + Solid Black Outline + Vibrant Fill
        events.append(
            f"Dialogue: 1,0:00:00.00,0:00:05.00,HindiHook,,0,0,0,,"
            f"{{{align_tag}\\pos({px},{py})\\fs{fsz}\\1c{ass_fill}\\3c&H00000000&\\4c&H00000000&\\bord{outline_w}\\shad{shadow_d}}}{safe_txt}"
        )

    ass_content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: HindiHook,Nirmala UI,{font_sz_1},&H0000E6FF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,6,5,1,20,20,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(events) + "\n"

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            in_png = tmp_path / "in.png"
            out_png = tmp_path / "out.png"
            ass_file = tmp_path / "hook.ass"

            img.save(in_png, "PNG")
            ass_file.write_text(ass_content, encoding="utf-8-sig")

            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "in.png",
                "-vf",
                "ass=hook.ass",
                "-frames:v",
                "1",
                "out.png",
            ]
            res = subprocess.run(cmd, cwd=str(tmp_path), capture_output=True, text=True, timeout=12)
            if res.returncode == 0 and out_png.exists():
                with Image.open(out_png) as rendered:
                    return rendered.convert("RGB").copy()
            else:
                logger.warning(f"FFmpeg ASS Hindi shaping fallback: {res.stderr}")
    except Exception as exc:
        logger.warning(f"FFmpeg ASS Hindi shaping error: {exc}")

    return img


def draw_glowing_3d_text(
    base_img: Image.Image,
    pos: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill_color: Tuple[int, int, int] = (255, 230, 30),
    outline_color: Tuple[int, int, int] = (0, 0, 0),
    outline_width: int = 6,
    shadow_offset: Tuple[int, int] = (6, 7),
    glow_color: Optional[Tuple[int, int, int]] = None,
    glow_radius: int = 12,
) -> None:
    """Render ultra-crisp 3D anime/esports text with outer neon glow, extruded drop shadow, and thick stroke."""
    x, y = pos

    if glow_color:
        glow_layer = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
        g_draw = ImageDraw.Draw(glow_layer)
        for ox in range(-outline_width, outline_width + 1, 2):
            for oy in range(-outline_width, outline_width + 1, 2):
                g_draw.text((x + ox, y + oy), text, font=font, fill=(*glow_color, 175))
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(glow_radius))
        base_rgba = base_img.convert("RGBA")
        composited = Image.alpha_composite(base_rgba, glow_layer)
        base_img.paste(composited.convert("RGB"))

    draw = ImageDraw.Draw(base_img)
    sx, sy = shadow_offset

    steps = max(abs(sx), abs(sy), 1)
    for step in range(steps, 0, -1):
        dx = int(round((sx * step) / steps))
        dy = int(round((sy * step) / steps))
        draw.text(
            (x + dx, y + dy),
            text,
            font=font,
            fill=(0, 0, 0),
            stroke_width=outline_width,
            stroke_fill=(0, 0, 0),
        )

    draw.text(
        (x, y),
        text,
        font=font,
        fill=fill_color,
        stroke_width=outline_width,
        stroke_fill=outline_color,
    )


def add_sparks_and_action_lines(
    img: Image.Image,
    accent_color: Tuple[int, int, int] = (255, 80, 20),
    seed: int = 42,
) -> Image.Image:
    """Overlay subtle cinematic anime rim-sparks, glowing embers, and corner speed lines."""
    rng = random.Random(seed)
    w, h = img.size
    fx = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(fx)

    cx, cy = int(w * 0.65), int(h * 0.42)
    for angle_deg in range(0, 360, 7):
        if rng.random() < 0.45:
            continue
        rad = math.radians(angle_deg + rng.uniform(-2.0, 2.0))
        r_inner = rng.randint(int(h * 0.38), int(h * 0.60))
        r_outer = int(w * 0.95)
        x1 = cx + int(math.cos(rad) * r_inner)
        y1 = cy + int(math.sin(rad) * r_inner)
        x2 = cx + int(math.cos(rad) * r_outer)
        y2 = cy + int(math.sin(rad) * r_outer)
        alpha = rng.randint(18, 52)
        width = rng.choice([1, 2, 2, 3])
        draw.line([(x1, y1), (x2, y2)], fill=(*accent_color, alpha), width=width)

    glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(glow_layer)
    for _ in range(36):
        px = rng.randint(30, w - 30)
        py = rng.randint(int(h * 0.15), h - 30)
        radius = rng.randint(2, 6)
        alpha = rng.randint(90, 210)
        g_draw.ellipse(
            [px - radius * 2, py - radius * 2, px + radius * 2, py + radius * 2],
            fill=(*accent_color, alpha // 2),
        )
        draw.ellipse(
            [px - radius, py - radius, px + radius, py + radius],
            fill=(255, 250, 220, alpha),
        )

    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(6))
    base_rgba = img.convert("RGBA")
    base_rgba = Image.alpha_composite(base_rgba, glow_layer)
    base_rgba = Image.alpha_composite(base_rgba, fx)
    return base_rgba.convert("RGB")


class ThumbnailDesigner:
    """Generates viral, high-contrast, bold-typography YouTube thumbnails and channel banners."""

    def __init__(self, profile: SeriesProfile, target_size: Tuple[int, int] = (1280, 720)):
        self.profile = profile
        self.target_size = target_size

    def _auto_pick_theme_name(self) -> str:
        name_low = (self.profile.series_name or "").lower()
        genre_low = (self.profile.genre or "").lower()
        if "eleceed" in name_low or "nano" in name_low or "gacha" in name_low or "system" in genre_low:
            return "electric_blue"
        if "mount hua" in name_low or "myst" in name_low or "demon" in name_low:
            return "purple_demon"
        if "estate" in name_low or "ultimate" in name_low or "dragon" in name_low:
            return "gold_imperial"
        return "crimson_fire"

    def _best_window_score_for_panel(self, panel_path: Path) -> float:
        """Evaluate the best 16:9 crop inside a tall webtoon panel so we pick panels with real faces/action."""
        try:
            with Image.open(panel_path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                if w < 180 or h < 180:
                    return -999.0
                win_h = min(h, max(120, int(w * 0.5625)))
                step = max(40, (h - win_h) // 6) if h > win_h else max(1, h)
                best = -999.0
                for top in range(0, max(1, h - win_h + 1), step):
                    sc = score_artwork_crop(rgb.crop((0, top, w, top + win_h)))
                    if sc > best:
                        best = sc
                return best
        except Exception:
            return -999.0

    def select_top_thumbnail_panels(
        self,
        artwork_dir: Path,
        manifest: Optional[SceneManifest] = None,
        count: int = 3,
        preferred_scene_id: Optional[str] = None,
        preferred_panel: Optional[Union[str, Path]] = None,
    ) -> List[Path]:
        """Select the top N most dramatic, speech-bubble-free character/action panels in a chapter."""
        chosen: List[Path] = []

        if preferred_panel or preferred_scene_id:
            try:
                primary = self.select_best_thumbnail_panel(
                    artwork_dir=artwork_dir,
                    manifest=manifest,
                    preferred_scene_id=preferred_scene_id,
                    preferred_panel=preferred_panel,
                )
                chosen.append(primary)
            except Exception:
                pass

        exts = {".webp", ".jpg", ".jpeg", ".png"}
        candidates = (
            sorted([p for p in artwork_dir.iterdir() if p.is_file() and p.suffix.lower() in exts])
            if artwork_dir.exists()
            else []
        )

        # Build dramatic text bonus lookup from manifest
        scene_bonus_by_file: Dict[str, float] = {}
        if manifest and manifest.scenes:
            keywords = [
                "पकड़", "गला", "चेओन मा", "डेमन", "demon", "शैतान", "वार", "खून",
                "कत्ल", "मौत", "रहस्य", "अवतार", "सच", "ताकत", "आंखें", "तलवार",
                "power", "attack", "system", "master",
            ]
            for s in manifest.scenes:
                if not s.image_file:
                    continue
                b = 0.0
                txt = f"{s.narration_text or ''} {s.subtitle_text or ''}".lower()
                for kw in keywords:
                    if kw in txt:
                        b += 5.0
                if s.scene_purpose in ("climax", "revelation", "action", "reveal", "hook"):
                    b += 10.0
                scene_bonus_by_file[s.image_file] = max(scene_bonus_by_file.get(s.image_file, 0.0), b)

        scored: List[Tuple[float, int, Path]] = []
        for idx, p_file in enumerate(candidates):
            if p_file in chosen:
                continue
            art_sc = self._best_window_score_for_panel(p_file)
            if art_sc < -200:
                continue
            total_sc = art_sc + scene_bonus_by_file.get(p_file.name, 0.0)
            scored.append((total_sc, idx, p_file))

        scored.sort(key=lambda x: x[0], reverse=True)

        chosen_indices: List[int] = []
        for _, idx, p_path in scored:
            if len(chosen) >= count:
                break
            if all(abs(idx - ci) >= 3 for ci in chosen_indices):
                chosen.append(p_path)
                chosen_indices.append(idx)

        for _, idx, p_path in scored:
            if len(chosen) >= count:
                break
            if p_path not in chosen:
                chosen.append(p_path)

        if not chosen and candidates:
            chosen = candidates[:count]

        return chosen

    def select_best_thumbnail_panel(
        self,
        artwork_dir: Path,
        manifest: Optional[SceneManifest] = None,
        preferred_scene_id: Optional[str] = None,
        preferred_panel: Optional[Union[str, Path]] = None,
    ) -> Path:
        """
        Intelligently select the key dramatic scene panel for thumbnail generation,
        or use a user-specified scene or panel.
        """
        if preferred_panel:
            p_val = Path(preferred_panel)
            candidates = [
                p_val,
                artwork_dir / p_val.name,
                artwork_dir / f"{p_val.name}.webp",
                artwork_dir / f"{p_val.name}.jpg",
                artwork_dir / f"{p_val.name}.png",
            ]
            for cand in candidates:
                if cand.exists() and cand.is_file():
                    logger.info(f"Using user-specified thumbnail panel: {cand.name}")
                    return cand

        if preferred_scene_id and manifest:
            clean_id = str(preferred_scene_id).strip().lower()
            target_ids = {clean_id}
            if clean_id.isdigit():
                num = int(clean_id)
                target_ids.update({f"scene_{num:03d}", f"scene_{num:02d}", f"scene_{num}"})
            elif clean_id.startswith("scene_"):
                num_part = clean_id.replace("scene_", "")
                if num_part.isdigit():
                    num = int(num_part)
                    target_ids.update({f"scene_{num:03d}", f"scene_{num:02d}", f"scene_{num}"})

            for s in manifest.scenes:
                if s.scene_id in target_ids and s.image_file:
                    c = artwork_dir / s.image_file
                    if c.exists():
                        logger.info(f"Using user-specified scene '{s.scene_id}' panel: {c.name}")
                        return c

        top_list = self.select_top_thumbnail_panels(artwork_dir, manifest=manifest, count=1)
        if top_list:
            logger.info(f"Auto-selected cleanest high-impact panel for thumbnail: {top_list[0].name}")
            return top_list[0]

        raise FileNotFoundError(f"No artwork images found in {artwork_dir}")

    def enhance_image(self, img: Image.Image) -> Image.Image:
        """Apply vibrant anime grading: contrast, saturation, and sharp details."""
        img = ImageEnhance.Color(img).enhance(1.32)
        img = ImageEnhance.Contrast(img).enhance(1.24)
        img = ImageEnhance.Sharpness(img).enhance(1.28)
        return img

    def smart_crop_to_box(self, raw_img: Image.Image, box_w: int, box_h: int) -> Image.Image:
        """Find the highest-detail, speech-bubble-free window when cropping tall webtoon strips."""
        img_rgb = raw_img.convert("RGB")
        w, h = img_rgb.size
        target_aspect = box_w / max(1, box_h)
        current_aspect = w / max(1, h)

        if current_aspect > target_aspect:
            new_w = max(1, int(h * target_aspect))
            best_score = -1e9
            best_crop = None
            step = max(16, (w - new_w) // 8) if w > new_w else 1
            for left in range(0, max(1, w - new_w + 1), step):
                cand = img_rgb.crop((left, 0, left + new_w, h))
                sc = score_artwork_crop(cand)
                if sc > best_score:
                    best_score = sc
                    best_crop = cand
            cropped = best_crop or img_rgb.crop(((w - new_w) // 2, 0, (w + new_w) // 2, h))
        else:
            new_h = max(1, int(w / target_aspect))
            best_score = -1e9
            best_crop = None
            step = max(20, (h - new_h) // 10) if h > new_h else 1
            for top in range(0, max(1, h - new_h + 1), step):
                cand = img_rgb.crop((0, top, w, top + new_h))
                sc = score_artwork_crop(cand)
                if sc > best_score:
                    best_score = sc
                    best_crop = cand
            cropped = best_crop or img_rgb.crop((0, 0, w, min(h, new_h)))

        return cropped.resize((box_w, box_h), Image.Resampling.LANCZOS)

    def add_vignette_and_dark_gradient(
        self,
        img: Image.Image,
        accent_color: Tuple[int, int, int] = (255, 50, 20),
    ) -> Image.Image:
        """Add cinematic dark bottom gradient, left vignette, and subtle colored rim glow."""
        w, h = img.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        start_y = int(h * 0.48)
        for y in range(start_y, h):
            ratio = max(0.0, min(1.0, (y - start_y) / max(1, h - start_y)))
            alpha = int(244 * (ratio ** 1.15))
            draw.line([(0, y), (w, y)], fill=(4, 6, 14, alpha))

        for y in range(0, int(h * 0.34)):
            ry = 1.0 - (y / (h * 0.34))
            alpha = int(145 * (ry ** 1.4))
            draw.line([(0, y), (int(w * 0.65), y)], fill=(4, 6, 14, alpha))

        for y in range(h - 24, h):
            ratio = (y - (h - 24)) / 24.0
            alpha = int(85 * ratio)
            draw.line([(0, y), (w, y)], fill=(*accent_color, alpha))

        base_rgba = img.convert("RGBA")
        combined = Image.alpha_composite(base_rgba, overlay)
        return combined.convert("RGB")

    def _get_font(self, size: int, is_hindi: bool = False, bold: bool = True, impact: bool = False) -> ImageFont.FreeTypeFont:
        """Load high-impact TrueType font supporting English Impact/Arial or Devanagari Nirmala/Mangal."""
        if is_hindi:
            hindi_candidates = [
                ("C:\\Windows\\Fonts\\Nirmala.ttc", 0),
                ("C:\\Windows\\Fonts\\mangalb.ttf", 0),
                ("C:\\Windows\\Fonts\\mangal.ttf", 0),
            ]
            for fn, idx in hindi_candidates:
                try:
                    return ImageFont.truetype(fn, size, index=idx)
                except Exception:
                    continue

        if impact:
            for fn in ("C:\\Windows\\Fonts\\impact.ttf", "impact.ttf", "C:\\Windows\\Fonts\\arialbd.ttf"):
                try:
                    return ImageFont.truetype(fn, size)
                except Exception:
                    continue

        latin_fonts = [
            "C:\\Windows\\Fonts\\arialbd.ttf" if bold else "C:\\Windows\\Fonts\\arial.ttf",
            "C:\\Windows\\Fonts\\segoeuib.ttf",
            "C:\\Windows\\Fonts\\impact.ttf",
            "arialbd.ttf" if bold else "arial.ttf",
        ]
        for fn in latin_fonts:
            try:
                return ImageFont.truetype(fn, size)
            except Exception:
                continue
        return ImageFont.load_default()

    def _split_hook_lines(self, text: str, max_words_total: int = 8) -> List[str]:
        """Split a Hindi/Hinglish hook into 1 or 2 punchy, high-impact lines."""
        clean = " ".join((text or "").replace("\n", " ").split()).strip()
        if not clean:
            return ["असली शैतानी ताकत", "जाग उठी!"]

        words = clean.split(" ")
        if len(words) > max_words_total:
            words = words[:max_words_total]
            if not words[-1].endswith(("!", "?", "|", "।")):
                words[-1] = words[-1].rstrip(".,;:") + "!"

        if len(words) <= 3:
            return [" ".join(words)]

        mid = (len(words) + 1) // 2
        line1 = " ".join(words[:mid])
        line2 = " ".join(words[mid:])
        return [line1, line2]

    def _compose_layout_canvas(
        self,
        panels: List[Path],
        layout_style: str,
        theme: Dict[str, Tuple[int, int, int]],
    ) -> Image.Image:
        """Build the 16:9 artwork canvas according to the requested viral layout style."""
        tw, th = self.target_size
        primary_path = panels[0]

        if layout_style == "split_vs" and len(panels) >= 2:
            canvas = Image.new("RGB", (tw, th), (8, 10, 16))
            if th > tw:
                # 9:16 Vertical Shorts Split VS: Top vs Bottom diagonal slash!
                half_h = th // 2 + 80
                with Image.open(panels[0]) as im1:
                    top_img = self.enhance_image(self.smart_crop_to_box(im1, tw, half_h))
                with Image.open(panels[1]) as im2:
                    bot_img = self.enhance_image(self.smart_crop_to_box(im2, tw, half_h))

                canvas.paste(top_img, (0, 0))
                mask = Image.new("L", (tw, half_h), 0)
                m_draw = ImageDraw.Draw(mask)
                slant = 110
                m_draw.polygon([(0, slant), (tw, 0), (tw, half_h), (0, half_h)], fill=255)
                mask = mask.filter(ImageFilter.GaussianBlur(2))
                canvas.paste(bot_img, (0, th - half_h), mask)

                y_left = (th - half_h) + slant
                y_right = th - half_h
                glow_slash = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
                gs_draw = ImageDraw.Draw(glow_slash)
                gs_draw.line([(0, y_left), (tw, y_right)], fill=(*theme["primary"], 230), width=18)
                glow_slash = glow_slash.filter(ImageFilter.GaussianBlur(10))
                canvas = Image.alpha_composite(canvas.convert("RGBA"), glow_slash).convert("RGB")
                ImageDraw.Draw(canvas).line([(0, y_left), (tw, y_right)], fill=(255, 255, 255), width=5)
                return canvas

            half_w = tw // 2 + 70
            with Image.open(panels[0]) as im1:
                left_img = self.enhance_image(self.smart_crop_to_box(im1, half_w, th))
            with Image.open(panels[1]) as im2:
                right_img = self.enhance_image(self.smart_crop_to_box(im2, half_w, th))

            canvas.paste(left_img, (0, 0))

            mask = Image.new("L", (half_w, th), 0)
            m_draw = ImageDraw.Draw(mask)
            slant = 110
            m_draw.polygon([(slant, 0), (half_w, 0), (half_w, th), (0, th)], fill=255)
            mask = mask.filter(ImageFilter.GaussianBlur(2))
            canvas.paste(right_img, (tw - half_w, 0), mask)

            slash_xTop = (tw - half_w) + slant
            slash_xBot = tw - half_w
            glow_slash = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
            gs_draw = ImageDraw.Draw(glow_slash)
            gs_draw.line([(slash_xTop, 0), (slash_xBot, th)], fill=(*theme["primary"], 230), width=18)
            glow_slash = glow_slash.filter(ImageFilter.GaussianBlur(10))
            canvas = Image.alpha_composite(canvas.convert("RGBA"), glow_slash).convert("RGB")

            c_draw = ImageDraw.Draw(canvas)
            c_draw.line([(slash_xTop, 0), (slash_xBot, th)], fill=(255, 255, 255), width=5)
            return canvas

        if layout_style == "recap_grid" and len(panels) >= 3:
            canvas = Image.new("RGB", (tw, th), (10, 12, 18))
            left_w = int(tw * 0.36)
            tile_h = th // 2

            for idx, p_side in enumerate(panels[1:3]):
                with Image.open(p_side) as s_im:
                    tile = self.enhance_image(self.smart_crop_to_box(s_im, left_w, tile_h))
                    tile = ImageEnhance.Brightness(tile).enhance(0.84)
                    canvas.paste(tile, (0, idx * tile_h))

            right_w = tw - left_w + 50
            with Image.open(primary_path) as h_im:
                hero = self.enhance_image(self.smart_crop_to_box(h_im, right_w, th))

            mask = Image.new("L", (right_w, th), 0)
            m_draw = ImageDraw.Draw(mask)
            m_draw.polygon([(70, 0), (right_w, 0), (right_w, th), (0, th)], fill=255)
            canvas.paste(hero, (tw - right_w, 0), mask)

            c_draw = ImageDraw.Draw(canvas)
            c_draw.line([(0, tile_h), (left_w, tile_h)], fill=theme["primary"], width=4)
            c_draw.line([(tw - right_w + 70, 0), (tw - right_w, th)], fill=(255, 225, 60), width=5)
            return canvas

        with Image.open(primary_path) as raw_img:
            canvas = self.enhance_image(self.smart_crop_to_box(raw_img, tw, th))

        if len(panels) >= 2 and layout_style == "viral_card":
            card_w, card_h = int(tw * 0.27), int(th * 0.56)
            card_x, card_y = tw - card_w - 38, int(th * 0.10)
            with Image.open(panels[1]) as sec_im:
                card_img = self.enhance_image(self.smart_crop_to_box(sec_im, card_w, card_h))

            glow_pad = 16
            glow = Image.new("RGBA", (card_w + glow_pad * 2, card_h + glow_pad * 2), (0, 0, 0, 0))
            g_draw = ImageDraw.Draw(glow)
            g_draw.rounded_rectangle(
                [glow_pad - 4, glow_pad - 4, card_w + glow_pad + 4, card_h + glow_pad + 4],
                radius=14,
                fill=(*theme["primary"], 190),
            )
            glow = glow.filter(ImageFilter.GaussianBlur(12))
            canvas.paste(glow, (card_x - glow_pad, card_y - glow_pad), glow)

            c_draw = ImageDraw.Draw(card_img)
            c_draw.rectangle([0, 0, card_w - 1, card_h - 1], outline=(255, 255, 255), width=4)
            c_draw.rectangle([4, 4, card_w - 5, card_h - 5], outline=theme["primary"], width=3)
            canvas.paste(card_img, (card_x, card_y))

        return canvas

    def generate_pro_thumbnail(
        self,
        artwork_dir: Path,
        manifest: Optional[SceneManifest] = None,
        output_file: Path = Path("pro_thumbnail.jpg"),
        hindi_hook: Optional[str] = None,
        custom_panel: Optional[Union[Path, str]] = None,
        custom_scene_id: Optional[str] = None,
        include_caption: bool = True,
        style_preset: str = "viral_hero",
        color_theme: str = "auto",
        badge_override: Optional[str] = None,
        series_title_override: Optional[str] = None,
        second_panel: Optional[Union[Path, str]] = None,
    ) -> Path:
        """
        Build an ultra-engaging, high-CTR YouTube thumbnail matching top Hindi Manhwa recap channels:
        - Dynamic single-hero, split-VS, or multi-panel recap grid layout
        - Speech-bubble-free character/action crop scoring
        - Top-left chapter/full-movie badge (avoids bottom-right YouTube timestamp collision!)
        - HarfBuzz-shaped 3D Hindi/Hinglish hook text with yellow/white contrast & neon glow
        """
        theme_key = self._auto_pick_theme_name() if (not color_theme or color_theme == "auto") else color_theme
        theme = COLOR_THEMES.get(theme_key, COLOR_THEMES["crimson_fire"])

        panels = self.select_top_thumbnail_panels(
            artwork_dir=artwork_dir,
            manifest=manifest,
            count=3,
            preferred_scene_id=custom_scene_id,
            preferred_panel=custom_panel,
        )
        if not panels:
            raise FileNotFoundError(f"No valid panels found in {artwork_dir}")

        if second_panel:
            sp_candidates = [
                Path(second_panel),
                artwork_dir / Path(second_panel).name,
                artwork_dir / f"{Path(second_panel).name}.webp",
                artwork_dir / f"{Path(second_panel).name}.jpg",
            ]
            for sp in sp_candidates:
                if sp.exists() and sp.is_file():
                    if len(panels) >= 2:
                        panels[1] = sp
                    else:
                        panels.append(sp)
                    break

        logger.info(
            f"Generating Pro YouTube Thumbnail: style={style_preset}, theme={theme_key}, "
            f"primary={panels[0].name}, include_caption={include_caption}"
        )

        # 1. Compose 16:9 Multi-Panel or Hero Canvas
        final_img = self._compose_layout_canvas(panels, layout_style=style_preset, theme=theme)

        # 2. Add Anime Sparks & Action Speed Lines
        final_img = add_sparks_and_action_lines(final_img, accent_color=theme["accent"], seed=hash(panels[0].name))

        # 3. Add Viral Badges, Series Logo & HarfBuzz-Shaped 3D Hindi Hook Overlay
        if include_caption:
            final_img = self.add_vignette_and_dark_gradient(final_img, accent_color=theme["primary"])
            draw = ImageDraw.Draw(final_img)
            tw, th = self.target_size
            scale = tw / 1280.0

            # A. Top-Left Glowing Pill Badge
            ch_num = manifest.chapter if manifest else 1
            badge_text = (badge_override or f"CH {ch_num} • FULL HINDI").strip().upper()
            badge_font = self._get_font(int(31 * scale), bold=True, impact=True)
            bx, by = int(42 * scale), int(38 * scale)
            bbox = draw.textbbox((bx, by), badge_text, font=badge_font)
            pad_x, pad_y = int(18 * scale), int(10 * scale)

            b_rect = [bbox[0] - pad_x, bbox[1] - pad_y, bbox[2] + pad_x, bbox[3] + pad_y]
            draw.rounded_rectangle(
                [b_rect[0] - 3, b_rect[1] - 3, b_rect[2] + 3, b_rect[3] + 3],
                radius=int(12 * scale),
                fill=theme["badge_border"],
            )
            draw.rounded_rectangle(
                b_rect,
                radius=int(10 * scale),
                fill=theme["badge_bg"],
                outline=(255, 255, 255),
                width=max(2, int(2 * scale)),
            )
            draw.text((bx, by), badge_text, font=badge_font, fill=(255, 255, 255))

            # B. Series Brand Title Watermark
            s_title = (series_title_override if series_title_override is not None else self.profile.series_name).strip().upper()
            if s_title:
                if len(s_title) > 28:
                    # Keep clean whole words instead of mid-word truncation
                    words = s_title.split()
                    short_words = []
                    for w_tok in words:
                        if len(" ".join(short_words + [w_tok])) <= 26:
                            short_words.append(w_tok)
                        else:
                            break
                    s_title = " ".join(short_words) if short_words else s_title[:25]
                series_font = self._get_font(int(40 * scale), bold=True, impact=True)
                draw_glowing_3d_text(
                    final_img,
                    pos=(bx, b_rect[3] + int(12 * scale)),
                    text=s_title,
                    font=series_font,
                    fill_color=(255, 255, 255),
                    outline_color=(0, 0, 0),
                    outline_width=max(3, int(4 * scale)),
                    shadow_offset=(int(4 * scale), int(4 * scale)),
                    glow_color=theme["glow"],
                    glow_radius=int(8 * scale),
                )

            # C. Bottom Viral Hindi/Hinglish Hook via HarfBuzz/libass (100% accurate Devanagari matras!)
            raw_hook = (hindi_hook or "").strip()
            if not raw_hook:
                if manifest and manifest.scenes:
                    raw_hook = "सबको बिना रहम खत्म कर दिया!"
                    for sc in manifest.scenes:
                        if sc.scene_purpose in ("hook", "climax", "reveal") and sc.narration_text:
                            raw_hook = sc.narration_text
                            break
                else:
                    raw_hook = "असली शैतानी ताकत जाग उठी!"

            hook_lines = self._split_hook_lines(raw_hook, max_words_total=7)
            final_img = burn_harfbuzz_hindi_hook(
                final_img,
                hook_lines=hook_lines,
                line1_color=theme["hook_line1"],
                line2_color=theme["hook_line2"],
                glow_color=theme["glow"],
            )

            # D. Sleek Dual-Layer Outer Neon Frame
            draw = ImageDraw.Draw(final_img)
            b_w = max(3, int(4 * scale))
            draw.rectangle([0, 0, tw - 1, th - 1], outline=theme["primary"], width=b_w)
            draw.rectangle([b_w, b_w, tw - 1 - b_w, th - 1 - b_w], outline=(255, 225, 60), width=max(1, int(2 * scale)))

        output_file.parent.mkdir(parents=True, exist_ok=True)
        final_img.save(output_file, quality=95)
        logger.info(f"Successfully saved high-CTR thumbnail at: {output_file}")
        return output_file


def generate_youtube_channel_banner(
    root_dir: Path,
    output_file: Optional[Path] = None,
    channel_title: str = "MANHWA STORY STUDIO",
    subtitle_badge: str = "HINDI • FULL MANHWA MOVIES & RECAPS",
    tagline: str = "OVERPOWERED MC • MURIM • SYSTEM • DARK FANTASY",
    theme_name: str = "crimson_fire",
) -> Path:
    """
    Generate a 2560x1440 (<6MB) YouTube Channel Banner engineered specifically around YouTube's
    official responsive safe zones:
      - Full TV Canvas: 2560 x 1440
      - Desktop Max Strip: 2560 x 423 (y: 508..931)
      - Mobile / All-Devices Safe Zone: 1546 x 423 centered (x: 507..2053, y: 508..931)
    Selects only speech-bubble-free, high-saturation character/action panels across the user's
    series and flanks the 3D glowing central title inside the 1546x423 safe zone.
    """
    canvas_w, canvas_h = 2560, 1440
    safe_x1, safe_x2 = 507, 2053
    safe_y1, safe_y2 = 508, 931
    safe_w = safe_x2 - safe_x1  # 1546
    safe_h = safe_y2 - safe_y1  # 423

    theme = COLOR_THEMES.get(theme_name, COLOR_THEMES["crimson_fire"])
    out_path = output_file or (root_dir / "exports" / "channel_banner_2560x1440.jpg")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    dummy_profile = SeriesProfile(series_name="Manhwa Story Studio Hindi", series_slug="banner", genre="murim")
    designer = ThumbnailDesigner(dummy_profile)

    # 1. Discover clean, vibrant hero artwork across the user's series folders
    candidate_images: List[Tuple[float, Path, str]] = []
    search_roots = [root_dir / "data" / "projects", root_dir / "assets" / "inbox"]
    seen_series = set()

    for s_root in search_roots:
        if not s_root.exists():
            continue
        for series_dir in sorted(s_root.iterdir()):
            if not series_dir.is_dir() or series_dir.name.startswith(".") or "synthetic" in series_dir.name:
                continue
            s_key = series_dir.name.lower().replace("_", " ").replace("-", " ")
            if s_key in seen_series:
                continue

            panel_files: List[Path] = []
            for sub in sorted(series_dir.rglob("*")):
                if sub.is_file() and sub.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
                    if any(skip in sub.name.lower() for skip in ("sheet_", "thumb", "clean_art", "page_001", "panel_001")):
                        continue
                    panel_files.append(sub)
                    if len(panel_files) >= 35:
                        break

            best_for_series: Optional[Tuple[float, Path, str]] = None
            for pf in panel_files:
                sc = designer._best_window_score_for_panel(pf)
                if sc > 50.0 and (best_for_series is None or sc > best_for_series[0]):
                    best_for_series = (sc, pf, s_key)

            if best_for_series:
                seen_series.add(s_key)
                candidate_images.append(best_for_series)

    candidate_images.sort(key=lambda x: x[0], reverse=True)
    top_panels = [p[1] for p in candidate_images[:8]]

    # 2. Build 6-Column Manhwa Mosaic Background across full 2560x1440 TV canvas
    canvas = Image.new("RGB", (canvas_w, canvas_h), (8, 9, 16))
    if top_panels:
        num_cols = min(6, len(top_panels))
        col_w = canvas_w // num_cols + 40
        for idx in range(num_cols):
            p_path = top_panels[idx % len(top_panels)]
            try:
                with Image.open(p_path) as im:
                    col_img = designer.enhance_image(designer.smart_crop_to_box(im, col_w, canvas_h))
                    col_img = ImageEnhance.Brightness(col_img).enhance(0.55)
                    x_pos = idx * (canvas_w // num_cols)
                    canvas.paste(col_img, (x_pos, 0))
            except Exception:
                continue

    # 3. Atmospheric Dark Obsidian Vignette & Safe-Strip Contrast Band
    overlay = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    for y in range(0, canvas_h):
        if y < safe_y1:
            dist = (safe_y1 - y) / safe_y1
            alpha = int(175 + 65 * dist)
        elif y > safe_y2:
            dist = (y - safe_y2) / (canvas_h - safe_y2)
            alpha = int(175 + 65 * dist)
        else:
            alpha = 110
        odraw.line([(0, y), (canvas_w, y)], fill=(5, 7, 15, alpha))

    center_grad = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    cg_draw = ImageDraw.Draw(center_grad)
    cg_draw.ellipse([780, safe_y1 - 40, 1780, safe_y2 + 40], fill=(4, 6, 14, 225))
    center_grad = center_grad.filter(ImageFilter.GaussianBlur(45))

    odraw.line([(0, safe_y1), (canvas_w, safe_y1)], fill=(*theme["primary"], 230), width=4)
    odraw.line([(0, safe_y1 + 4), (canvas_w, safe_y1 + 4)], fill=(255, 215, 0, 190), width=2)
    odraw.line([(0, safe_y2), (canvas_w, safe_y2)], fill=(0, 215, 255, 230), width=4)
    odraw.line([(0, safe_y2 - 4), (canvas_w, safe_y2 - 4)], fill=(255, 215, 0, 190), width=2)

    base_rgba = canvas.convert("RGBA")
    base_rgba = Image.alpha_composite(base_rgba, overlay)
    base_rgba = Image.alpha_composite(base_rgba, center_grad)
    canvas = base_rgba.convert("RGB")

    # 4. Place 2 High-Impact Hero Character Cutouts flanking the center title inside the Safe Strip!
    if len(top_panels) >= 2:
        portrait_w, portrait_h = 370, 395
        left_x = safe_x1 + 22
        right_x = safe_x2 - portrait_w - 22
        port_y = safe_y1 + (safe_h - portrait_h) // 2

        for side_idx, (px, accent_col) in enumerate([(left_x, (0, 215, 255)), (right_x, theme["primary"])]):
            p_path = top_panels[side_idx]
            try:
                with Image.open(p_path) as im:
                    port_img = designer.enhance_image(designer.smart_crop_to_box(im, portrait_w, portrait_h))

                g_pad = 16
                glow = Image.new("RGBA", (portrait_w + g_pad * 2, portrait_h + g_pad * 2), (0, 0, 0, 0))
                gd = ImageDraw.Draw(glow)
                gd.rounded_rectangle(
                    [g_pad - 4, g_pad - 4, portrait_w + g_pad + 4, portrait_h + g_pad + 4],
                    radius=18,
                    fill=(*accent_col, 220),
                )
                glow = glow.filter(ImageFilter.GaussianBlur(14))
                canvas.paste(glow, (px - g_pad, port_y - g_pad), glow)

                pd = ImageDraw.Draw(port_img)
                pd.rectangle([0, 0, portrait_w - 1, portrait_h - 1], outline=(255, 255, 255), width=4)
                pd.rectangle([4, 4, portrait_w - 5, portrait_h - 5], outline=accent_col, width=3)
                canvas.paste(port_img, (px, port_y))
            except Exception:
                pass

    canvas = add_sparks_and_action_lines(canvas, accent_color=theme["primary"], seed=108)

    # 5. Render Centered 3D Metallic/Neon Typography strictly inside (x: 900..1660, y: 525..915)
    draw = ImageDraw.Draw(canvas)
    cx = canvas_w // 2

    tag_font = designer._get_font(22, bold=True)
    tb = draw.textbbox((0, 0), tagline, font=tag_font)
    tw_tag = tb[2] - tb[0]
    tx = cx - tw_tag // 2
    ty = safe_y1 + 30
    draw.rounded_rectangle(
        [tx - 20, ty - 8, tx + tw_tag + 20, ty + (tb[3] - tb[1]) + 10],
        radius=10,
        fill=(12, 18, 34),
        outline=(0, 220, 255),
        width=2,
    )
    draw.text((tx, ty), tagline, font=tag_font, fill=(140, 240, 255))

    words = channel_title.strip().upper().split()
    if len(words) >= 3:
        line_a = words[0]
        line_b = " ".join(words[1:])
    elif len(words) == 2:
        line_a, line_b = words[0], words[1]
    else:
        line_a, line_b = channel_title.upper(), "STUDIO"

    font_main_a = designer._get_font(94, bold=True, impact=True)
    font_main_b = designer._get_font(76, bold=True, impact=True)

    ba = draw.textbbox((0, 0), line_a, font=font_main_a)
    xa = cx - (ba[2] - ba[0]) // 2
    ya = safe_y1 + 80
    draw_glowing_3d_text(
        canvas,
        pos=(xa, ya),
        text=line_a,
        font=font_main_a,
        fill_color=(255, 255, 255),
        outline_color=(0, 0, 0),
        outline_width=8,
        shadow_offset=(7, 8),
        glow_color=theme["primary"],
        glow_radius=16,
    )

    bb = draw.textbbox((0, 0), line_b, font=font_main_b)
    xb = cx - (bb[2] - bb[0]) // 2
    yb = ya + 100
    draw_glowing_3d_text(
        canvas,
        pos=(xb, yb),
        text=line_b,
        font=font_main_b,
        fill_color=(255, 220, 35),
        outline_color=(0, 0, 0),
        outline_width=7,
        shadow_offset=(6, 7),
        glow_color=(255, 140, 0),
        glow_radius=14,
    )

    draw = ImageDraw.Draw(canvas)
    sub_font = designer._get_font(30, bold=True, impact=True)
    sb = draw.textbbox((0, 0), subtitle_badge.upper(), font=sub_font)
    sw = sb[2] - sb[0]
    sh = sb[3] - sb[1]
    sx = cx - sw // 2
    sy = safe_y2 - 74

    pad_x, pad_y = 28, 11
    draw.rounded_rectangle(
        [sx - pad_x - 3, sy - pad_y - 3, sx + sw + pad_x + 3, sy + sh + pad_y + 3],
        radius=14,
        fill=(255, 220, 40),
    )
    draw.rounded_rectangle(
        [sx - pad_x, sy - pad_y, sx + sw + pad_x, sy + sh + pad_y],
        radius=12,
        fill=theme["badge_bg"],
        outline=(255, 255, 255),
        width=2,
    )
    draw.text((sx, sy - 2), subtitle_badge.upper(), font=sub_font, fill=(255, 255, 255))

    canvas.save(out_path, "JPEG", quality=95)
    logger.info(f"Generated YouTube Channel Banner (2560x1440) at: {out_path}")
    return out_path
