"""
Setup script for `manhwa_3d_movie`:
1. Downloads & extracts Portable Blender 3.6 LTS (`blender.exe`) into `manhwa_3d_movie/tools/blender`
   (100% isolated, zero system/registry changes, fast EEVEE GPU rendering on RTX 3050).
2. Downloads open-source rigged 3D anime humanoid `.vrm` models (full skeleton + 3D facial
   viseme/expression Shape Keys) into `manhwa_3d_movie/assets/characters/`.
"""

from __future__ import annotations

import json
import shutil
import urllib.request
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
TOOLS_DIR = ROOT / "tools"
BLENDER_DIR = TOOLS_DIR / "blender"
CHAR_DIR = ROOT / "assets" / "characters"

# Official Blender 3.6 LTS portable Windows x64 archive (fast global CDN mirrors + official fallback)
BLENDER_URLS = [
    "https://download.blender.org/release/Blender3.6/blender-3.6.18-windows-x64.zip",
    "https://ftp.nluug.nl/pub/graphics/blender/release/Blender3.6/blender-3.6.18-windows-x64.zip",
]


def _download_with_progress(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ManhwaStudio3D/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        read = 0
        last_pct = -10
        while True:
            chunk = resp.read(1024 * 512)
            if not chunk:
                break
            out.write(chunk)
            read += len(chunk)
            if total > 0:
                pct = int(read * 100 / total)
                if pct >= last_pct + 10:
                    print(f"    ... {pct}% ({read / (1024*1024):.1f} / {total / (1024*1024):.1f} MB)", flush=True)
                    last_pct = pct


def ensure_blender() -> Path:
    exe = BLENDER_DIR / "blender.exe"
    if exe.exists():
        print(f"[1/2] Portable Blender already ready: {exe}", flush=True)
        return exe

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = TOOLS_DIR / "blender_portable.zip"
    if zip_path.exists() and zip_path.stat().st_size < 300_000_000:
        zip_path.unlink(missing_ok=True)

    if not zip_path.exists():
        last_err = None
        for url in BLENDER_URLS:
            try:
                print(f"[1/2] Downloading Portable Blender 3.6 LTS from:\n      {url}", flush=True)
                _download_with_progress(url, zip_path)
                break
            except Exception as exc:
                print(f"      Mirror failed ({exc}), trying next...", flush=True)
                last_err = exc
                if zip_path.exists():
                    zip_path.unlink()
        else:
            raise RuntimeError(f"All Blender mirrors failed: {last_err}")

    print("[1/2] Extracting Portable Blender...", flush=True)
    tmp_extract = TOOLS_DIR / "_extract_tmp"
    if tmp_extract.exists():
        shutil.rmtree(tmp_extract)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(tmp_extract)

    # Move inner folder (`blender-3.6.18-windows-x64`) to `tools/blender`
    subdirs = [p for p in tmp_extract.iterdir() if p.is_dir()]
    if BLENDER_DIR.exists():
        shutil.rmtree(BLENDER_DIR)
    if len(subdirs) == 1 and (subdirs[0] / "blender.exe").exists():
        shutil.move(str(subdirs[0]), str(BLENDER_DIR))
        shutil.rmtree(tmp_extract, ignore_errors=True)
    else:
        shutil.move(str(tmp_extract), str(BLENDER_DIR))

    zip_path.unlink(missing_ok=True)
    print(f"      Blender ready at: {exe}", flush=True)
    return exe


def ensure_3d_characters() -> None:
    CHAR_DIR.mkdir(parents=True, exist_ok=True)
    protagonist_vrm = CHAR_DIR / "protagonist_male.vrm"
    if protagonist_vrm.exists() and protagonist_vrm.stat().st_size > 1_000_000:
        print(f"[2/2] 3D rigged character already cached: {protagonist_vrm}", flush=True)
        return

    print("[2/2] Discovering rigged male 3D anime characters from madjin/vrm-samples...", flush=True)
    candidates = []
    try:
        api_url = "https://api.github.com/repos/madjin/vrm-samples/git/trees/master?recursive=1"
        req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0 ManhwaStudio3D/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            tree = json.loads(resp.read().decode("utf-8")).get("tree", [])
        vrms = [item["path"] for item in tree if item.get("path", "").lower().endswith(".vrm")]
        print(f"      Found {len(vrms)} VRM models in repo: {vrms[:15]}", flush=True)
        # Prefer male VRoid / Orion / warrior models
        preferred_keywords = ("male", "boy", "man", "orion", "vroid", "knight", "samurai", "avatar")
        for kw in preferred_keywords:
            for p in vrms:
                pl = p.lower()
                if kw == "male" and "female" in pl:
                    continue
                if kw in pl:
                    url = "https://raw.githubusercontent.com/madjin/vrm-samples/master/" + urllib.request.quote(p)
                    if url not in candidates:
                        candidates.append(url)
        for p in vrms:
            url = "https://raw.githubusercontent.com/madjin/vrm-samples/master/" + urllib.request.quote(p)
            if url not in candidates:
                candidates.append(url)
    except Exception as exc:
        print(f"      GitHub tree lookup note: {exc}", flush=True)

    candidates.extend([
        "https://raw.githubusercontent.com/madjin/vrm-samples/master/Avatar_Orion.vrm",
        "https://raw.githubusercontent.com/pixiv/three-vrm/release/packages/three-vrm/examples/models/VRM1_Constraint_Twist_Sample.vrm",
    ])

    # Download top 2 character candidates so we can inspect & pick the best male protagonist
    downloaded = 0
    for url in candidates:
        fname = Path(urllib.request.unquote(url)).name
        dest = CHAR_DIR / fname
        try:
            print(f"      Downloading 3D character: {fname} ...", flush=True)
            _download_with_progress(url, dest)
            if dest.stat().st_size > 500_000:
                if not protagonist_vrm.exists():
                    shutil.copy2(dest, protagonist_vrm)
                downloaded += 1
                if downloaded >= 3:
                    break
        except Exception as exc:
            print(f"      Skipped {fname}: {exc}", flush=True)
            dest.unlink(missing_ok=True)

    if not protagonist_vrm.exists():
        raise RuntimeError("Could not download any 3D rigged character VRM model.")
    print(f"      3D character ready: {protagonist_vrm}", flush=True)


if __name__ == "__main__":
    ensure_blender()
    ensure_3d_characters()
