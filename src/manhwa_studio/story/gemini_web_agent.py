"""
Gemini Pro Web Auto-Agent for Manhwa Story Studio Pro.

Automates the ₹0 Unlimited Gemini Pro Web workflow:
1. Prepares the 4x5 numbered panel sheets (`sheet_01.jpg`, ...) and screenwriter prompt for a chapter.
2. Connects to a logged-in Google Chrome instance via Chrome DevTools Protocol (CDP port 9222)
   or launches a persistent Chrome profile at `.cache/chrome_gemini_profile` so the user only
   logs into Google once.
3. Opens https://gemini.google.com/app, uploads the numbered panel sheets, pastes the prompt,
   submits, waits for Gemini to finish streaming the response, and extracts the JSON screenplay.
4. Imports and saves `scene_manifest.json` + updates the CharacterRegistry for the chapter.
5. Loops cleanly across single chapters or a full range of chapters.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from manhwa_studio.ingestion.image_inspector import natural_sort_key
from manhwa_studio.ingestion.strip_slicer import slice_chapter_directory
from manhwa_studio.logging_config import get_logger
from manhwa_studio.schemas import SceneItem, SceneManifest
from manhwa_studio.story.character_registry import CharacterRegistry
from manhwa_studio.story.llm_title_generator import _extract_json_payload
from manhwa_studio.story.script_writer import save_scene_manifest
from manhwa_studio.utils.paths import safe_slug

logger = get_logger("manhwa_studio.gemini_web_agent")

DEFAULT_CDP_PORT = 9222
DEFAULT_ACCOUNT_PORTS = [9222, 9223, 9224, 9225]
GEMINI_APP_URL = "https://gemini.google.com/app"
_IMPORT_LOCK = threading.Lock()


def get_chrome_profile_dir(root_dir: Path, port: int = DEFAULT_CDP_PORT) -> Path:
    """Return the dedicated Chrome user-data-dir for a given CDP port/account."""
    if port == DEFAULT_CDP_PORT:
        return (root_dir / ".cache" / "chrome_gemini_profile").resolve()
    return (root_dir / ".cache" / f"chrome_gemini_profile_{port}").resolve()


def get_accounts_status(
    root_dir: Path,
    ports: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """Return running/profile status for configured Gemini Web Agent Chrome accounts."""
    target_ports = ports or list(DEFAULT_ACCOUNT_PORTS)
    statuses: List[Dict[str, Any]] = []
    for idx, port in enumerate(target_ports, start=1):
        prof = get_chrome_profile_dir(root_dir, port)
        statuses.append({
            "account_index": idx,
            "port": port,
            "running": is_cdp_port_open(port),
            "profile_exists": prof.exists(),
        })
    return statuses


def _try_claim_chapter(chap_dir: Path, owner_label: str, stale_sec: int = 1800) -> bool:
    """
    Atomically claim a chapter directory using an exclusive lockfile so no two
    accounts or concurrent processes ever work on the same chapter simultaneously.
    """
    chap_dir.mkdir(parents=True, exist_ok=True)
    lock_file = chap_dir / ".gemini_web_claim.lock"
    for _ in range(2):
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                payload = json.dumps({
                    "owner": owner_label,
                    "pid": os.getpid(),
                    "claimed_at": time.time(),
                })
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - lock_file.stat().st_mtime
                if age > stale_sec:
                    lock_file.unlink(missing_ok=True)
                    continue
            except Exception:
                pass
            return False
        except Exception:
            return False
    return False


def _release_chapter_claim(chap_dir: Path) -> None:
    """Release the chapter claim lockfile if present."""
    try:
        (chap_dir / ".gemini_web_claim.lock").unlink(missing_ok=True)
    except Exception:
        pass


def resolve_inbox_series_dir(series_name: str, series_slug: str, root_dir: Path) -> Path:
    """Locate the inbox folder for a series by name or slug."""
    direct = root_dir / "assets" / "inbox" / series_name
    if direct.exists():
        return direct
    inbox_root = root_dir / "assets" / "inbox"
    if inbox_root.is_dir():
        for entry in inbox_root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            cand_slug = safe_slug(entry.name.replace("_", " ").strip())
            if cand_slug == series_slug:
                return entry
    return direct


def find_chrome_executable() -> Optional[Path]:
    """Locate Google Chrome or Microsoft Edge executable on Windows/Linux/macOS."""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for c in candidates:
        if c and c.is_file():
            return c
    which_chrome = shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("msedge")
    return Path(which_chrome) if which_chrome else None


def get_cdp_websocket_url(port: int = DEFAULT_CDP_PORT) -> Optional[str]:
    """
    Query Chrome Remote Debugging `/json/version` (without trailing slash)
    and return the `webSocketDebuggerUrl` (`ws://127.0.0.1:9222/devtools/browser/...`).
    """
    for url in (f"http://127.0.0.1:{port}/json/version", f"http://localhost:{port}/json/version"):
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    ws_url = data.get("webSocketDebuggerUrl")
                    if ws_url:
                        return str(ws_url)
        except Exception:
            continue
    return None


def is_cdp_port_open(port: int = DEFAULT_CDP_PORT) -> bool:
    """Check whether Chrome Remote Debugging is reachable on localhost:port."""
    return get_cdp_websocket_url(port) is not None


def launch_chrome_debug_session(
    root_dir: Path,
    port: int = DEFAULT_CDP_PORT,
    open_url: str = GEMINI_APP_URL,
) -> Dict[str, Any]:
    """
    Launch a persistent Chrome window with `--remote-debugging-port=9222` using
    a dedicated profile folder (`.cache/chrome_gemini_profile`) so the user can
    stay logged into Gemini Pro permanently without conflicting with normal Chrome tabs.
    """
    if is_cdp_port_open(port):
        return {
            "ok": True,
            "already_running": True,
            "port": port,
            "message": f"Chrome Agent Browser is already running on port {port}.",
        }

    chrome_exe = find_chrome_executable()
    if not chrome_exe:
        return {
            "ok": False,
            "error": "Google Chrome executable not found on this machine.",
        }

    profile_dir = get_chrome_profile_dir(root_dir, port)
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(chrome_exe),
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        open_url,
    ]
    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )

    # Wait up to 8 seconds for CDP port to come alive
    ws_url = None
    for _ in range(16):
        time.sleep(0.5)
        ws_url = get_cdp_websocket_url(port)
        if ws_url:
            break

    return {
        "ok": True,
        "already_running": False,
        "port": port,
        "profile_dir": str(profile_dir),
        "message": f"Launched Chrome Agent Browser on port {port}. Log into gemini.google.com once if not already signed in!",
    }


def prepare_chapter_gemini_pack(
    root_dir: Path,
    series_slug: str,
    series_name: str,
    chapter: int,
) -> Dict[str, Any]:
    """
    Ingest/slice chapter panels if needed, build 4x5 numbered panel sheets
    (`sheet_01.jpg`, ...), and return the sheet paths + Gemini Pro prompt.
    """
    clean_series_name = re.sub(r"\s*\(\d+\s*ch\)\s*$", "", series_name, flags=re.IGNORECASE).strip()
    chap_dir = root_dir / "data" / "projects" / series_slug / f"chapter_{chapter:03d}"
    artwork_dir = chap_dir / "artwork"
    exts = {".jpg", ".jpeg", ".png", ".webp"}

    if not artwork_dir.exists() or not any(artwork_dir.glob("*.*")):
        inbox_series_dir = resolve_inbox_series_dir(clean_series_name, series_slug, root_dir)
        ch_folder = None
        if inbox_series_dir.exists():
            for cand in sorted(inbox_series_dir.iterdir(), key=natural_sort_key):
                if cand.is_dir() and not cand.name.startswith("."):
                    m_ch = re.search(r"(\d+)", cand.name)
                    if m_ch and int(m_ch.group(1)) == chapter:
                        ch_folder = cand
                        break
        if not ch_folder:
            raise FileNotFoundError(f"No artwork found in {chap_dir} or inbox for {clean_series_name} Ch.{chapter}.")
        slice_chapter_directory(ch_folder)
        artwork_dir.mkdir(parents=True, exist_ok=True)
        src_imgs = sorted(
            [p for p in ch_folder.iterdir() if p.is_file() and p.suffix.lower() in exts],
            key=natural_sort_key,
        )
        for idx, sp in enumerate(src_imgs, start=1):
            dst_name = f"panel_{idx:03d}{sp.suffix.lower()}"
            shutil.copy2(sp, artwork_dir / dst_name)

    panels = sorted(
        [p for p in artwork_dir.iterdir() if p.is_file() and p.suffix.lower() in exts],
        key=natural_sort_key,
    )
    if not panels:
        raise FileNotFoundError(f"No panel images found in {artwork_dir}")

    sheets_dir = chap_dir / "reports" / "gemini_pro_sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    for old in sheets_dir.glob("sheet_*.jpg"):
        old.unlink(missing_ok=True)

    cols, rows_per_sheet = 4, 5
    per_sheet = cols * rows_per_sheet
    cell_w, cell_h, hdr_h = 460, 620, 34
    try:
        font = ImageFont.truetype("arialbd.ttf", 20)
    except Exception:
        font = ImageFont.load_default()

    sheet_files: List[str] = []
    sheet_paths: List[Path] = []
    for s_idx in range(0, len(panels), per_sheet):
        chunk = panels[s_idx : s_idx + per_sheet]
        n_rows = (len(chunk) + cols - 1) // cols
        canvas = Image.new("RGB", (cols * cell_w, n_rows * (cell_h + hdr_h)), (18, 18, 24))
        draw = ImageDraw.Draw(canvas)
        for c_idx, p_path in enumerate(chunk):
            r_i, c_i = divmod(c_idx, cols)
            x0, y0 = c_i * cell_w, r_i * (cell_h + hdr_h)
            draw.rectangle([x0, y0, x0 + cell_w - 2, y0 + hdr_h], fill=(30, 41, 59))
            draw.text((x0 + 10, y0 + 6), p_path.name, fill=(56, 189, 248), font=font)
            try:
                with Image.open(p_path) as im:
                    im_rgb = im.convert("RGB")
                    im_rgb.thumbnail((cell_w - 8, cell_h - 8), Image.Resampling.LANCZOS)
                    px = x0 + (cell_w - im_rgb.size[0]) // 2
                    py = y0 + hdr_h + (cell_h - im_rgb.size[1]) // 2
                    canvas.paste(im_rgb, (px, py))
            except Exception:
                pass
        sheet_name = f"sheet_{(s_idx // per_sheet) + 1:02d}.jpg"
        out_sheet = sheets_dir / sheet_name
        canvas.save(out_sheet, "JPEG", quality=88)
        sheet_files.append(sheet_name)
        sheet_paths.append(out_sheet.resolve())

    reg = CharacterRegistry(clean_series_name)
    roster_hint = reg.format_roster_for_prompt()
    panel_names_csv = ", ".join(p.name for p in panels)
    prompt = (
        f"You are a top HUMAN Indian Modern Hinglish Manhwa Storyteller & YouTube Narrator (NOT an AI translator or news anchor).\n"
        f"Series: '{clean_series_name}' — Chapter {chapter} ({len(panels)} panels across {len(sheet_files)} attached numbered sheets).\n"
        f"{roster_hint}\n\n"
        f"TASK: Read ALL {len(panels)} panels in exact sequential order ({panel_names_csv}) and write a natural, human-sounding Modern Hinglish narration screenplay that feels like a real person telling an intense story to a friend.\n"
        f"RULES:\n"
        f"1. Output STRICTLY valid JSON (no commentary outside JSON) with keys: title, hindi_hook, scenes.\n"
        f"2. HUMAN-LIKE CONVERSATIONAL RHYTHM (ZERO AI-SOUNDING PROSE):\n"
        f"   - VARY YOUR SENTENCE LENGTHS! Mix ultra-short 2-5 word punchy beats ('पर एक सेकंड...', 'सब कुछ शांत हो गया।', 'और फिर — खेल खत्म!') with medium conversational sentences. NEVER write every panel in the same robotic 15-word formula.\n"
        f"   - USE NATURAL PAUSES & EMPHASIS: Use '...' for a suspenseful human breath/pause before a twist or reveal, and '—' for a sharp dramatic pivot (e.g. 'सबको लगा वो हार गया... लेकिन उसकी आंखों में डर नहीं, एक ठंडी मुस्कान थी।').\n"
        f"   - TALK LIKE A REAL STORYTELLER: Use natural spoken connectors ('अब ध्यान से देखो,', 'यहीं पर असली गेम पलटता है,', 'सोचो ज़रा,', 'और तभी...') so the script flows seamlessly from panel to panel.\n"
        f"   - STRICTLY BAN AI CLICHÉS & FAKE TTS SOUNDS: NEVER write robotic lines like 'यह कोई मामूली लड़ाई नहीं थी, बल्कि...', 'चारों तरफ गूंज रही थी', 'चिंगारियां आसमान छू रही थीं', or literal text laughs/groans like 'हेहेहे!', 'हाहाहा!', 'आह!', 'उह!' (TTS reads those like a robot).\n"
        f"3. NATURAL MODERN HINGLISH (100% DEVANAGARI SCRIPT, NO SHUDDH TEXTBOOK HINDI):\n"
        f"   - Mix everyday spoken Hindi with common modern English words written in Devanagari phonetics (पावर, अटैक, डिफेंस, लेवल, सिस्टम, मास्टर, बॉस, प्लान, सीक्रेट, डेंजर, फाइट, ट्रेनिंग, स्किल, टीम, रैंक, मिशन, टारगेट, रिएक्शन, कंट्रोल, टाइमिंग, शॉक, टेंशन, एनर्जी, स्पीड, सीन, ट्विस्ट, रिस्क, स्मार्ट, स्ट्रॉन्ग, सिचुएशन, प्रॉब्लम).\n"
        f"   - STRICTLY AVOID heavy Sanskritized/bookish Hindi ('प्रहार', 'अवलोकन', 'कदाचित', 'प्रतीक्षा', 'भविष्यवाणी', 'रहस्यमयी', 'विनाशकारी', 'षड्यंत्र', 'आंतरिक ऊर्जा', 'युद्ध कौशल', 'मंजर', 'सन्नाटा', 'अतीत की उस भयानक रात में').\n"
        f"   - Keep the tone modern, engaging, and classy (no cheap tapori slang like 'अबे', 'बे', 'बवाल', 'कांड', 'फाड़ू').\n"
        f"4. VOICE ACTING & PROSODY METADATA FOR EVERY SCENE:\n"
        f"   - Each item in 'scenes' MUST have:\n"
        f"     * suggested_panel: exact filename like '{panels[0].name}'\n"
        f"     * speaker: exact character name or 'Narrator'\n"
        f"     * speaker_gender: 'male', 'female', or 'narrator'\n"
        f"     * scene_purpose: 'hook', 'dialogue', 'action', 'reveal', 'commentary', 'climax', 'cliffhanger', or 'verdict'\n"
        f"     * delivery_tone: 'conversational', 'intense', 'suspense', 'cold', 'shocked', 'emotional', 'playful', 'epic', or 'whisper'\n"
        f"     * speech_speed: number from 0.88 (slow heavy suspense/reveal) to 1.08 (fast intense action); default 1.0\n"
        f"     * pause_after_ms: integer milliseconds of breathing room after the line (80 for fast action cut, 180-220 normal, 360-450 after a big reveal or cliffhanger)\n"
        f"     * emphasis_words: array of 1-3 key words from hindi_text that the narrator should emphasize\n"
        f"     * hindi_text: natural spoken Modern Hinglish line(s) with human pauses ('...', '—', ',') and zero robotic filler\n"
        f"     * motion_preset: 'pan_down', 'pan_up', 'slow_zoom_in', or 'slow_zoom_out'\n"
        f"5. TRANSFORMATIVE COMMENTARY (REQUIRED): Don't just translate bubbles verbatim. Blend storytelling with at least 3-4 sharp 'commentary'/'verdict' beats explaining why a move is genius or dangerous, plus a punchy cliffhanger/verdict at the end.\n"
        f"6. Cover EVERY panel cleanly in order from {panels[0].name} to {panels[-1].name}.\n"
        f"7. Return ONLY the JSON object:\n"
        f'{{"title": "...", "hindi_hook": "...", "scenes": [{{"suggested_panel": "{panels[0].name}", "speaker": "Narrator", "speaker_gender": "narrator", "scene_purpose": "hook", "delivery_tone": "suspense", "speech_speed": 0.94, "pause_after_ms": 340, "emphasis_words": ["..."], "hindi_text": "...", "motion_preset": "slow_zoom_in"}}]}}'
    )

    return {
        "ok": True,
        "series_slug": series_slug,
        "series_name": clean_series_name,
        "chapter": chapter,
        "sheets_dir": str(sheets_dir.relative_to(root_dir)).replace("\\", "/"),
        "sheet_files": sheet_files,
        "sheet_paths": [str(p) for p in sheet_paths],
        "panel_count": len(panels),
        "prompt": prompt,
    }


def _escape_inner_quotes_and_controls(txt: str) -> str:
    """
    Repair unescaped double quotes and literal control characters inside JSON strings
    using a lightweight character state machine.
    """
    out: List[str] = []
    in_string = False
    escaped = False
    n = len(txt)

    def _next_non_ws(start: int) -> Tuple[str, int]:
        j = start
        while j < n and txt[j] in " \t\r\n":
            j += 1
        return (txt[j], j) if j < n else ("", n)

    for i, ch in enumerate(txt):
        if in_string:
            if escaped:
                out.append(ch)
                escaped = False
                continue
            if ch == "\\":
                out.append(ch)
                escaped = True
                continue
            if ch == "\n":
                out.append("\\n")
                continue
            if ch == "\r":
                out.append("\\r")
                continue
            if ch == "\t":
                out.append("\\t")
                continue
            if ch == '"':
                nxt, nxt_idx = _next_non_ws(i + 1)
                if nxt in ("", "}", "]", ":"):
                    in_string = False
                    out.append(ch)
                elif nxt == '"' and "\n" in txt[i + 1 : nxt_idx]:
                    if re.match(r'"[^"\n]+"\s*:', txt[nxt_idx:]):
                        in_string = False
                        out.append(ch)
                    else:
                        out.append('\\"')
                elif nxt == ",":
                    after_comma, _ = _next_non_ws(nxt_idx + 1)
                    if after_comma in ("", '"', "}", "]", "{", "[", "-") or after_comma.isdigit() or after_comma in ("t", "f", "n"):
                        in_string = False
                        out.append(ch)
                    else:
                        out.append('\\"')
                else:
                    out.append('\\"')
                continue
            out.append(ch)
        else:
            if ch == '"':
                in_string = True
            out.append(ch)

    return "".join(out)


def _repair_and_parse_gemini_json(raw_text: str) -> Any:
    """
    Parse Gemini Web JSON output, repairing common LLM formatting glitches such as
    unescaped inner quotes, missing commas between properties/objects, trailing commas,
    or truncated trailing scenes.
    """
    try:
        return _extract_json_payload(raw_text)
    except Exception as first_exc:
        txt = (raw_text or "").strip()
        if not txt:
            raise first_exc

        # Strip markdown fences and leading/trailing prose
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```\s*$", "", txt)
        first_brace = txt.find("{")
        first_bracket = txt.find("[")
        starts = [idx for idx in (first_brace, first_bracket) if idx != -1]
        if starts:
            txt = txt[min(starts):]

        repaired = _escape_inner_quotes_and_controls(txt)
        repaired = re.sub(r",\s*([\]}])", r"\1", repaired)
        repaired = re.sub(r"\}\s*\{", "}, {", repaired)
        repaired = re.sub(r'(["\d\]\}elEL])\s*\n(\s*"[^"\n]+"\s*:)', r"\1,\n\2", repaired)

        try:
            return json.loads(repaired)
        except Exception:
            # Salvage complete scene objects if the tail of the JSON was truncated
            m_scenes = re.search(r'"scenes"\s*:\s*\[', repaired)
            if m_scenes:
                salvaged: List[Dict[str, Any]] = []
                i = m_scenes.end()
                n = len(repaired)
                depth = 0
                obj_start = -1
                in_str = False
                esc = False
                while i < n:
                    c = repaired[i]
                    if in_str:
                        if esc:
                            esc = False
                        elif c == "\\":
                            esc = True
                        elif c == '"':
                            in_str = False
                    else:
                        if c == '"':
                            in_str = True
                        elif c == "{":
                            if depth == 0:
                                obj_start = i
                            depth += 1
                        elif c == "}":
                            if depth > 0:
                                depth -= 1
                                if depth == 0 and obj_start != -1:
                                    chunk = repaired[obj_start : i + 1]
                                    try:
                                        obj = json.loads(chunk)
                                        if isinstance(obj, dict):
                                            salvaged.append(obj)
                                    except Exception:
                                        pass
                                    obj_start = -1
                        elif c == "]" and depth == 0:
                            break
                    i += 1
                if salvaged:
                    m_title = re.search(r'"title"\s*:\s*"((?:\\.|[^"\\])*)"', repaired)
                    title = ""
                    if m_title:
                        try:
                            title = json.loads(f'"{m_title.group(1)}"')
                        except Exception:
                            title = m_title.group(1)
                    return {"title": title, "scenes": salvaged}
            raise first_exc


def import_chapter_gemini_json(
    root_dir: Path,
    series_slug: str,
    series_name: str,
    chapter: int,
    raw_json_text: str,
) -> Dict[str, Any]:
    """
    Parse Gemini Pro's JSON output, resolve characters into CharacterRegistry,
    and save `scene_manifest.json` + `project.yaml`.
    """
    clean_series_name = re.sub(r"\s*\(\d+\s*ch\)\s*$", "", series_name, flags=re.IGNORECASE).strip()
    parsed = _repair_and_parse_gemini_json(raw_json_text)
    scenes_raw = parsed if isinstance(parsed, list) else (parsed.get("scenes", []) if isinstance(parsed, dict) else [])
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise ValueError("No 'scenes' array found in Gemini JSON response.")

    chap_dir = root_dir / "data" / "projects" / series_slug / f"chapter_{chapter:03d}"
    artwork_dir = chap_dir / "artwork"
    exts = {".jpg", ".jpeg", ".png", ".webp"}

    if not artwork_dir.exists() or not any(artwork_dir.glob("*.*")):
        prepare_chapter_gemini_pack(root_dir, series_slug, clean_series_name, chapter)

    avail_panels = (
        [
            p.name
            for p in sorted(
                [p for p in artwork_dir.iterdir() if p.is_file() and p.suffix.lower() in exts],
                key=natural_sort_key,
            )
        ]
        if artwork_dir.exists()
        else []
    )
    avail_set = set(avail_panels)
    panel_by_num: Dict[int, str] = {}
    for ap in avail_panels:
        m_num = re.search(r"(\d+)", ap)
        if m_num:
            panel_by_num[int(m_num.group(1))] = ap

    with _IMPORT_LOCK:
        reg = CharacterRegistry(clean_series_name)
        scene_items: List[SceneItem] = []
        for idx, sc in enumerate(scenes_raw, start=1):
            if not isinstance(sc, dict):
                continue
            panel = str(sc.get("suggested_panel") or sc.get("image_file") or "").strip()
            if panel not in avail_set and avail_panels:
                m_p = re.search(r"(\d+)", panel)
                if m_p and int(m_p.group(1)) in panel_by_num:
                    panel = panel_by_num[int(m_p.group(1))]
                else:
                    panel = avail_panels[min(idx - 1, len(avail_panels) - 1)]
            hindi_txt = str(sc.get("hindi_text") or sc.get("narration_text") or sc.get("dialogue") or "").strip()
            if not hindi_txt:
                continue
            spk = str(sc.get("speaker") or "Narrator").strip()
            gender = str(sc.get("speaker_gender") or ("narrator" if spk.lower() == "narrator" else "male")).strip().lower()
            if spk.lower() != "narrator":
                p_file = (artwork_dir / panel) if panel else None
                prof = reg.resolve_or_confirm_character(
                    spk,
                    panel_path=p_file,
                    dialogue_text=hindi_txt,
                    allow_gemini=False,
                )
                if prof:
                    spk = prof.canonical_name
                    gender = prof.gender
            motion = str(sc.get("motion_preset") or ("pan_down" if idx % 2 == 0 else "pan_up")).strip()
            if motion not in ("static", "slow_zoom_in", "slow_zoom_out", "pan_up", "pan_down", "pan_left", "pan_right"):
                motion = "pan_down"
            raw_tone = sc.get("delivery_tone")
            delivery_tone = str(raw_tone).strip().lower() if raw_tone else None
            raw_speed = sc.get("speech_speed")
            try:
                speech_speed = max(0.82, min(1.18, float(raw_speed))) if raw_speed is not None else None
            except Exception:
                speech_speed = None
            raw_pause = sc.get("pause_after_ms")
            try:
                pause_after_ms = max(40, min(900, int(raw_pause))) if raw_pause is not None else None
            except Exception:
                pause_after_ms = None
            raw_emph = sc.get("emphasis_words")
            emphasis_words = [str(w).strip() for w in raw_emph if str(w).strip()] if isinstance(raw_emph, list) else []
            est_dur = max(2.6, round(len(hindi_txt.split()) * 0.42 + 0.6, 2))
            scene_items.append(
                SceneItem(
                    scene_id=f"scene_{len(scene_items) + 1:03d}",
                    scene_purpose=str(sc.get("scene_purpose") or "dialogue"),
                    duration=est_dur,
                    image_file=panel,
                    motion_preset=motion,
                    speaker=spk,
                    speaker_gender=gender,
                    delivery_tone=delivery_tone,
                    speech_speed=speech_speed,
                    pause_after_ms=pause_after_ms,
                    emphasis_words=emphasis_words,
                    narration_text=hindi_txt,
                    subtitle_text=hindi_txt,
                    supporting_panel_ids=[panel] if panel else [],
                    verification_notes="Auto-Imported via Gemini Pro Web Agent (0 API cost)",
                )
            )

    if not scene_items:
        raise ValueError("Parsed JSON had 0 valid scenes with hindi_text.")

    title = str((parsed.get("title") if isinstance(parsed, dict) else "") or f"{clean_series_name} Chapter {chapter}").strip()
    manifest = SceneManifest(
        series=clean_series_name,
        chapter=chapter,
        title=title,
        target_duration=round(sum(s.duration for s in scene_items), 1),
        scenes=scene_items,
        approved_by_user=True,
    )
    scripts_dir = chap_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = scripts_dir / "scene_manifest.json"
    save_scene_manifest(manifest, manifest_path)

    # Also save raw response in reports for auditability
    raw_report = chap_dir / "reports" / "gemini_web_last_response.json"
    raw_report.parent.mkdir(parents=True, exist_ok=True)
    raw_report.write_text(raw_json_text, encoding="utf-8")

    proj_yaml = chap_dir / "project.yaml"
    if not proj_yaml.exists():
        proj_yaml.write_text(
            f"project:\n  series: {clean_series_name}\n  chapter: {chapter}\n  title: {title}\n",
            encoding="utf-8",
        )

    return {
        "ok": True,
        "scene_count": len(scene_items),
        "title": title,
        "manifest_path": str(manifest_path.relative_to(root_dir)).replace("\\", "/"),
    }


def _upload_files_to_gemini_page(page: Any, file_paths: List[str], log_fn: Callable[[str], None]) -> None:
    """
    Upload multiple sheet images into the Gemini web chat input.
    Handles direct `<input type="file">`, hidden file inputs, or the `+` upload menu button.
    """
    log_fn(f"Uploading {len(file_paths)} numbered sheet image(s) to Gemini Web...")

    # Strategy 1: If a file input already exists in the DOM, set files directly
    file_inputs = page.locator('input[type="file"]')
    if file_inputs.count() > 0:
        try:
            file_inputs.first.set_input_files(file_paths, timeout=10000)
            time.sleep(2.0)
            return
        except Exception as e:
            log_fn(f"Direct file input failed ({e}), trying upload menu button...")

    # Strategy 2: Click the '+' / 'Add files' / 'Upload image' button and intercept filechooser
    plus_selectors = [
        'button[aria-label*="Upload" i]',
        'button[aria-label*="Add" i]',
        'button[aria-label*="Insert" i]',
        'button[aria-label*="फाइल" i]',
        'button.upload-card-button',
        'uploader button',
        '[data-test-id*="upload" i]',
    ]
    menu_item_selectors = [
        'button:has-text("Upload files")',
        'button:has-text("Upload image")',
        'div[role="menuitem"]:has-text("Upload")',
        '[aria-label*="Upload files" i]',
        '[aria-label*="Upload image" i]',
        'li:has-text("Upload")',
    ]

    for sel in plus_selectors:
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            try:
                # Sometimes clicking '+' directly opens filechooser, or opens a menu with 'Upload files'
                try:
                    with page.expect_file_chooser(timeout=3500) as fc_info:
                        loc.first.click()
                    fc_info.value.set_files(file_paths)
                    time.sleep(2.0)
                    return
                except Exception:
                    # Check if a menu opened or a file input was injected into DOM
                    if page.locator('input[type="file"]').count() > 0:
                        page.locator('input[type="file"]').first.set_input_files(file_paths, timeout=10000)
                        time.sleep(2.0)
                        return
                    for m_sel in menu_item_selectors:
                        m_loc = page.locator(m_sel)
                        if m_loc.count() > 0 and m_loc.first.is_visible():
                            with page.expect_file_chooser(timeout=6000) as fc_info:
                                m_loc.first.click()
                            fc_info.value.set_files(file_paths)
                            time.sleep(2.0)
                            return
            except Exception as err:
                log_fn(f"Upload button attempt ({sel}) notice: {err}")

    # Strategy 3: Dispatch synthetic paste / DataTransfer drop of images onto the rich-textarea
    log_fn("Using DataTransfer drag-and-drop injection for sheet images...")
    file_payloads = []
    import base64
    for fp in file_paths:
        p = Path(fp)
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        file_payloads.append({"name": p.name, "b64": b64, "mime": "image/jpeg"})

    page.evaluate(
        """(files) => {
            const dt = new DataTransfer();
            for (const f of files) {
                const byteChars = atob(f.b64);
                const byteNumbers = new Array(byteChars.length);
                for (let i = 0; i < byteChars.length; i++) {
                    byteNumbers[i] = byteChars.charCodeAt(i);
                }
                const byteArray = new Uint8Array(byteNumbers);
                const fileObj = new File([byteArray], f.name, { type: f.mime });
                dt.items.add(fileObj);
            }
            const target = document.querySelector('rich-textarea, [contenteditable="true"], textarea') || document.body;
            const pasteEvent = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
            target.dispatchEvent(pasteEvent);
            const dropEvent = new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt });
            target.dispatchEvent(dropEvent);
        }""",
        file_payloads,
    )
    time.sleep(2.5)


def _enter_prompt_and_submit(page: Any, prompt: str, log_fn: Callable[[str], None]) -> None:
    """Fill the prompt into Gemini Web's chat box and click Send."""
    editor_selectors = [
        'rich-textarea div[contenteditable="true"]',
        'div.ql-editor[contenteditable="true"]',
        'div[role="textbox"][contenteditable="true"]',
        'div[contenteditable="true"]',
        'textarea',
    ]
    editor = None
    for sel in editor_selectors:
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            editor = loc.first
            break

    if editor is None:
        raise RuntimeError("Could not find Gemini Web chat input box. Make sure you are signed into gemini.google.com/app!")

    editor.click()
    time.sleep(0.3)

    # Insert text cleanly via execCommand / clipboard paste so large prompts enter instantaneously
    page.evaluate(
        """(text) => {
            const el = document.querySelector('rich-textarea div[contenteditable="true"], div.ql-editor[contenteditable="true"], div[role="textbox"][contenteditable="true"], div[contenteditable="true"], textarea');
            if (!el) return false;
            el.focus();
            if (el.tagName === 'TEXTAREA') {
                el.value = text;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                return true;
            }
            document.execCommand('selectAll', false, null);
            document.execCommand('insertText', false, text);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            return true;
        }""",
        prompt,
    )
    time.sleep(1.0)

    # Wait briefly if images are still finishing upload spinner (send button disabled)
    send_selectors = [
        'button.send-button',
        'button[aria-label*="Send message" i]',
        'button[aria-label*="Send" i]',
        'button[aria-label*="Submit" i]',
        'button[mattooltip*="Send" i]',
    ]

    log_fn("Waiting for image upload to settle & clicking Send...")
    sent = False
    for attempt in range(90):  # up to 45 seconds for image thumbnails to finish uploading
        for s_sel in send_selectors:
            btn = page.locator(s_sel)
            if btn.count() > 0 and btn.first.is_visible():
                aria_disabled = btn.first.get_attribute("aria-disabled")
                is_disabled = btn.first.is_disabled() or (aria_disabled == "true")
                if not is_disabled:
                    btn.first.click()
                    sent = True
                    break
        if sent:
            break
        time.sleep(0.5)

    if not sent:
        # Fallback: press Enter inside the editor
        editor.press("Enter")

    # Verify submission actually started (editor cleared or generation started)
    for _ in range(8):
        time.sleep(0.75)
        submitted_ok = page.evaluate(
            """() => {
                const ed = document.querySelector('rich-textarea div[contenteditable="true"], div.ql-editor[contenteditable="true"], div[role="textbox"][contenteditable="true"], div[contenteditable="true"], textarea');
                const edText = ed ? ((ed.value !== undefined ? ed.value : ed.innerText) || '').trim() : '';
                const stopBtns = Array.from(document.querySelectorAll('button[aria-label*="Stop" i], .stop-button')).filter(b => b.offsetParent !== null);
                return edText.length < 20 || stopBtns.length > 0;
            }"""
        )
        if submitted_ok:
            break
        # Retry clicking Send or pressing Enter if prompt is still sitting in editor
        retried = False
        for s_sel in send_selectors:
            btn = page.locator(s_sel)
            if btn.count() > 0 and btn.first.is_visible():
                aria_disabled = btn.first.get_attribute("aria-disabled")
                if not (btn.first.is_disabled() or aria_disabled == "true"):
                    btn.first.click()
                    retried = True
                    break
        if not retried:
            editor.press("Enter")

    log_fn("Prompt & sheets submitted to Gemini Pro Web! Waiting for JSON screenplay response...")


