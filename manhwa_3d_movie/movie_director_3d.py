"""
3D CGI Donghua Movie Director (Host Orchestrator).
Prepares 3D visemes (`A, I, U, E, O`), master soundtrack (voices + BGM + SFX), and cinema
subtitles, executes headless GPU Blender EEVEE (`blender_donghua_stage.py`), and finishes
final widescreen cinema muxing via `h264_nvenc`.
"""

from __future__ import annotations

import json
import math
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from manhwa_3d_movie.audio_visemes import extract_3d_visemes, resolve_ffmpeg


ROOT_3D = Path(__file__).resolve().parent
WORKSPACE_ROOT = ROOT_3D.parent
BLENDER_EXE = ROOT_3D / "tools" / "blender" / "blender.exe"
DEFAULT_VRM = ROOT_3D / "assets" / "characters" / "protagonist_male.vrm"


@dataclass
class Scene3DBeat:
    scene_id: str
    speaker: str
    speaker_type: str
    energy: str
    subtitle_text: str
    audio_path: Optional[Path]
    duration: float
    start_time: float
    frame_count: int


def classify_beat(sc: Dict[str, Any]) -> Tuple[str, str]:
    sp = str(sc.get("speaker") or "Narrator").strip()
    sp_low = sp.lower()
    txt = str(sc.get("narration_text") or sc.get("subtitle_text") or "")

    if "narrator" in sp_low:
        sp_type = "narrator"
    elif "nano" in sp_low or "system" in sp_low:
        sp_type = "nano"
    else:
        sp_type = "character"

    if any(k in txt for k in ("आह", "उफ़्फ़", "धमाका", "चीर")) and len(txt) < 28:
        energy = "impact"
    elif "enraged" in sp_low or "कौन हो" in txt or "?!" in txt:
        energy = "enraged"
    elif "wounded" in sp_low or any(k in txt for k in ("खून", "पसीना", "ज़िंदा", "दर्द", "बदबू")):
        energy = "wounded"
    else:
        energy = "calm"

    return sp_type, energy


def select_3d_beats(
    project_dir: Path,
    start_scene_id: Optional[str],
    max_duration: float,
    fps: int = 24,
) -> Tuple[Dict[str, Any], List[Scene3DBeat]]:
    manifest_file = project_dir / "scripts" / "scene_manifest.json"
    if not manifest_file.exists():
        raise FileNotFoundError(f"Scene manifest not found: {manifest_file}")

    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    audio_dir = project_dir / "audio"
    started = start_scene_id is None
    beats: List[Scene3DBeat] = []
    t_cur = 0.0

    for sc in manifest.get("scenes", []):
        sid = str(sc.get("scene_id") or "")
        if not started:
            if sid == start_scene_id:
                started = True
            else:
                continue

        aud_raw = sc.get("actual_audio_path")
        aud_path: Optional[Path] = None
        if aud_raw and Path(aud_raw).exists():
            aud_path = Path(aud_raw)
        elif (audio_dir / f"{sid}.mp3").exists():
            aud_path = audio_dir / f"{sid}.mp3"

        aud_dur = float(sc.get("actual_audio_duration") or sc.get("duration") or 3.5)
        raw_dur = max(1.8, aud_dur + 0.25)
        # Quantize scene duration to exact frame count so audio & Blender frames never drift!
        n_frames = max(12, int(round(raw_dur * fps)))
        exact_dur = n_frames / float(fps)

        if beats and (t_cur + exact_dur) > (max_duration + 4.5) and t_cur >= (max_duration * 0.80):
            break

        sp_type, energy = classify_beat(sc)
        beats.append(
            Scene3DBeat(
                scene_id=sid,
                speaker=str(sc.get("speaker") or "Narrator"),
                speaker_type=sp_type,
                energy=energy,
                subtitle_text=str(sc.get("subtitle_text") or sc.get("narration_text") or "").strip(),
                audio_path=aud_path,
                duration=exact_dur,
                start_time=t_cur,
                frame_count=n_frames,
            )
        )
        t_cur += exact_dur
        if t_cur >= max_duration:
            break

    if not beats:
        raise RuntimeError(f"No scenes matched in {project_dir} starting at {start_scene_id}")
    return manifest, beats


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60.0
    return f"{h}:{m:02d}:{s:05.2f}"


