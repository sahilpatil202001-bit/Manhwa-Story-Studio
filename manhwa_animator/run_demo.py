r"""
CLI Runner for Manhwa Animator (Standalone 2.5D Parallax + Lip-Sync + Anime VFX Demo).

Usage examples:
  .\.venv\Scripts\python.exe -m manhwa_animator.run_demo
  .\.venv\Scripts\python.exe -m manhwa_animator.run_demo --project data/projects/eleceed/chapter_001 --start-scene scene_001 --duration 60
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure workspace root is importable without installing or touching `src/`
WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from manhwa_animator.movie_director import ManhwaMovieAnimator


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render a 2.5D Parallax + Anime VFX + Lip-Sync Movie Demo on Local GPU."
    )
    parser.add_argument(
        "--project",
        type=str,
        default="data/projects/nano_machine/chapter_002",
        help="Path to an existing chapter project containing scripts/scene_manifest.json, artwork/, and audio/",
    )
    parser.add_argument(
        "--start-scene",
        type=str,
        default="scene_010",
        help="Starting scene_id (e.g. scene_010 where Cheon Yeo-Woon wakes up & meets Nano). Pass 'first' for scene 1.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=68.0,
        help="Target demo length in seconds (default: 68.0 to capture full Nano awakening sequence).",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="manhwa_animator/outputs/nano_machine_60s_movie_demo.mp4",
        help="Output MP4 file path.",
    )
    parser.add_argument("--fps", type=int, default=30, help="Frame rate (default: 30).")
    parser.add_argument("--no-subtitles", action="store_true", help="Disable burnt-in cinema subtitles.")
    parser.add_argument("--no-bars", action="store_true", help="Disable 2.35:1 cinema widescreen bars.")

    args = parser.parse_args()

    project_dir = (WORKSPACE_ROOT / args.project).resolve()
    output_mp4 = (WORKSPACE_ROOT / args.output).resolve()
    start_scene = None if args.start_scene.lower() in ("first", "none", "") else args.start_scene

    animator = ManhwaMovieAnimator(width=1920, height=1080, fps=args.fps)
    summary = animator.render_demo(
        project_dir=project_dir,
        output_mp4=output_mp4,
        start_scene_id=start_scene,
        max_duration=args.duration,
        burn_subtitles=not args.no_subtitles,
        cinema_bars=not args.no_bars,
    )
    print("\n=== Render Summary ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

