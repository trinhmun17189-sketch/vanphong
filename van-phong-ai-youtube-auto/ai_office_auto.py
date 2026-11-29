import os
import re
import glob
import json
import time
import random
import asyncio
import subprocess
import logging

import edge_tts
from gtts import gTTS
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================= CONFIG =================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_COOKIES = os.environ.get("YT_COOKIES", "").strip()

OUT_DIR = "output"
HISTORY_FILE = "posted_topics.json"

os.makedirs(OUT_DIR, exist_ok=True)

SEARCH_QUERIES = [
    "火柴人 打斗 动画",
    "火柴人 功夫 动画",
    "火柴人 武侠 动画",
    "stickman martial arts fight animation",
    "stickman sword fight animation",
]

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
]

TTS_VOICES = [
    "vi-VN-NamMinhNeural",
    "vi-VN-HoaiMyNeural",
]

MODEL_CACHE = None


def run_command(cmd, timeout=300):
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout
    )

    if result.returncode != 0:
        raise RuntimeError(
            (result.stderr or result.stdout or "Command failed")[-3000:]
        )

    return result


def check_environment():
    for program in ["ffmpeg", "ffprobe", "yt-dlp"]:
        subprocess.run(
            [program, "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )


def get_duration(path):
    result = run_command([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path
    ], 30)

    return float(result.stdout.strip())


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-300:], f, ensure_ascii=False, indent=2)


def setup_cookies():
    if not YT_COOKIES:
        return []

    path = os.path.join(OUT_DIR, "cookies.txt")

    with open(path, "w", encoding="utf-8") as f:
        f.write(YT_COOKIES)

    return ["--cookies", path]


# ================= GEMINI =================

def resolve_models(client):
    global MODEL_CACHE

    if MODEL_CACHE is not None:
        return MODEL_CACHE

    found = []

    try:
        for model in client.models.list():
            name = (
                getattr(model, "name", "") or ""
            ).replace("models/", "")

            low = name.lower()

            if (
                "gemini" in low
                and not any(x in low for x in [
                    "image", "imagen", "veo",
                    "audio", "tts", "embedding",
                    "live", "aqa"
                ])
                and name not in found
            ):
                found.append(name)

    except Exception as e:
        logging.warning("Không lấy được model list: %s", e)

    ordered = [x for x in PREFERRED_MODELS if x in found]

    for name in found:
        if "flash" in name.lower() and name not in ordered:
            ordered.append(name)

    for name in found:
        if name not in ordered:
            ordered.append(name)

    MODEL_CACHE = ordered or PREFERRED_MODELS

    return MODEL_CACHE


def generate_with_fallback(client, contents, config):
    last_error = None

    for model in resolve_models(client):
        for attempt in range(3):
            try:
                print(" -> Gemini:", model)

                result = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config
                )

                if not result.text:
                    raise RuntimeError("Gemini trả nội dung rỗng.")

                return result, model

            except Exception as e:
                last_error = e
                error = str(e).lower()

                print(" -> Gemini lỗi:", str(e)[:200])

                temporary = any(x in error for x in [
                    "429", "500", "503", "504",
                    "quota", "unavailable",
                    "resource_exhausted", "timeout"
                ])

                if temporary:
                    time.sleep(min(30, 3 * (2 ** attempt)))
                    continue

                break

        print(" -> Chuyển model khác...")

    raise RuntimeError(f"Tất cả Gemini thất bại: {last_error}")


def parse_json(raw):
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
    raw = re.sub(r"\s*```$", "", raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")

        if start < 0 or end <= start:
            raise ValueError("Gemini không trả JSON hợp lệ.")

        data = json.loads(raw[start:end + 1])

    if not isinstance(data, dict):
        raise ValueError("JSON không phải object.")

    for key in ["youtube_title", "youtube_description", "segments"]:
        if key not in data:
            raise ValueError(f"Thiếu trường {key}")

    data["segments"] = [
        str(x).strip()
        for x in data["segments"]
        if str(x).strip()
    ]

    if not data["segments"]:
        raise ValueError("Không có lời thuyết minh.")

    data.setdefault("tags", [])

    return data