def write_3d_cinema_ass(beats: List[Scene3DBeat], ass_path: Path, width: int, height: int) -> None:
    font_sz = max(30, int(round(height * 0.042)))
    margin_v = max(20, int(round(height * 0.032)))
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Character,Nirmala UI,{font_sz},&H00FFFFFF,&H0000FFFF,&H00121014,&H80000000,-1,0,0,0,100,100,0,0,1,2.8,1.4,2,80,80,{margin_v},1
Style: Nano,Nirmala UI,{font_sz},&H00FFEE55,&H0000FFFF,&H00221805,&H80000000,-1,0,0,0,100,100,0,0,1,3.0,1.6,2,80,80,{margin_v},1
Style: Narrator,Nirmala UI,{font_sz - 2},&H00A8E6FF,&H0000FFFF,&H00101012,&H80000000,-1,-1,0,0,100,100,0,0,1,2.8,1.4,2,80,80,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for b in beats:
        if not b.subtitle_text:
            continue
        style = "Nano" if b.speaker_type == "nano" else ("Narrator" if b.speaker_type == "narrator" else "Character")
        t0 = _fmt_ass_time(b.start_time + 0.04)
        t1 = _fmt_ass_time(b.start_time + max(0.4, b.duration - 0.10))
        txt = b.subtitle_text.replace("\n", " ")
        if b.speaker_type == "nano":
            txt = f"[NANO] {txt}"
        lines.append(f"Dialogue: 0,{t0},{t1},{style},,0,0,0,,{{\\fad(120,120)}}{txt}")
    ass_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_3d_master_audio(
    beats: List[Scene3DBeat],
    out_wav: Path,
    ffmpeg_exe: str,
) -> Path:
    sr = 48000
    total_dur = beats[-1].start_time + beats[-1].duration
    total_samples = int(math.ceil(total_dur * sr)) + sr // 4
    voice_bus = np.zeros((total_samples, 2), dtype=np.float32)
    sfx_bus = np.zeros((total_samples, 2), dtype=np.float32)

    def _decode(p: Path) -> Optional[np.ndarray]:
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
        return arr[: (len(arr) // 2) * 2].reshape(-1, 2)

    sfx_dir = WORKSPACE_ROOT / "assets" / "audio" / "sfx"
    sfx_pulse = _decode(sfx_dir / "dark_pulse.wav")
    sfx_impact = _decode(sfx_dir / "impact_boom.wav")
    sfx_whoosh = _decode(sfx_dir / "whoosh_swoosh.wav")

    for b in beats:
        s_i = int(round(b.start_time * sr))
        if b.audio_path and b.audio_path.exists():
            pcm = _decode(b.audio_path)
            if pcm is not None and len(pcm) > 0:
                e_i = min(total_samples, s_i + len(pcm))
                voice_bus[s_i:e_i] += pcm[: e_i - s_i]

        sfx = None
        gain = 0.24
        if b.speaker_type == "nano" and sfx_pulse is not None:
            sfx, gain = sfx_pulse, 0.28
        elif b.energy == "impact" and sfx_impact is not None:
            sfx, gain = sfx_impact, 0.30
        elif b.energy == "enraged" and sfx_whoosh is not None:
            sfx, gain = sfx_whoosh, 0.24

        if sfx is not None:
            e_s = min(total_samples, s_i + len(sfx))
            sfx_bus[s_i:e_s] += sfx[: e_s - s_i] * gain

    bgm_pcm = None
    for cand in (
        WORKSPACE_ROOT / "assets" / "audio" / "bgm" / "suspense_theme.wav",
        WORKSPACE_ROOT / "assets" / "audio" / "cinematic_suspense.wav",
    ):
        if cand.exists():
            bgm_pcm = _decode(cand)
            if bgm_pcm is not None:
                break

    bgm_bus = np.zeros_like(voice_bus)
    if bgm_pcm is not None and len(bgm_pcm) > 0:
        reps = int(math.ceil(total_samples / float(len(bgm_pcm))))
        tiled = np.tile(bgm_pcm, (reps, 1))[:total_samples]
        win = sr // 20
        v_mono = np.abs(voice_bus).mean(axis=1)
        n_blocks = int(math.ceil(total_samples / float(win)))
        duck = np.ones(n_blocks, dtype=np.float32) * 0.24
        for idx in range(n_blocks):
            chunk = v_mono[idx * win: min(total_samples, (idx + 1) * win)]
            if len(chunk) > 0 and float(chunk.mean()) > 0.012:
                duck[idx] = 0.11
        duck_smooth = np.convolve(duck, np.ones(7, dtype=np.float32) / 7.0, mode="same")
        duck_sample = np.repeat(duck_smooth, win)[:total_samples]
        bgm_bus = tiled * duck_sample[:, None]

        fi = min(total_samples, int(1.2 * sr))
        fo = min(total_samples, int(1.8 * sr))
        bgm_bus[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
        bgm_bus[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]

    master = np.tanh((voice_bus * 1.05 + bgm_bus + sfx_bus) * 0.95) * 0.94
    master = master[: int(round(total_dur * sr))]

    import soundfile as sf

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), master, sr, subtype="PCM_16")
    return out_wav


class Donghua3DMovieDirector:
    """End-to-end 3D CGI Donghua Movie Generator using Portable Blender EEVEE GPU + NVENC."""

    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        fps: int = 24,
        samples: int = 16,
        vrm_path: Optional[Path] = None,
    ):
        self.width = width
        self.height = height
        self.fps = fps
        self.samples = samples
        self.vrm_path = Path(vrm_path) if vrm_path else DEFAULT_VRM
        self.ffmpeg_exe = resolve_ffmpeg()

        if not BLENDER_EXE.exists():
            raise FileNotFoundError(
                f"Portable Blender not found at {BLENDER_EXE}. Run `python manhwa_3d_movie/setup_3d_engine.py` first."
            )
        if not self.vrm_path.exists():
            raise FileNotFoundError(
                f"3D Character VRM not found at {self.vrm_path}. Run `python manhwa_3d_movie/setup_3d_engine.py` first."
            )

    def render_3d_demo(
        self,
        project_dir: Path,
        output_mp4: Path,
        start_scene_id: Optional[str] = "scene_010",
        max_duration: float = 68.0,
        burn_subtitles: bool = True,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_dir = output_mp4.parent / "_work_3d"
        work_dir.mkdir(parents=True, exist_ok=True)

        manifest, beats = select_3d_beats(
            project_dir=project_dir,
            start_scene_id=start_scene_id,
            max_duration=max_duration,
            fps=self.fps,
        )
        total_dur = beats[-1].start_time + beats[-1].duration
        total_frames = sum(b.frame_count for b in beats)
        print(
            f"[3D Director] Prepared {len(beats)} 3D scenes ({total_dur:.1f}s, {total_frames} frames @ {self.fps} FPS) "
            f"for '{manifest.get('series')}' Ch.{manifest.get('chapter')}",
            flush=True,
        )

        # 1) Extract 3D Multi-Vowel Visemes (`a, i, u, e, o, amp`) per beat
        scenes_payload = []
        for b in beats:
            vis = extract_3d_visemes(b.audio_path, b.duration, fps=self.fps, ffmpeg_exe=self.ffmpeg_exe)
            # Pad or trim to exact quantized frame_count
            if len(vis) < b.frame_count:
                vis.extend([{"a": 0.0, "i": 0.0, "u": 0.0, "e": 0.0, "o": 0.0, "amp": 0.0}] * (b.frame_count - len(vis)))
            else:
                vis = vis[: b.frame_count]

            scenes_payload.append({
                "scene_id": b.scene_id,
                "speaker": b.speaker,
                "speaker_type": b.speaker_type,
                "energy": b.energy,
                "subtitle_text": b.subtitle_text,
                "visemes": vis,
            })

        # 2) Build Master Stereo Audio + ASS Movie Subtitles
        master_wav = work_dir / "master_3d_audio.wav"
        build_3d_master_audio(beats, master_wav, self.ffmpeg_exe)

        ass_path = work_dir / "subtitles_3d.ass"
        write_3d_cinema_ass(beats, ass_path, width=self.width, height=self.height)

        # 3) Write Job JSON & Run Headless GPU Blender EEVEE Stage
        raw_3d_mp4 = work_dir / "raw_eevee_3d.mp4"
        if raw_3d_mp4.exists():
            raw_3d_mp4.unlink()

        job_json = work_dir / "blender_3d_job.json"
        job_json.write_text(
            json.dumps({
                "fps": self.fps,
                "width": self.width,
                "height": self.height,
                "samples": self.samples,
                "vrm_path": str(self.vrm_path.resolve()),
                "raw_video_path": str(raw_3d_mp4.resolve()),
                "scenes": scenes_payload,
            }),
            encoding="utf-8",
        )

        stage_script = ROOT_3D / "blender_donghua_stage.py"
        blender_cmd = [
            str(BLENDER_EXE),
            "-b",
            "-noaudio",
            "--python", str(stage_script),
            "--",
            str(job_json),
        ]
        print("[3D Director] Launching Headless Blender EEVEE GPU Renderer...", flush=True)
        res = subprocess.run(blender_cmd, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Blender 3D render exited with code {res.returncode}")

        # Note: Blender FFMPEG appends frame range if filepath doesn't exist directly, find produced .mp4
        produced_mp4 = raw_3d_mp4
        if not produced_mp4.exists():
            cands = sorted(work_dir.glob("raw_eevee_3d*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not cands:
                raise FileNotFoundError(f"Blender finished but output MP4 not found in {work_dir}")
            produced_mp4 = cands[0]

        # 4) Final Cinema Widescreen Letterbox + ASS Subtitles + Master Soundtrack Mux via NVENC
        bar_h = int(round(self.height * 0.062))
        vf_parts = [
            f"drawbox=x=0:y=0:w=iw:h={bar_h}:color=black@1.0:t=fill",
            f"drawbox=x=0:y=ih-{bar_h}:w=iw:h={bar_h}:color=black@1.0:t=fill",
        ]
        if burn_subtitles and ass_path.exists():
            ass_esc = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
            vf_parts.append(f"ass='{ass_esc}'")

        mux_cmd = [
            self.ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel", "error",
            "-i", str(produced_mp4),
            "-i", str(master_wav),
            "-vf", ",".join(vf_parts),
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-cq", "19",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            str(output_mp4),
        ]
        print("[3D Director] Muxing 3D EEVEE video + master soundtrack + subtitles via NVENC...", flush=True)
        subprocess.run(mux_cmd, check=True)

        elapsed = time.perf_counter() - t0
        summary = {
            "output_mp4": str(output_mp4.resolve()),
            "resolution": f"{self.width}x{self.height}",
            "fps": self.fps,
            "duration_sec": round(total_dur, 2),
            "scenes_animated": len(beats),
            "total_frames": total_frames,
            "character_vrm": self.vrm_path.name,
            "render_time_sec": round(elapsed, 2),
        }
        print(f"[3D Director] DONE in {elapsed:.1f}s -> {output_mp4}", flush=True)
        return summary