def _wait_for_gemini_json_response(
    page: Any,
    initial_response_count: int,
    timeout_sec: int = 360,
    log_fn: Callable[[str], None] = print,
) -> str:
    """
    Poll the Gemini conversation DOM until streaming completes and a valid JSON
    object containing `"scenes"` is present in the latest response.
    """
    t0 = time.time()
    last_text = ""
    stable_ticks = 0
    next_log_at = 10

    while time.time() - t0 < timeout_sec:
        time.sleep(2.0)

        state = page.evaluate(
            """(initCount) => {
                // Gather all model response containers or code blocks
                const responses = Array.from(document.querySelectorAll(
                    'model-response, message-content, .model-response-text, .response-container, [data-message-author-role="model"]'
                ));
                const codeBlocks = Array.from(document.querySelectorAll('pre code, code, pre'));
                const stopBtns = Array.from(document.querySelectorAll(
                    'button[aria-label*="Stop" i], .stop-button'
                )).filter(b => b.offsetParent !== null);

                let candidateText = "";
                if (responses.length > initCount && responses.length > 0) {
                    candidateText = responses[responses.length - 1].innerText || "";
                }
                // Also inspect the latest code block if it looks like our JSON
                for (let i = codeBlocks.length - 1; i >= 0; i--) {
                    const t = codeBlocks[i].innerText || "";
                    if (t.includes('"scenes"') && t.includes('"suggested_panel"')) {
                        candidateText = t;
                        break;
                    }
                }
                return {
                    responseCount: responses.length,
                    isGenerating: stopBtns.length > 0,
                    text: candidateText
                };
            }""",
            initial_response_count,
        )

        curr_text = (state.get("text") or "").strip()
        is_generating = bool(state.get("isGenerating"))

        if curr_text == last_text and not is_generating:
            stable_ticks += 1
        else:
            stable_ticks = 0
            last_text = curr_text

        # Check if we have a complete valid JSON containing "scenes"
        if curr_text and '"scenes"' in curr_text:
            try:
                parsed = _extract_json_payload(curr_text)
                scenes = parsed if isinstance(parsed, list) else (parsed.get("scenes") if isinstance(parsed, dict) else None)
                if isinstance(scenes, list) and len(scenes) > 0:
                    log_fn(f"Received complete JSON screenplay with {len(scenes)} scenes ({int(time.time() - t0)}s)!")
                    return curr_text
            except Exception:
                # If generation has completely stopped, try resilient JSON repair
                if not is_generating and stable_ticks >= 2:
                    try:
                        parsed = _repair_and_parse_gemini_json(curr_text)
                        scenes = parsed if isinstance(parsed, list) else (parsed.get("scenes") if isinstance(parsed, dict) else None)
                        if isinstance(scenes, list) and len(scenes) > 0:
                            log_fn(f"Received & repaired JSON screenplay with {len(scenes)} scenes ({int(time.time() - t0)}s)!")
                            return curr_text
                    except Exception:
                        pass

        # If Gemini completely stopped generating for 12s+ and response is unusable, fail fast so caller can retry
        if not is_generating and stable_ticks >= 6 and int(time.time() - t0) >= 20:
            if not curr_text:
                raise ValueError("Gemini Pro Web stopped generating with 0 chars received (prompt may not have submitted or rate-limited).")
            raise ValueError(f"Gemini Pro Web finished generating ({len(curr_text)} chars) but did not produce valid JSON scenes.")

        elapsed = int(time.time() - t0)
        if elapsed >= next_log_at:
            mode_label = "thinking/writing" if is_generating else "waiting"
            log_fn(f"  ...Gemini Pro is {mode_label} screenplay ({elapsed}s elapsed, {len(curr_text)} chars received)...")
            next_log_at += 10

    # Final attempt after timeout
    if last_text and '"scenes"' in last_text:
        return last_text
    raise TimeoutError(f"Timed out after {timeout_sec}s waiting for Gemini Pro Web JSON response.")


