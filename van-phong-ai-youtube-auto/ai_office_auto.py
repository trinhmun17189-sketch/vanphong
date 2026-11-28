import os
import json
import time
import random
import asyncio
import subprocess
import feedparser
import requests
import edge_tts
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# =====================================================================
# VĂN PHÒNG AI 5 NHÂN VIÊN TỰ CHUYỂN VIỆC - YOUTUBE SHORTS AUTOMATION
# =====================================================================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()

HISTORY_FILE = "posted_topics.json"
OUT_DIR = "output"
os.makedirs(OUT_DIR, exist_ok=True)

RSS_FEEDS = [
    "https://vnexpress.net/rss/tin-moi-nhat.rss",
    "https://vnexpress.net/rss/so-hoa.rss",
    "https://vnexpress.net/rss/khoa-hoc.rss",
    "https://tuoitre.vn/rss/tin-moi-nhat.rss",
]

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
]

_RESOLVED_MODELS_CACHE: list[str] | None = None


BLOCKED_MODEL_KEYWORDS = (
    "image",
    "imagen",
    "veo",
    "audio",
    "tts",
    "embedding",
    "live",
    "aqa",
)


def _resolve_available_models(client: genai.Client) -> list[str]:
    global _RESOLVED_MODELS_CACHE
    if _RESOLVED_MODELS_CACHE is not None:
        return _RESOLVED_MODELS_CACHE

    found: list[str] = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            low = name.lower()
            methods = (
                getattr(m, "supported_actions", None)
                or getattr(m, "supported_generation_methods", None)
                or []
            )
            if not name or "gemini" not in low:
                continue
            if any(k in low for k in BLOCKED_MODEL_KEYWORDS):
                continue
            if methods and "generateContent" not in methods and "generate_content" not in methods:
                continue
            if name not in found:
                found.append(name)
    except Exception as e:
        print(f" -> Không liệt kê được danh sách model ({e}), dùng danh sách dự phòng.")

    ordered: list[str] = []
    for pref in PREFERRED_MODELS:
        if pref in found and pref not in ordered:
            ordered.append(pref)
    for name in found:
        if "flash" in name.lower() and name not in ordered:
            ordered.append(name)
    for name in found:
        if name not in ordered:
            ordered.append(name)

    _RESOLVED_MODELS_CACHE = ordered if ordered else PREFERRED_MODELS
    print(f" -> Danh sách model text khả dụng: {_RESOLVED_MODELS_CACHE}")
    return _RESOLVED_MODELS_CACHE


def _is_retryable_model_error(err_str: str) -> bool:
    low = err_str.lower()
    retry_tokens = (
        "404",
        "not_found",
        "not found",
        "not supported",
        "503",
        "unavailable",
        "high demand",
        "429",
        "resource_exhausted",
        "quota",
    )
    return any(tok in low for tok in retry_tokens)


def _generate_with_fallback(client: genai.Client, prompt: str, config: types.GenerateContentConfig):
    candidates = _resolve_available_models(client)
    last_err = None
    for model_name in candidates:
        for attempt in range(2):
            try:
                res = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                )
                return res, model_name
            except Exception as e:
                last_err = e
                err_str = str(e)
                if not _is_retryable_model_error(err_str):
                    raise
                if ("503" in err_str or "UNAVAILABLE" in err_str) and attempt == 0:
                    time.sleep(2)
                    continue
                print(f" -> Model {model_name} gặp lỗi/quá tải, thử model tiếp theo...")
                break
    raise last_err


def _parse_json_response(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return json.loads(cleaned)


# ---------------------------------------------------------------------
# NHÂN VIÊN 1: NGHIÊN CỨU (RESEARCHER)
# ---------------------------------------------------------------------
def agent_researcher() -> list[dict]:
    print("[1/5] Nhân viên Nghiên cứu: Đang quét tin tức & xu hướng...")
    items = []
    for url in RSS_FEEDS:
        feed = feedparser.parse(url)
        for entry in feed.entries[:8]:
            title = getattr(entry, "title", "").strip()
            summary = getattr(entry, "summary", "").strip()
            if title:
                items.append({"title": title, "summary": summary[:400]})
    random.shuffle(items)
    print(f" -> Đã thu thập {len(items)} chủ đề tiềm năng.")
    return items[:20]


# ---------------------------------------------------------------------
# NHÂN VIÊN 2: TRƯỞNG PHÒNG (EDITOR-IN-CHIEF / PLANNER)
# ---------------------------------------------------------------------
def load_history() -> list[str]:
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history: list[str]):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-200:], f, ensure_ascii=False, indent=2)


