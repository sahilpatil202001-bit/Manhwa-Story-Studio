"""
3D Multi-Vowel Viseme (A, I, U, E, O) & Soundtrack Builder for Blender 3D CGI Movies.
Analyzes Hindi/English speech formant bands at 24 FPS to drive real 3D mesh Shape Keys
(`Fcl_MTH_A`, `Fcl_MTH_I`, `Fcl_MTH_U`, `Fcl_MTH_E`, `Fcl_MTH_O`) + jaw bone rotation!
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


def resolve_ffmpeg() -> str:
    env_p = os.environ.get("STUDIO_FFMPEG_PATH", "").strip()
    if env_p and Path(env_p).exists():
        return env_p
    found = shutil.which("ffmpeg")
    if found:
        return found
    if Path(r"C:\ffmpeg\bin\ffmpeg.exe").exists():
        return r"C:\ffmpeg\bin\ffmpeg.exe"
    raise FileNotFoundError("ffmpeg.exe not found.")


def extract_3d_visemes(
    audio_path: Optional[Path],
    duration: float,
    fps: int = 24,
    ffmpeg_exe: Optional[str] = None,
) -> List[Dict[str, float]]:
    """
    Extract per-frame 3D viseme weights `{a, i, u, e, o, amp}` in `[0.0 .. 1.0]`
    using STFT spectral formant band ratios on the scene's speech audio.
    """
    n_frames = max(1, int(round(duration * fps)))
    zero_frame = {"a": 0.0, "i": 0.0, "u": 0.0, "e": 0.0, "o": 0.0, "amp": 0.0}
    if audio_path is None or not Path(audio_path).exists():
        return [dict(zero_frame) for _ in range(n_frames)]

    ff = ffmpeg_exe or resolve_ffmpeg()
    sr = 16000
    cmd = [
        ff, "-hide_banner", "-loglevel", "error",
        "-i", str(audio_path),
        "-vn", "-ac", "1", "-ar", str(sr),
        "-f", "f32le", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=20)
    if res.returncode != 0 or len(res.stdout) < 8:
        return [dict(zero_frame) for _ in range(n_frames)]

    samples = np.frombuffer(res.stdout, dtype=np.float32).copy()
    hop = max(1, int(round(sr / float(fps))))
    win_len = max(hop, 512)
    hann = np.hanning(win_len).astype(np.float32)
    freqs = np.fft.rfftfreq(win_len, d=1.0 / sr)

    # Formant frequency masks
    band_low = (freqs >= 220) & (freqs < 580)     # U / O closed-rounded vowels
    band_mid = (freqs >= 580) & (freqs < 1350)    # A / O open-jaw vowels
    band_high = (freqs >= 1350) & (freqs <= 3600) # E / I front vowels & sibilants

    raw_amp = np.zeros(n_frames, dtype=np.float32)
    r_low = np.zeros(n_frames, dtype=np.float32)
    r_mid = np.zeros(n_frames, dtype=np.float32)
    r_high = np.zeros(n_frames, dtype=np.float32)

    for f_idx in range(n_frames):
        center = f_idx * hop + hop // 2
        s = max(0, center - win_len // 2)
        e = min(len(samples), s + win_len)
        buf = np.zeros(win_len, dtype=np.float32)
        if e > s and s < len(samples):
            buf[: e - s] = samples[s:e]
        raw_amp[f_idx] = float(np.sqrt(np.mean(buf * buf) + 1e-9))
        spec = np.abs(np.fft.rfft(buf * hann))
        e_lo = float(spec[band_low].mean()) if band_low.any() else 0.0
        e_mi = float(spec[band_mid].mean()) if band_mid.any() else 0.0
        e_hi = float(spec[band_high].mean()) if band_high.any() else 0.0
        tot = e_lo + e_mi + e_hi + 1e-6
        r_low[f_idx] = e_lo / tot
        r_mid[f_idx] = e_mi / tot
        r_high[f_idx] = e_hi / tot

    p95 = float(np.percentile(raw_amp, 95)) if raw_amp.max() > 0 else 0.0
    if p95 < 1e-4:
        return [dict(zero_frame) for _ in range(n_frames)]

    gate = p95 * 0.15
    amp_norm = np.clip((raw_amp - gate) / max(1e-5, p95 - gate), 0.0, 1.0)

    # Smooth envelope & formant weights so 3D mouth doesn't jitter frame-to-frame
    frames_out: List[Dict[str, float]] = []
    prev = {"a": 0.0, "i": 0.0, "u": 0.0, "e": 0.0, "o": 0.0, "amp": 0.0}

    for idx in range(n_frames):
        amp = float(amp_norm[idx])
        if amp < 0.06:
            target = {"a": 0.0, "i": 0.0, "u": 0.0, "e": 0.0, "o": 0.0, "amp": 0.0}
        else:
            lo, mi, hi = float(r_low[idx]), float(r_mid[idx]), float(r_high[idx])
            # Map spectral formant dominance into natural 3D VRM vowel weights
            w_a = amp * np.clip(mi * 2.1, 0.15, 1.0)
            w_o = amp * np.clip((lo * 1.1 + mi * 0.8), 0.0, 0.85)
            w_u = amp * np.clip((lo - 0.35) * 1.8, 0.0, 0.75)
            w_e = amp * np.clip(hi * 1.9, 0.0, 0.85)
            w_i = amp * np.clip((hi - 0.30) * 2.0, 0.0, 0.75)

            # Normalize total mouth blendshape sum <= 1.05 so 3D mesh never over-deforms!
            v_sum = w_a + w_o + w_u + w_e + w_i
            if v_sum > 1.05:
                scale = (0.95 * min(1.0, amp * 1.15)) / v_sum
                w_a *= scale
                w_o *= scale
                w_u *= scale
                w_e *= scale
                w_i *= scale

            target = {
                "a": float(w_a),
                "i": float(w_i),
                "u": float(w_u),
                "e": float(w_e),
                "o": float(w_o),
                "amp": amp,
            }

        # Exponential smoothing (faster opening, smooth closing)
        cur: Dict[str, float] = {}
        for k in ("a", "i", "u", "e", "o", "amp"):
            alpha = 0.62 if target[k] >= prev[k] else 0.44
            cur[k] = round(alpha * target[k] + (1.0 - alpha) * prev[k], 4)
        prev = cur
        frames_out.append(cur)

    return frames_out

