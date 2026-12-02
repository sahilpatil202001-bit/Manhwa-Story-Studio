# Manhwa 3D Movie Studio (True 3D CGI Donghua Pipeline)

Completely isolated inside `manhwa_3d_movie/` so `src/manhwa_studio/` is **100% untouched**.

## Architecture (Soul Land / BTTH Style 3D Pipeline)

1. **Portable Blender 3.6 LTS EEVEE GPU Engine (`tools/blender/blender.exe`)**
   - Runs headlessly on your local NVIDIA RTX 3050 GPU with **EEVEE** (Screen-Space Reflections, Volumetric God-Rays, Ambient Occlusion, Anamorphic Bloom, Shallow Depth-of-Field, and Filmic High-Contrast color).
2. **Rigged 3D Humanoid Characters (`assets/characters/*.vrm` / `.glb`)**
   - Full 3D mesh + humanoid skeleton + 3D facial morph Shape Keys (`A`, `I`, `U`, `E`, `O` mouth visemes, `Blink`, `Angry`, `Surprised`, `Sorrow`).
   - Uses an exact world-space quaternion bone solver (`aim_bone_world`) so characters never freeze in T-pose—they perform full-body 3D martial acting (`impact_gasp`, `wounded_clutch`, `scanning_guard`, `nano_shock`, `enraged_roar`) with continuous torso breathing, head turns, and speaking hand gestures.
3. **3D Ancient Murim Pavilion Set & 3D Hologram/Qi VFX (`blender_donghua_stage.py`)**
   - Lacquered walnut plank floor with specular reflections, octagonal crimson pillars, glowing rice-paper shoji lattice walls, sleeping dais, martial-arts scroll shelf, Jian sword stand, flickering warm lanterns, and 3D floating dust motes.
   - **Nano 3D Hologram Rings:** 3 concentric cyan 3D rings + orbiting data nodes that spin around the protagonist and pulse with Nano's voice audio.
   - **Enraged Martial Qi Vortex:** Spiraling crimson-gold 3D Qi energy rings & dynamic point lights on enraged/impact beats.
4. **3D Multi-Vowel Lip-Sync & Cinema Multi-Cam (`audio_visemes.py`, `movie_director_3d.py`)**
   - Analyzes formant frequency bands of your Hindi voice audio (`scene_xxx.mp3`) at 24 FPS to drive 5 distinct 3D mouth Shape Keys (`A, I, U, E, O`).
   - Cuts dynamically across 6 3D cinema camera angles (`35mm` wide room shot, `48mm` 3D orbit, `54mm` cowboy waist shot, `72mm` shallow-DOF portrait close-up, `38mm` low hero angle, and `42mm` 360° Nano hologram orbit).

---

## Quick Start

### 1. Render 60s 3D Donghua Demo (720p fast preview or 1080p full HD)
```powershell
# Fast 720p @ 24 FPS render on RTX 3050
.\.venv\Scripts\python.exe -u -m manhwa_3d_movie.run_demo_3d

# Full 1080p Cinema Master quality
.\.venv\Scripts\python.exe -u -m manhwa_3d_movie.run_demo_3d --width 1920 --height 1080 --samples 24 --output manhwa_3d_movie/outputs/nano_3d_1080p.mp4
```

### 2. Customizing Your Movie Cast (100% Free)
You can drop **any** `.vrm` or rigged `.glb` character into `manhwa_3d_movie/assets/characters/` and pass `--character`:
- **VRoid Studio (Free on Steam/Web):** Design custom 3D anime/Murim characters (exact hair, scars, martial robes, eye colors) with built-in skeleton + `A/I/U/E/O` lip-sync blendshapes in minutes, export `.vrm`, and run:
  ```powershell
  .\.venv\Scripts\python.exe -u -m manhwa_3d_movie.run_demo_3d --character manhwa_3d_movie/assets/characters/cheon_yeo_woon.vrm
  ```
- **Free Colab Image-to-3D (`Hunyuan3D-2` / `TripoSR`):** Generate custom 3D props, weapons, monsters, or armor directly from reference images on Colab T4 and import them into the 3D stage.