def _run_account_worker(
    worker_idx: int,
    port: int,
    root_dir: Path,
    series_slug: str,
    clean_series_name: str,
    total_chapters: int,
    chapter_queue: "deque[int]",
    queue_lock: threading.Lock,
    results: List[Dict[str, Any]],
    results_lock: threading.Lock,
    eff_min: float,
    eff_max: float,
    skip_existing: bool,
    timeout_sec: int,
    log_fn: Callable[[str], None],
) -> None:
    """Worker loop for a single Chrome account/port pulling unclaimed chapters."""
    from playwright.sync_api import sync_playwright

    acc_tag = f"[Acc#{worker_idx} :{port}]"

    ws_endpoint = get_cdp_websocket_url(port)
    if not ws_endpoint:
        log_fn(f"{acc_tag} Chrome Agent Browser not detected on port {port}; launching persistent Chrome session...")
        launch_res = launch_chrome_debug_session(root_dir, port=port)
        if not launch_res.get("ok"):
            raise RuntimeError(f"{acc_tag} {launch_res.get('error') or 'Failed to launch Chrome Debug Browser.'}")
        for _ in range(16):
            ws_endpoint = get_cdp_websocket_url(port)
            if ws_endpoint:
                break
            time.sleep(0.5)

    profile_dir = get_chrome_profile_dir(root_dir, port)
    chrome_exe = find_chrome_executable()

    with sync_playwright() as p:
        if ws_endpoint:
            log_fn(f"{acc_tag} Connecting Playwright to Chrome via WebSocket ({ws_endpoint}) ...")
            browser = p.chromium.connect_over_cdp(ws_endpoint)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
        else:
            log_fn(f"{acc_tag} Launching persistent Chrome profile ({profile_dir}) ...")
            profile_dir.mkdir(parents=True, exist_ok=True)
            launch_kwargs: Dict[str, Any] = {
                "user_data_dir": str(profile_dir),
                "headless": False,
                "args": [
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-blink-features=AutomationControlled",
                ],
                "ignore_default_args": ["--enable-automation"],
            }
            if chrome_exe:
                launch_kwargs["executable_path"] = str(chrome_exe)
            context = p.chromium.launch_persistent_context(**launch_kwargs)

        page = None
        for pg in context.pages:
            if "gemini.google.com" in (pg.url or ""):
                page = pg
                break
        if page is None:
            page = context.new_page()
            page.goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=45000)
            time.sleep(3.0)

        for wait_login in range(60):
            has_editor = page.locator(
                'rich-textarea div[contenteditable="true"], div.ql-editor[contenteditable="true"], div[role="textbox"][contenteditable="true"], textarea'
            ).count() > 0
            if has_editor:
                break
            if wait_login == 0:
                log_fn(f"{acc_tag} Waiting for Gemini Web chat box (sign into Google in this Chrome window if needed)...")
            time.sleep(2.0)

        while True:
            with queue_lock:
                if not chapter_queue:
                    break
                ch = chapter_queue.popleft()
                remaining_after_pop = len(chapter_queue)

            chap_dir = root_dir / "data" / "projects" / series_slug / f"chapter_{ch:03d}"
            manifest_file = chap_dir / "scripts" / "scene_manifest.json"
            if skip_existing and manifest_file.exists():
                log_fn(f"{acc_tag} Skipping {clean_series_name} Ch.{ch} (scene_manifest.json already exists).")
                with results_lock:
                    results.append({"chapter": ch, "account_port": port, "status": "skipped", "reason": "already_exists"})
                continue

            if not _try_claim_chapter(chap_dir, acc_tag):
                log_fn(f"{acc_tag} Skipping {clean_series_name} Ch.{ch} (already claimed by another account/process).")
                with results_lock:
                    results.append({"chapter": ch, "account_port": port, "status": "skipped", "reason": "claimed_by_other"})
                continue

            log_fn(f"\n============================================================")
            log_fn(f"{acc_tag} Processing {clean_series_name} — Chapter {ch} ({total_chapters - remaining_after_pop}/{total_chapters})")
            log_fn(f"============================================================")

            try:
                pack = prepare_chapter_gemini_pack(root_dir, series_slug, clean_series_name, ch)
                sheet_paths = pack["sheet_paths"]
                prompt = pack["prompt"]
                log_fn(f"{acc_tag} Prepared {len(sheet_paths)} numbered sheet(s) ({pack['panel_count']} panels) in {pack['sheets_dir']}")

                max_attempts = 2
                last_exc: Optional[Exception] = None
                imp: Optional[Dict[str, Any]] = None
                for attempt_idx in range(1, max_attempts + 1):
                    try:
                        if attempt_idx > 1:
                            log_fn(f"{acc_tag} Retrying {clean_series_name} Ch.{ch} (attempt {attempt_idx}/{max_attempts})...")
                            time.sleep(3.0)

                        page.goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(3.5)

                        init_resp_count = page.evaluate(
                            """() => document.querySelectorAll('model-response, message-content, .model-response-text, .response-container, [data-message-author-role="model"]').length"""
                        )

                        _upload_files_to_gemini_page(page, sheet_paths, lambda m: log_fn(f"{acc_tag} {m}"))
                        _enter_prompt_and_submit(page, prompt, lambda m: log_fn(f"{acc_tag} {m}"))

                        raw_json = _wait_for_gemini_json_response(
                            page,
                            initial_response_count=init_resp_count,
                            timeout_sec=timeout_sec,
                            log_fn=lambda m: log_fn(f"{acc_tag} {m}"),
                        )

                        imp = import_chapter_gemini_json(
                            root_dir=root_dir,
                            series_slug=series_slug,
                            series_name=clean_series_name,
                            chapter=ch,
                            raw_json_text=raw_json,
                        )
                        if pack["panel_count"] >= 15 and imp["scene_count"] < 5:
                            # Remove incomplete manifest before retrying
                            manifest_file.unlink(missing_ok=True)
                            raise ValueError(
                                f"Incomplete screenplay: only {imp['scene_count']} scene(s) for {pack['panel_count']} panels."
                            )
                        break
                    except Exception as attempt_exc:
                        last_exc = attempt_exc
                        if attempt_idx < max_attempts:
                            log_fn(f"{acc_tag} Attempt {attempt_idx} failed for Ch.{ch}: {attempt_exc}")
                        else:
                            raise attempt_exc

                assert imp is not None
                log_fn(
                    f"{acc_tag} SUCCESS! Imported {imp['scene_count']} scenes for {clean_series_name} Ch.{ch} "
                    f"(\"{imp['title']}\") -> {imp['manifest_path']}"
                )
                with results_lock:
                    results.append({
                        "chapter": ch,
                        "account_port": port,
                        "status": "succeeded",
                        "scene_count": imp["scene_count"],
                        "title": imp["title"],
                    })

            except Exception as exc:
                log_fn(f"{acc_tag} ERROR on {clean_series_name} Ch.{ch}: {exc}")
                with results_lock:
                    results.append({
                        "chapter": ch,
                        "account_port": port,
                        "status": "failed",
                        "error": str(exc),
                    })
            finally:
                _release_chapter_claim(chap_dir)

            with queue_lock:
                has_more = len(chapter_queue) > 0
            if has_more and eff_max > 0:
                sleep_s = round(random.uniform(eff_min, eff_max), 1)
                log_fn(f"{acc_tag} Cooling down {sleep_s}s before next chapter...")
                time.sleep(sleep_s)


