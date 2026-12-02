# Manhwa Animator (Standalone 2.5D + VFX + Lip-Sync Movie Lab)

Completely isolated inside `manhwa_animator/` so your production code in `src/manhwa_studio/` is **100% untouched**.

## What It Does
1. **Smart Cinema Panel Extraction (`panel_extractor.py`)**
   - Strips white webtoon gutters and splits stacked 2-box panels into sequential widescreen shots (`1920x1080`).
   - Protects speech bubbles from depth/mesh distortion.
2. **GPU 2.5D Multi-Plane Depth Parallax + Breathing (`depth_parallax.py`)**
   - Runs `Depth-Anything-V2-Small` in FP16 on your local RTX GPU.
   - Moves foreground characters and backgrounds at true 3D multi-plane speeds, adds organic chest/shoulder breathing, wind sway, and impact camera shake + RGB chromatic split.
3. **Audio-Driven Anime Lip-Sync & Eye-Blink (`lipsync_rig.py`)**
   - Extracts a 30 FPS speech-band syllable envelope from each scene's existing `actual_audio_path`.
   - Detects unmasked anime faces (`lbpcascade_animeface.xml` + skin verification) and animates `Closed` / `Half-Open` / `Open` / `Wide` 2D anime visemes + jaw motion + periodic eye blinks.
4. **GPU Procedural Anime VFX (`vfx_engine.py`)**
   - Anamorphic cinema bloom, floating dust/qi embers, radial action speed lines on enraged/impact beats, and voice-synced cyan Nano HUD pulses when `Nano` speaks.
5. **Cinema Soundtrack & Subtitles (`movie_director.py`)**
   - Mixes your existing character voices with auto-ducked suspense BGM + automatic impact/pulse SFX and encodes directly via `h264_nvenc`.

## Quick Start (Local GPU)

### 1. One-time model setup (already completed)
```powershell
.\.venv\Scripts\python.exe manhwa_animator\setup_models.py
```

### 2. Render 60s Nano Machine Movie Demo
```powershell
.\.venv\Scripts\python.exe -m manhwa_animator.run_demo
```
Output is saved to `manhwa_animator/outputs/nano_machine_60s_movie_demo.mp4`.

### 3. Render Any Other Series / Chapter / Duration
```powershell
# 60s Eleceed Chapter 1 demo from scene_001
.\.venv\Scripts\python.exe -m manhwa_animator.run_demo --project data/projects/eleceed/chapter_001 --start-scene first --duration 60 --output manhwa_animator/outputs/eleceed_60s_demo.mp4

# Full chapter movie render (pass a large duration like 9999)
.\.venv\Scripts\python.exe -m manhwa_animator.run_demo --project data/projects/nano_machine/chapter_001 --start-scene first --duration 9999 --output manhwa_animator/outputs/nano_ch01_full_movie.mp4
```

