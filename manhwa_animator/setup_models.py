"""
One-time downloader for lightweight local GPU models used by `manhwa_animator`.
Saves everything strictly inside `manhwa_animator/models/` so existing project code/caches are untouched.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from transformers import AutoImageProcessor, AutoModelForDepthEstimation


MODELS_DIR = Path(__file__).resolve().parent / "models"
DEPTH_DIR = MODELS_DIR / "depth_anything_v2_small"
CASCADE_PATH = MODELS_DIR / "lbpcascade_animeface.xml"

CASCADE_URL = (
    "https://raw.githubusercontent.com/nagadomi/lbpcascade_animeface/"
    "master/lbpcascade_animeface.xml"
)
HF_DEPTH_ID = "depth-anything/Depth-Anything-V2-Small-hf"


def ensure_models() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    if not CASCADE_PATH.exists():
        print(f"[1/2] Downloading anime face detector -> {CASCADE_PATH} ...")
        urllib.request.urlretrieve(CASCADE_URL, str(CASCADE_PATH))
        print("      Done.")
    else:
        print(f"[1/2] Anime face detector already cached: {CASCADE_PATH}")

    if not (DEPTH_DIR / "config.json").exists():
        print(f"[2/2] Downloading {HF_DEPTH_ID} (~95 MB) -> {DEPTH_DIR} ...")
        processor = AutoImageProcessor.from_pretrained(HF_DEPTH_ID)
        model = AutoModelForDepthEstimation.from_pretrained(HF_DEPTH_ID)
        DEPTH_DIR.mkdir(parents=True, exist_ok=True)
        processor.save_pretrained(str(DEPTH_DIR))
        model.save_pretrained(str(DEPTH_DIR))
        print("      Done.")
    else:
        print(f"[2/2] Depth model already cached: {DEPTH_DIR}")


if __name__ == "__main__":
    ensure_models()