def run_gemini_web_agent_for_chapters(
    root_dir: Path,
    series_slug: str,
    series_name: str,
    chapters: List[int],
    cdp_port: int = DEFAULT_CDP_PORT,
    cdp_ports: Optional[List[int]] = None,
    cooldown_sec: Optional[int] = None,
    cooldown_min: float = 10.0,
    cooldown_max: float = 15.0,
    skip_existing: bool = False,
    timeout_sec: int = 360,
    log_fn: Callable[[str], None] = print,
) -> List[Dict[str, Any]]:
    """
    End-to-end automated loop over one or more chapters across 1 or more Chrome accounts:
    1. Deduplicates chapters and uses an atomic per-chapter lock so no two accounts/processes
       ever process the same chapter.
    2. Launches/connects each selected Chrome account port (`cdp_ports` or `[cdp_port]`).
    3. Sleeps `cooldown_min`–`cooldown_max` seconds (default 10–15s) between chapters per account
       to avoid Gemini Web rate-limit / failed upload issues.
    """
    clean_series_name = re.sub(r"\s*\(\d+\s*ch\)\s*$", "", series_name, flags=re.IGNORECASE).strip()

    # Deduplicate chapters while preserving order
    unique_chapters = list(dict.fromkeys(int(c) for c in chapters))

    # Resolve unique CDP ports (accounts)
    raw_ports = cdp_ports if cdp_ports else [cdp_port]
    unique_ports = list(dict.fromkeys(int(p) for p in raw_ports if int(p) > 0))
    if not unique_ports:
        unique_ports = [DEFAULT_CDP_PORT]

    if cooldown_sec is not None:
        if cooldown_sec <= 0:
            eff_min, eff_max = 0.0, 0.0
        else:
            eff_min, eff_max = float(cooldown_sec), float(cooldown_sec)
    else:
        eff_min = max(0.0, float(cooldown_min))
        eff_max = max(eff_min, float(cooldown_max))

    chapter_queue: deque[int] = deque(unique_chapters)
    queue_lock = threading.Lock()
    results: List[Dict[str, Any]] = []
    results_lock = threading.Lock()
    log_lock = threading.Lock()

    def safe_log(msg: str) -> None:
        with log_lock:
            log_fn(msg)

    safe_log(
        f"Starting Gemini Web Auto-Agent: {len(unique_chapters)} chapter(s), "
        f"{len(unique_ports)} Chrome account(s) {unique_ports}, "
        f"cooldown {eff_min:.0f}–{eff_max:.0f}s."
    )

    if len(unique_ports) == 1:
        _run_account_worker(
            worker_idx=1,
            port=unique_ports[0],
            root_dir=root_dir,
            series_slug=series_slug,
            clean_series_name=clean_series_name,
            total_chapters=len(unique_chapters),
            chapter_queue=chapter_queue,
            queue_lock=queue_lock,
            results=results,
            results_lock=results_lock,
            eff_min=eff_min,
            eff_max=eff_max,
            skip_existing=skip_existing,
            timeout_sec=timeout_sec,
            log_fn=safe_log,
        )
    else:
        worker_errors: List[Exception] = []
        threads: List[threading.Thread] = []

        def _thread_target(w_idx: int, w_port: int) -> None:
            try:
                _run_account_worker(
                    worker_idx=w_idx,
                    port=w_port,
                    root_dir=root_dir,
                    series_slug=series_slug,
                    clean_series_name=clean_series_name,
                    total_chapters=len(unique_chapters),
                    chapter_queue=chapter_queue,
                    queue_lock=queue_lock,
                    results=results,
                    results_lock=results_lock,
                    eff_min=eff_min,
                    eff_max=eff_max,
                    skip_existing=skip_existing,
                    timeout_sec=timeout_sec,
                    log_fn=safe_log,
                )
            except Exception as exc:
                safe_log(f"[Acc#{w_idx} :{w_port}] Worker crashed: {exc}")
                with results_lock:
                    worker_errors.append(exc)

        for idx, port in enumerate(unique_ports, start=1):
            t = threading.Thread(target=_thread_target, args=(idx, port), daemon=True)
            threads.append(t)
            t.start()
            if idx < len(unique_ports):
                time.sleep(1.5)  # Stagger browser connections slightly

        for t in threads:
            t.join()

        if worker_errors and not results:
            raise worker_errors[0]

    order_map = {ch: i for i, ch in enumerate(unique_chapters)}
    results.sort(key=lambda r: order_map.get(r.get("chapter", 0), 999999))
    return results