def agent_manager(client: genai.Client, candidates: list[dict], history: list[str]) -> dict:
    print("[2/5] Nhân viên Trưởng phòng: Đang lọc trùng & duyệt đề tài...")
    prompt = f"""
Bạn là Trưởng phòng nội dung kênh YouTube Shorts.
Dưới đây là danh sách tin tức/chủ đề mới:
{json.dumps(candidates, ensure_ascii=False)}

Danh sách các chủ đề ĐÃ LÀM (tuyệt đối không chọn trùng ý):
{json.dumps(history[-50:], ensure_ascii=False)}

Hãy chọn 1 chủ đề hấp dẫn, dễ gây tò mò nhất cho người xem Việt Nam.
Trả về JSON đúng cấu trúc:
{{
  "topic_key": "từ khóa ngắn gọn đại diện chủ đề để lưu lịch sử",
  "selected_title": "Tiêu đề gốc đã chọn",
  "angle": "Góc khai thác cuốn hút trong 45-55 giây"
}}
"""
    res, used_model = _generate_with_fallback(
        client=client,
        prompt=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.5),
    )
    plan = _parse_json_response(res.text)
    print(f" -> Trưởng phòng duyệt ({used_model}): {plan['selected_title']}")
    return plan


# ---------------------------------------------------------------------
# NHÂN VIÊN 3: BIÊN KỊCH (SCRIPTWRITER)
# ---------------------------------------------------------------------
def agent_scriptwriter(client: genai.Client, plan: dict) -> dict:
    print("[3/5] Nhân viên Biên kịch: Đang viết lời thoại & chia cảnh...")
    prompt = f"""
Bạn là Biên kịch YouTube Shorts triệu view.
Chủ đề: {plan['selected_title']}
Góc khai thác: {plan['angle']}

Hãy viết kịch bản video dọc 45-55 giây, chia thành 5 phân cảnh (mỗi cảnh 1-2 câu ngắn gọn, súc tích, câu đầu tiên phải là Hook gây sốc/tò mò).
Trả về JSON đúng cấu trúc:
{{
  "youtube_title": "Tiêu đề YouTube Shorts giật tít tự nhiên dưới 70 ký tự #Shorts",
  "youtube_description": "Mô tả ngắn gọn 2-3 dòng kèm hashtag",
  "tags": ["tin tuc", "kham pha", "shorts", "xu huong"],
  "scenes": [
    {{
      "narration": "Lời đọc tiếng Việt tự nhiên cho cảnh này",
      "pexels_query": "2-3 English keywords for stock vertical video search"
    }}
  ]
}}
"""
    res, used_model = _generate_with_fallback(
        client=client,
        prompt=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.7),
    )
    script = _parse_json_response(res.text)
    print(f" -> Đã viết xong {len(script['scenes'])} phân cảnh (dùng {used_model}).")
    return script


# ---------------------------------------------------------------------
# NHÂN VIÊN 4: BIÊN TẬP (TTS + STOCK VIDEO + FFMPEG EDITOR)
# ---------------------------------------------------------------------
async def generate_tts(text: str, out_mp3: str):
    communicate = edge_tts.Communicate(text, voice="vi-VN-NamMinhNeural", rate="+8%")
    await communicate.save(out_mp3)


def get_audio_duration(path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path
    ]
    out = subprocess.check_output(cmd).decode().strip()
    return float(out)


