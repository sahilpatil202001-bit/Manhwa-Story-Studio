"""
GPU Procedural Anime VFX & Cinema Color Grading Engine.
Composites dynamic real-time anime effects on CUDA tensors:
- Floating Qi Embers / Atmospheric Dust Motes (3D depth-aware!)
- Radial Anime Action Speed Lines (triggered on impacts / enraged / gasps)
- Nano Machine Neural HUD & Cyan Energy Pulse (synced to Nano's voice amplitude!)
- Crimson Wounded Heartbeat / Dark Vignette + Cinema Anamorphic Bloom
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np
import torch
import torch.nn.functional as F


class AnimeVFXCompositorGPU:
    """Real-time GPU procedural anime VFX compositor at 1920x1080."""

    def __init__(self, width: int = 1920, height: int = 1080, device: Optional[str] = None):
        self.width = width
        self.height = height
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))

        yy = torch.linspace(-1.0, 1.0, height, device=self.device, dtype=torch.float32)
        xx = torch.linspace(-1.0, 1.0, width, device=self.device, dtype=torch.float32)
        self.gy, self.gx = torch.meshgrid(yy, xx, indexing="ij")
        self.radius = torch.sqrt((self.gx * (width / height)) ** 2 + self.gy ** 2)
        self.angle = torch.atan2(self.gy, self.gx * (width / height))

        # Precompute cinematic vignette mask
        vig = 1.0 - 0.28 * torch.clamp((self.radius - 0.65) / 0.95, 0.0, 1.2) ** 1.6
        self.vignette = vig.unsqueeze(-1)  # (H, W, 1)

        # Deterministic particle seeds for smooth floating dust / qi embers
        rng = np.random.default_rng(42)
        n_part = 55
        self.p_x0 = torch.tensor(rng.uniform(-1.1, 1.1, n_part), device=self.device, dtype=torch.float32)
        self.p_y0 = torch.tensor(rng.uniform(-1.1, 1.1, n_part), device=self.device, dtype=torch.float32)
        self.p_vx = torch.tensor(rng.uniform(-0.07, 0.09, n_part), device=self.device, dtype=torch.float32)
        self.p_vy = torch.tensor(rng.uniform(-0.18, -0.05, n_part), device=self.device, dtype=torch.float32)
        self.p_sz = torch.tensor(rng.uniform(0.006, 0.020, n_part), device=self.device, dtype=torch.float32)
        self.p_ph = torch.tensor(rng.uniform(0.0, 6.28, n_part), device=self.device, dtype=torch.float32)

    @torch.no_grad()
    def apply_vfx(
        self,
        frame_bgr: torch.Tensor,   # (H, W, 3) float32 [0..255] on GPU
        t: float,
        energy: str = "calm",
        speaker_type: str = "character",  # "narrator", "character", "nano"
        voice_amp: float = 0.0,
    ) -> torch.Tensor:
        """Apply mood-driven anime VFX, particles, HUD pulse, and cinema bloom."""
        out = frame_bgr

        # 1) Soft Anamorphic Highlight Bloom (gives 2D panels true anime movie lighting)
        small = F.interpolate(
            out.permute(2, 0, 1).unsqueeze(0),
            size=(self.height // 8, self.width // 8),
            mode="bilinear",
            align_corners=False,
        )
        bright = torch.clamp(small - 185.0, 0.0, 70.0)
        # Fast box-blur pass via avg_pool2d for soft cinema glow
        glow_small = F.avg_pool2d(bright, kernel_size=9, stride=1, padding=4)
        glow_small = F.avg_pool2d(glow_small, kernel_size=9, stride=1, padding=4)
        glow = F.interpolate(
            glow_small, size=(self.height, self.width), mode="bilinear", align_corners=False
        )[0].permute(1, 2, 0)
        out = out + glow * 0.42

        # 2) Floating Atmospheric Dust / Qi Embers (rendered at quarter-res then upscaled smoothly)
        qh, qw = self.height // 4, self.width // 4
        qgy = self.gy[::4, ::4].unsqueeze(0)  # (1, qh, qw)
        qgx = self.gx[::4, ::4].unsqueeze(0)

        px = ((self.p_x0 + self.p_vx * t + 0.04 * torch.sin(t * 1.4 + self.p_ph) + 1.2) % 2.4) - 1.2
        py = ((self.p_y0 + self.p_vy * t + 1.2) % 2.4) - 1.2
        twinkle = 0.55 + 0.45 * torch.sin(t * 3.8 + self.p_ph)

        dx = (qgx - px[:, None, None]) * (self.width / self.height)
        dy = qgy - py[:, None, None]
        dist2 = dx * dx + dy * dy
        sigma2 = (self.p_sz[:, None, None] ** 2) * 2.2
        sparks = (torch.exp(-dist2 / sigma2) * twinkle[:, None, None]).sum(dim=0)  # (qh, qw)
        sparks_up = F.interpolate(
            sparks.unsqueeze(0).unsqueeze(0), size=(self.height, self.width), mode="bilinear", align_corners=False
        )[0, 0]

        # Color particles by scene mood (BGR)
        if speaker_type == "nano":
            p_color = torch.tensor([255.0, 225.0, 75.0], device=self.device)   # Cyan Nano data motes
            p_gain = 42.0
        elif energy in ("enraged", "impact"):
            p_color = torch.tensor([85.0, 145.0, 255.0], device=self.device)   # Fiery Qi embers
            p_gain = 46.0
        else:
            p_color = torch.tensor([210.0, 232.0, 255.0], device=self.device)  # Warm cinema dust motes
            p_gain = 26.0
        out = out + sparks_up.unsqueeze(-1) * (p_color * (p_gain / 255.0))

        # 3) Radial Anime Action Speed Lines (on Enraged / Impact shots)
        if energy in ("impact", "enraged"):
            # Animated angular streaks around frame perimeter
            phase = math.floor(t * 14.0) * 1.73
            rays = torch.sin(self.angle * 68.0 + phase) * torch.cos(self.angle * 41.0 - phase * 1.3)
            streak_mask = torch.clamp((rays - 0.72) / 0.28, 0.0, 1.0)
            edge_ring = torch.clamp((self.radius - 0.62) / 0.58, 0.0, 1.0) ** 1.5
            intensity = 0.55 if energy == "impact" else (0.32 + 0.28 * voice_amp)
            lines = (streak_mask * edge_ring * intensity).unsqueeze(-1)
            out = out + lines * 185.0

        # 4) Nano Machine Neural HUD & Voice-Synced Cyan Energy Pulse!
        if speaker_type == "nano":
            pulse = 0.30 + 0.70 * voice_amp
            # Subtle futuristic cyan edge glow + scanlines synced to Nano's voice
            edge_glow = torch.clamp((self.radius - 0.58) / 0.72, 0.0, 1.0) ** 1.7
            scanline = 0.5 + 0.5 * torch.sin(self.gy * 220.0 - t * 18.0)
            nano_field = edge_glow * (0.65 + 0.35 * scanline) * pulse * 0.42
            cyan_bgr = torch.tensor([255.0, 210.0, 40.0], device=self.device)
            out = out + nano_field.unsqueeze(-1) * cyan_bgr

            # Subtle soundwave ring near edges when Nano speaks
            ring_r = 0.78 + 0.10 * voice_amp
            ring = torch.exp(-((self.radius - ring_r) ** 2) / 0.0018) * (0.25 + 0.55 * voice_amp)
            out = out + ring.unsqueeze(-1) * torch.tensor([255.0, 235.0, 110.0], device=self.device) * 0.38

        # 5) Wounded Crimson Pulse (subtle low-health edge pulse when wounded)
        elif energy == "wounded":
            hb = max(0.0, math.sin(t * 5.2)) ** 4
            crimson_edge = (torch.clamp((self.radius - 0.72) / 0.65, 0.0, 1.0) ** 1.8) * hb * 0.24
            out = out + crimson_edge.unsqueeze(-1) * torch.tensor([30.0, 25.0, 190.0], device=self.device)

        # 6) Cinema Vignette & Slight S-Curve Contrast Polish
        out = out * self.vignette
        return torch.clamp(out, 0.0, 255.0)

