"""
Movie Director & End-to-End 60s Local GPU Animation Pipeline.
Combines:
  1. Smart Webtoon Sub-Panel Extraction (zero white gutters, multi-box cinema cuts)
  2. Depth-Anything-V2-Small GPU 2.5D Multi-Plane Parallax + Breathing + Shake
  3. Audio-Driven 2D Anime Lip-Sync (Closed / Half / Open / Wide visemes) + Periodic Eye Blinks
  4. Procedural GPU Anime VFX (Qi Embers, Speed Lines, Nano Neural HUD Pulse, Cinema Bloom)
  5. Auto-ducked Cinema BGM + Scene SFX + Crisp Movie Subtitles via FFmpeg `h264_nvenc`
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch

from manhwa_animator.depth_parallax import DepthEstimatorGPU, ParallaxRendererGPU
from manhwa_animator.lipsync_rig import (
    AnimeFaceRig,
    build_face_rig_for_plate,
    compose_animated_face_roi,
    extract_voice_envelope,
)
from manhwa_animator.panel_extractor import compose_cinema_plate, extract_artwork_boxes
from manhwa_animator.vfx_engine import AnimeVFXCompositorGPU


def resolve_ffmpeg() -> str:
    env_p = os.environ.get("STUDIO_FFMPEG_PATH", "").strip()
    if env_p and Path(env_p).exists():
        return env_p
    found = shutil.which("ffmpeg")
    if found:
        return found
    if Path(r"C:\ffmpeg\bin\ffmpeg.exe").exists():
        return r"C:\ffmpeg\bin\ffmpeg.exe"
    raise FileNotFoundError("ffmpeg.exe not found. Set STUDIO_FFMPEG_PATH or install to C:\\ffmpeg\\bin\\ffmpeg.exe")


def classify_speaker_and_energy(scene: Dict[str, Any]) -> Tuple[str, str]:
    speaker = str(scene.get("speaker") or "Narrator").strip()
    sp_low = speaker.lower()
    text = str(scene.get("narration_text") or scene.get("subtitle_text") or "")

    if "narrator" in sp_low:
        speaker_type = "narrator"
    elif "nano" in sp_low or "system" in sp_low:
        speaker_type = "nano"
    else:
        speaker_type = "character"

    impact_tokens = ("आह", "उफ़्फ़", "धमाका", "हमला", "चीर", "फट", "काट", "तलवार")
    enraged_tokens = ("कौन हो", "?!", "क्रोध", "शैतान", "राक्षस")
    wounded_tokens = ("खून", "पसीना", "ज़िंदा", "सांस", "दर्द", "बदबू")

    if any(tok in text for tok in impact_tokens) and len(text) < 28:
        energy = "impact"
    elif "enraged" in sp_low or any(tok in text for tok in enraged_tokens):
        energy = "enraged"
    elif "wounded" in sp_low or any(tok in text for tok in wounded_tokens):
        energy = "wounded"
    else:
        energy = "calm"

    return speaker_type, energy


MOTION_CYCLE = ["dolly_in", "orbit_right", "dolly_out", "orbit_left", "dramatic_push"]


@dataclass
class SelectedScene:
    scene_id: str
    speaker: str
    speaker_type: str
    energy: str
    subtitle_text: str
    image_path: Path
    audio_path: Optional[Path]
    audio_duration: float
    scene_duration: float
    start_time: float


def select_demo_scenes(
    project_dir: Path,
    start_scene_id: Optional[str] = None,
    max_duration: float = 60.0,
) -> Tuple[Dict[str, Any], List[SelectedScene]]:
    manifest_path = project_dir / "scripts" / "scene_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"scene_manifest.json not found at {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_scenes = manifest.get("scenes", [])
    artwork_dir = project_dir / "artwork"
    audio_dir = project_dir / "audio"

    started = start_scene_id is None
    selected: List[SelectedScene] = []
    timeline_t = 0.0

    for sc in raw_scenes:
        sid = str(sc.get("scene_id") or "")
        if not started:
            if sid == start_scene_id:
                started = True
            else:
                continue

        img_path = artwork_dir / str(sc.get("image_file") or "")
        if not img_path.exists():
            continue

        aud_raw = sc.get("actual_audio_path")
        aud_path: Optional[Path] = None
        if aud_raw and Path(aud_raw).exists():
            aud_path = Path(aud_raw)
        elif (audio_dir / f"{sid}.mp3").exists():
            aud_path = audio_dir / f"{sid}.mp3"

        aud_dur = float(sc.get("actual_audio_duration") or sc.get("duration") or 3.5)
        # Tight cinematic pacing (+0.28s breath gap between lines)
        sc_dur = max(1.8, aud_dur + 0.28)

        if selected and (timeline_t + sc_dur) > (max_duration + 4.5) and timeline_t >= (max_duration * 0.80):
            break

        sp_type, energy = classify_speaker_and_energy(sc)
        selected.append(
            SelectedScene(
                scene_id=sid,
                speaker=str(sc.get("speaker") or "Narrator"),
                speaker_type=sp_type,
                energy=energy,
                subtitle_text=str(sc.get("subtitle_text") or sc.get("narration_text") or "").strip(),
                image_path=img_path,
                audio_path=aud_path,
                audio_duration=aud_dur,
                scene_duration=sc_dur,
                start_time=timeline_t,
            )
        )
        timeline_t += sc_dur
        if timeline_t >= max_duration:
            break

    if not selected:
        raise RuntimeError(f"No valid scenes matched in {project_dir} (start_scene_id={start_scene_id})")

    return manifest, selected


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60.0
    return f"{h}:{m:02d}:{s:05.2f}"


def write_movie_ass_subtitles(scenes: List[SelectedScene], ass_path: Path, width: int = 1920, height: int = 1080) -> None:
    """Write crisp cinema subtitles styled per speaker (Character = warm white, Nano = cyan, Narrator = gold)."""
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Character,Nirmala UI,46,&H00FFFFFF,&H0000FFFF,&H00121014,&H80000000,-1,0,0,0,100,100,0,0,1,3.2,1.5,2,110,110,36,1
Style: Nano,Nirmala UI,46,&H00FFEE66,&H0000FFFF,&H00221805,&H80000000,-1,0,0,0,100,100,0,0,1,3.4,1.8,2,110,110,36,1
Style: Narrator,Nirmala UI,44,&H00A8E6FF,&H0000FFFF,&H00101012,&H80000000,-1,-1,0,0,100,100,0,0,1,3.2,1.5,2,110,110,36,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for sc in scenes:
        if not sc.subtitle_text:
            continue
        style = (
            "Nano" if sc.speaker_type == "nano"
            else ("Narrator" if sc.speaker_type == "narrator" else "Character")
        )
        t0 = _fmt_ass_time(sc.start_time + 0.04)
        t1 = _fmt_ass_time(sc.start_time + max(0.5, sc.scene_duration - 0.12))
        clean_txt = sc.subtitle_text.replace("\n", " ")
        prefix = "{\\fad(120,120)}"
        if sc.speaker_type == "nano":
            clean_txt = f"[NANO] {clean_txt}"
        lines.append(f"Dialogue: 0,{t0},{t1},{style},,0,0,0,,{prefix}{clean_txt}")

    ass_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_movie_soundtrack(
    scenes: List[SelectedScene],
    workspace_root: Path,
    out_audio_path: Path,
    ffmpeg_exe: str,
) -> Path:
    """
    Assemble frame-accurate scene voiceover track + mood BGM (auto-ducked) + automatic
    impact/Nano SFX cues into a 48 kHz stereo WAV master track.
    """
    sr = 48000
    total_dur = scenes[-1].start_time + scenes[-1].scene_duration
    total_samples = int(math.ceil(total_dur * sr)) + sr // 4
    voice_bus = np.zeros((total_samples, 2), dtype=np.float32)
    sfx_bus = np.zeros((total_samples, 2), dtype=np.float32)

    def _decode_stereo(p: Path) -> Optional[np.ndarray]:
        if not p.exists():
            return None
        cmd = [
            ffmpeg_exe, "-hide_banner", "-loglevel", "error",
            "-i", str(p), "-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-",
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=20)
        if res.returncode != 0 or len(res.stdout) < 8:
            return None
        arr = np.frombuffer(res.stdout, dtype=np.float32).copy()
        n = (len(arr) // 2) * 2
        return arr[:n].reshape(-1, 2)

    # Preload optional studio SFX
    sfx_dir = workspace_root / "assets" / "audio" / "sfx"
    sfx_pulse = _decode_stereo(sfx_dir / "dark_pulse.wav")
    sfx_impact = _decode_stereo(sfx_dir / "impact_boom.wav")
    sfx_whoosh = _decode_stereo(sfx_dir / "whoosh_swoosh.wav")

    for idx, sc in enumerate(scenes):
        s_idx = int(round(sc.start_time * sr))
        if sc.audio_path and sc.audio_path.exists():
            pcm = _decode_stereo(sc.audio_path)
            if pcm is not None and len(pcm) > 0:
                e_idx = min(total_samples, s_idx + len(pcm))
                voice_bus[s_idx:e_idx] += pcm[: e_idx - s_idx]

        # Layer subtle cinema SFX at key emotional beats
        chosen_sfx = None
        gain = 0.22
        if sc.speaker_type == "nano" and sfx_pulse is not None:
            chosen_sfx = sfx_pulse
            gain = 0.26
        elif sc.energy == "impact" and sfx_impact is not None:
            chosen_sfx = sfx_impact
            gain = 0.30
        elif sc.energy == "enraged" and sfx_whoosh is not None:
            chosen_sfx = sfx_whoosh
            gain = 0.22

        if chosen_sfx is not None:
            e_sfx = min(total_samples, s_idx + len(chosen_sfx))
            sfx_bus[s_idx:e_sfx] += chosen_sfx[: e_sfx - s_idx] * gain

    # Load and loop suspense BGM with smooth voice auto-ducking
    bgm_candidates = [
        workspace_root / "assets" / "audio" / "bgm" / "suspense_theme.wav",
        workspace_root / "assets" / "audio" / "cinematic_suspense.wav",
    ]
    bgm_pcm = None
    for cand in bgm_candidates:
        if cand.exists():
            bgm_pcm = _decode_stereo(cand)
            if bgm_pcm is not None:
                break

    bgm_bus = np.zeros_like(voice_bus)
    if bgm_pcm is not None and len(bgm_pcm) > 0:
        reps = int(math.ceil(total_samples / float(len(bgm_pcm))))
        tiled = np.tile(bgm_pcm, (reps, 1))[:total_samples]
        # Compute 50ms RMS envelope of voice to duck BGM smoothly
        win = sr // 20
        v_mono = np.abs(voice_bus).mean(axis=1)
        n_blocks = int(math.ceil(total_samples / float(win)))
        duck = np.ones(n_blocks, dtype=np.float32) * 0.24
        for b in range(n_blocks):
            chunk = v_mono[b * win: min(total_samples, (b + 1) * win)]
            if len(chunk) > 0 and float(chunk.mean()) > 0.012:
                duck[b] = 0.11  # Duck cleanly under dialogue
        # Smooth ducking curve
        duck_smooth = np.convolve(duck, np.ones(7, dtype=np.float32) / 7.0, mode="same")
        duck_sample = np.repeat(duck_smooth, win)[:total_samples]
        bgm_bus = tiled * duck_sample[:, None]

        # 1.2s fade-in and 1.8s fade-out on BGM
        fi = min(total_samples, int(1.2 * sr))
        fo = min(total_samples, int(1.8 * sr))
        bgm_bus[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
        bgm_bus[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]

    master = voice_bus * 1.05 + bgm_bus + sfx_bus
    # Soft limiter (`tanh`) to prevent clipping on impact booms
    master = np.tanh(master * 0.95) * 0.94
    master = master[: int(round(total_dur * sr))]

    import soundfile as sf

    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_audio_path), master, sr, subtype="PCM_16")
    return out_audio_path


class ManhwaMovieAnimator:
    """End-to-end Local GPU 2.5D Parallax + Lip-Sync + Anime VFX Movie Renderer."""

    def __init__(
        self,
        width: int = 1920,
        height: int = 1080,
        fps: int = 30,
        overscan: float = 1.12,
    ):
        self.width = width
        self.height = height
        self.fps = fps
        self.overscan = overscan
        self.ffmpeg_exe = resolve_ffmpeg()
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

        print(f"[Animator] Initializing GPU pipelines on {self.device} ({torch.cuda.get_device_name(0) if self.device.type == 'cuda' else 'CPU'})...")
        self.depth_estimator = DepthEstimatorGPU(device=str(self.device))
        self.parallax_renderer = ParallaxRendererGPU(out_w=width, out_h=height, device=str(self.device))
        self.vfx_compositor = AnimeVFXCompositorGPU(width=width, height=height, device=str(self.device))

    @torch.no_grad()
    def render_demo(
        self,
        project_dir: Path,
        output_mp4: Path,
        start_scene_id: Optional[str] = "scene_010",
        max_duration: float = 68.0,
        burn_subtitles: bool = True,
        cinema_bars: bool = True,
    ) -> Dict[str, Any]:
        t_start = time.perf_counter()
        workspace_root = Path(__file__).resolve().parent.parent
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_dir = output_mp4.parent / "_work"
        work_dir.mkdir(parents=True, exist_ok=True)

        manifest, scenes = select_demo_scenes(
            project_dir=project_dir,
            start_scene_id=start_scene_id,
            max_duration=max_duration,
        )
        total_dur = scenes[-1].start_time + scenes[-1].scene_duration
        print(
            f"[Animator] Loaded {len(scenes)} scenes ({total_dur:.1f}s) from "
            f"'{manifest.get('series')}' Ch.{manifest.get('chapter')}"
        )

        # 1) Build Master Audio Track + ASS Subtitles
        master_wav = work_dir / "demo_master_audio.wav"
        build_movie_soundtrack(scenes, workspace_root, master_wav, self.ffmpeg_exe)

        ass_path = work_dir / "demo_subtitles.ass"
        write_movie_ass_subtitles(scenes, ass_path, width=self.width, height=self.height)

        # 2) Open Direct Raw-Video Pipe to FFmpeg `h264_nvenc`
        raw_video_mp4 = work_dir / "demo_visuals_raw.mp4"
        enc_cmd = [
            self.ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel", "error",
            "-f", "rawvideo",
            "-pix_fmt", "bgr24",
            "-s", f"{self.width}x{self.height}",
            "-r", str(self.fps),
            "-i", "-",
            "-c:v", "h264_nvenc" if self.device.type == "cuda" else "libx264",
            "-preset", "p4" if self.device.type == "cuda" else "veryfast",
            "-cq" if self.device.type == "cuda" else "-crf", "19",
            "-pix_fmt", "yuv420p",
            str(raw_video_mp4),
        ]
        proc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE)
        assert proc.stdin is not None

        bar_h = 62 if cinema_bars else 0
        total_frames_rendered = 0
        lipsync_shots = 0
        subshot_count = 0
        prev_last_frame: Optional[torch.Tensor] = None

        try:
            for sc_idx, sc in enumerate(scenes):
                n_scene_frames = max(1, int(round(sc.scene_duration * self.fps)))
                voice_env = extract_voice_envelope(
                    sc.audio_path, sc.scene_duration, fps=self.fps, ffmpeg_exe=self.ffmpeg_exe
                )

                # Extract 1 or 2 clean sub-panels (stripping white webtoon gutters)
                boxes = extract_artwork_boxes(sc.image_path, max_subshots=2)
                n_boxes = len(boxes)

                # Split frames across sub-boxes if panel has 2 stacked boxes
                if n_boxes == 2 and n_scene_frames >= 36:
                    f_counts = [int(n_scene_frames * 0.42), n_scene_frames - int(n_scene_frames * 0.42)]
                else:
                    boxes = [boxes[-1]]  # Prefer main/bottom dramatic box on very short gasps
                    f_counts = [n_scene_frames]

                frame_cursor = 0
                for b_idx, (box, n_sub_frames) in enumerate(zip(boxes, f_counts)):
                    subshot_count += 1
                    sub_dur = n_sub_frames / float(self.fps)
                    plate_bgr, plate_bmask, focus_xy = compose_cinema_plate(
                        box, canvas_w=self.width, canvas_h=self.height, overscan=self.overscan
                    )

                    # GPU Depth map + Anime Face Lip-Sync/Blink Rig
                    depth_map = self.depth_estimator.predict_depth(plate_bgr, plate_bmask)
                    face_rig: Optional[AnimeFaceRig] = build_face_rig_for_plate(plate_bgr, plate_bmask)
                    is_char_speaking = (sc.speaker_type == "character") and (face_rig is not None)
                    if is_char_speaking:
                        lipsync_shots += 1

                    # Upload overscanned plate, depth, and bubble mask to GPU
                    plate_gpu = (
                        torch.from_numpy(plate_bgr)
                        .to(self.device, dtype=torch.float32)
                        .permute(2, 0, 1)
                        .unsqueeze(0)
                        .contiguous()
                    )
                    depth_gpu = (
                        torch.from_numpy(depth_map)
                        .to(self.device, dtype=torch.float32)
                        .unsqueeze(0)
                        .unsqueeze(0)
                    )
                    bubble_gpu = (
                        torch.from_numpy(plate_bmask)
                        .to(self.device, dtype=torch.float32)
                        .unsqueeze(0)
                        .unsqueeze(0)
                    )

                    motion_style = (
                        "dramatic_push"
                        if sc.energy in ("impact", "enraged")
                        else MOTION_CYCLE[(sc_idx + b_idx) % len(MOTION_CYCLE)]
                    )
                    blink_seed = (sc_idx * 1.37 + b_idx * 0.71) % 3.0

                    rig_label = (
                        "LIP-SYNC+BLINK"
                        if is_char_speaking
                        else ("BLINK+LISTEN" if face_rig is not None else "2.5D-PARALLAX")
                    )
                    print(
                        f"  -> [{sc.scene_id}.{b_idx+1}] {sc.speaker:<26} | {sc.energy:<7} | "
                        f"{rig_label:<14} | {sub_dur:.2f}s"
                    )

                    for lf in range(n_sub_frames):
                        gf = frame_cursor + lf
                        t_sub = lf / float(self.fps)
                        t_global = sc.start_time + (gf / float(self.fps))
                        v_amp = float(voice_env[min(gf, len(voice_env) - 1)])

                        # Update animated mouth viseme & eyelid blink directly on GPU plate ROI
                        if face_rig is not None:
                            rx0, ry0, rx1, ry1 = face_rig.roi_box
                            anim_roi = compose_animated_face_roi(
                                face_rig,
                                t=t_sub,
                                voice_amp=v_amp,
                                is_character_speaking=is_char_speaking,
                                blink_seed=blink_seed,
                            )
                            roi_gpu = (
                                torch.from_numpy(anim_roi)
                                .to(self.device, dtype=torch.float32)
                                .permute(2, 0, 1)
                            )
                            plate_gpu[0, :, ry0:ry1, rx0:rx1] = roi_gpu

                        # 2.5D Multi-Plane Depth Parallax + Breathing + Camera Shake on GPU
                        frame_gpu = self.parallax_renderer.render_frame_gpu(
                            plate_tensor=plate_gpu,
                            depth_tensor=depth_gpu,
                            bubble_tensor=bubble_gpu,
                            t=t_sub,
                            duration=sub_dur,
                            focus_xy=focus_xy,
                            motion_style=motion_style,
                            energy=sc.energy,
                            voice_amp=v_amp,
                            overscan=self.overscan,
                        )

                        # Procedural Anime VFX + Particles + Nano HUD + Cinema Bloom on GPU
                        frame_gpu = self.vfx_compositor.apply_vfx(
                            frame_bgr=frame_gpu,
                            t=t_global,
                            energy=sc.energy,
                            speaker_type=sc.speaker_type,
                            voice_amp=v_amp,
                        )

                        # Smooth 4-frame cinema cross-dissolve between shots (or white flash on impacts!)
                        if lf < 4 and prev_last_frame is not None:
                            if sc.energy == "impact" and b_idx == 0 and lf < 2:
                                flash_w = 0.55 if lf == 0 else 0.25
                                frame_gpu = frame_gpu * (1.0 - flash_w) + 255.0 * flash_w
                            else:
                                alpha = (lf + 1) / 5.0
                                frame_gpu = prev_last_frame * (1.0 - alpha) + frame_gpu * alpha

                        if lf == n_sub_frames - 1:
                            prev_last_frame = frame_gpu.clone()

                        # Apply 2.35:1 Cinema Widescreen Letterbox Bars
                        if bar_h > 0:
                            frame_gpu = frame_gpu.clone()
                            frame_gpu[:bar_h, :, :] = 0.0
                            frame_gpu[-bar_h:, :, :] = 0.0

                        frame_u8 = frame_gpu.to(torch.uint8).cpu().numpy()
                        proc.stdin.write(frame_u8.tobytes())
                        total_frames_rendered += 1

                    frame_cursor += n_sub_frames
        finally:
            proc.stdin.close()
            ret = proc.wait()
            if ret != 0:
                raise RuntimeError(f"FFmpeg video encoding exited with code {ret}")

        # 3) Final Mux: Combine Visuals + Master Audio (+ optional crisp ASS Subtitles)
        print("[Animator] Muxing master soundtrack & movie subtitles with NVENC...")
        if burn_subtitles and ass_path.exists():
            # Escape Windows path colons/slashes for FFmpeg `ass=` filter
            ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
            mux_cmd = [
                self.ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel", "error",
                "-i", str(raw_video_mp4),
                "-i", str(master_wav),
                "-vf", f"ass='{ass_escaped}'",
                "-c:v", "h264_nvenc" if self.device.type == "cuda" else "libx264",
                "-preset", "p4" if self.device.type == "cuda" else "veryfast",
                "-cq" if self.device.type == "cuda" else "-crf", "19",
                "-c:a", "aac",
                "-b:a", "192k",
                "-shortest",
                str(output_mp4),
            ]
        else:
            mux_cmd = [
                self.ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel", "error",
                "-i", str(raw_video_mp4),
                "-i", str(master_wav),
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-shortest",
                str(output_mp4),
            ]

        subprocess.run(mux_cmd, check=True)
        elapsed = time.perf_counter() - t_start
        eff_fps = total_frames_rendered / max(0.1, elapsed)

        summary = {
            "output_mp4": str(output_mp4.resolve()),
            "duration_sec": round(total_dur, 2),
            "scenes_animated": len(scenes),
            "subshots_rendered": subshot_count,
            "lipsync_active_shots": lipsync_shots,
            "total_frames": total_frames_rendered,
            "render_time_sec": round(elapsed, 2),
            "effective_fps": round(eff_fps, 1),
        }
        print(f"[Animator] DONE in {elapsed:.1f}s ({eff_fps:.1f} FPS) -> {output_mp4}")
        return summary