def download_pexels_video(query: str, out_mp4: str) -> bool:
    if not PEXELS_API_KEY:
        return False
    headers = {"Authorization": PEXELS_API_KEY}
    url = f"[https://api.pexels.com/videos/search?query=](https://api.pexels.com/videos/search?query=){requests.utils.quote(query)}&orientation=portrait&per_page=5"
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code != 200:
        return False
    videos = r.json().get("videos", [])
    if not videos:
        return False
    vid = random.choice(videos)
    files = sorted(vid.get("video_files", []), key=lambda x: x.get("width", 0))
    chosen = next((f for f in files if f.get("width", 0) >= 720), files[-1] if files else None)
    if not chosen:
        return False
    vdata = requests.get(chosen["link"], timeout=40).content
    with open(out_mp4, "wb") as f:
        f.write(vdata)
    return True


def make_fallback_clip(duration: float, out_mp4: str, color: str = "0x111827"):
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"color=c={color}:s=1080x1920:d={duration:.2f}:r=30",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", out_mp4
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def agent_editor(script: dict) -> str:
    print("[4/5] Nhân viên Biên tập: Đang thu âm TTS, tải cảnh & dựng FFmpeg...")
    scene_clips = []
    for idx, sc in enumerate(script["scenes"]):
        mp3_path = os.path.join(OUT_DIR, f"voice_{idx}.mp3")
        raw_mp4 = os.path.join(OUT_DIR, f"raw_{idx}.mp4")
        norm_mp4 = os.path.join(OUT_DIR, f"scene_{idx}.mp4")

        asyncio.run(generate_tts(sc["narration"], mp3_path))
        dur = get_audio_duration(mp3_path) + 0.25

        ok = download_pexels_video(sc["pexels_query"], raw_mp4)
        if not ok:
            make_fallback_clip(dur, raw_mp4)

        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", raw_mp4,
            "-i", mp3_path,
            "-t", f"{dur:.2f}",
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-pix_fmt", "yuv420p",
            norm_mp4
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        scene_clips.append(norm_mp4)

    concat_txt = os.path.join(OUT_DIR, "concat.txt")
    with open(concat_txt, "w", encoding="utf-8") as f:
        for clip in scene_clips:
            f.write(f"file '{os.path.abspath(clip)}'\n")

    final_mp4 = os.path.join(OUT_DIR, "final_short.mp4")
    cmd_merge = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt,
        "-c", "copy", final_mp4
    ]
    subprocess.run(cmd_merge, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f" -> Đã xuất video hoàn chỉnh: {final_mp4}")
    return final_mp4


# ---------------------------------------------------------------------
# NHÂN VIÊN 5: CẮM KÊNH (YOUTUBE DATA API PUBLISHER)
# ---------------------------------------------------------------------

def agent_publisher(video_path: str, script: dict):
    print("[5/5] Nhân viên Cắm kênh: Đang tải video lên YouTube...")

    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        print(" -> Chưa cấu hình YouTube OAuth Secrets.")
        print(" -> Video đã lưu ở output/final_short.mp4")
        return

    creds = Credentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload"
        ],
    )

    youtube = build(
        "youtube",
        "v3",
        credentials=creds
    )

    body = {
        "snippet": {
            "title": script["youtube_title"][:95],
            "description": script["youtube_description"],
            "tags": script.get("tags", []),
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        video_path,
        chunksize=8 * 1024 * 1024,
        resumable=True,
        mimetype="video/mp4"
    )

    req = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    response = None

    while response is None:
        status, response = req.next_chunk()

        if status:
            print(
                f" -> Đang tải video: {int(status.progress() * 100)}%"
            )

    print(
        f" -> ĐĂNG THÀNH CÔNG! Video ID: {response.get('id')}"
    )
    print(
        f" -> Link video: https://www.youtube.com/watch?v={response.get('id')}"
    )



def main():
    if not GEMINI_API_KEY:
        raise RuntimeError("Thiếu GEMINI_API_KEY!")
    client = genai.Client(api_key=GEMINI_API_KEY)
    history = load_history()

    candidates = agent_researcher()
    plan = agent_manager(client, candidates, history)
    script = agent_scriptwriter(client, plan)
    video_path = agent_editor(script)
    agent_publisher(video_path, script)

    history.append(plan["topic_key"])
    save_history(history)
    print("=== HOÀN TẤT CA LÀM VIỆC CỦA VĂN PHÒNG AI ===")


if __name__ == "__main__":
    main()
