r"""
CLI Runner for Manhwa 3D Movie Studio (True 3D CGI Donghua Animation Engine).

Usage:
  .\.venv\Scripts\python.exe -u -m manhwa_3d_movie.run_demo_3d
  .\.venv\Scripts\python.exe -u -m manhwa_3d_movie.run_demo_3d --width 1920 --height 1080 --samples 24
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from manhwa_3d_movie.movie_director_3d import Donghua3DMovieDirector


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a True 3D CGI Donghua Movie Demo on Local RTX GPU.")
    parser.add_argument(
        "--project",
        type=str,
        default="data/projects/nano_machine/chapter_002",
        help="Chapter project folder with scripts/scene_manifest.json and audio/",
    )
    parser.add_argument(
        "--start-scene",
        type=str,
        default="scene_010",
        help="Starting scene_id (default: scene_010). Pass 'first' to start at scene 1.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=68.0,
        help="Target demo duration in seconds (default: 68.0).",
    )
    parser.add_argument(
        "--character",
        type=str,
        default="",
        help="Optional path to custom rigged .vrm / .glb 3D character model.",
    )
    parser.add_argument("--width", type=int, default=1280, help="Render width (default: 1280, use 1920 for 1080p).")
    parser.add_argument("--height", type=int, default=720, help="Render height (default: 720, use 1080 for 1080p).")
    parser.add_argument("--fps", type=int, default=24, help="Cinema frame rate (default: 24).")
    parser.add_argument("--samples", type=int, default=16, help="EEVEE TAA samples (default: 16).")
    parser.add_argument(
        "--output",
        type=str,
        default="manhwa_3d_movie/outputs/nano_machine_3d_donghua_demo.mp4",
        help="Output MP4 path.",
    )
    parser.add_argument("--no-subtitles", action="store_true", help="Disable burnt-in cinema subtitles.")

    args = parser.parse_args()
    project_dir = (WORKSPACE_ROOT / args.project).resolve()
    output_mp4 = (WORKSPACE_ROOT / args.output).resolve()
    start_scene = None if args.start_scene.lower() in ("first", "none", "") else args.start_scene
    vrm_path = Path(args.character).resolve() if args.character else None

    director = Donghua3DMovieDirector(
        width=args.width,
        height=args.height,
        fps=args.fps,
        samples=args.samples,
        vrm_path=vrm_path,
    )
    summary = director.render_3d_demo(
        project_dir=project_dir,
        output_mp4=output_mp4,
        start_scene_id=start_scene,
        max_duration=args.duration,
        burn_subtitles=not args.no_subtitles,
    )
    print("\n=== 3D Render Summary ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

