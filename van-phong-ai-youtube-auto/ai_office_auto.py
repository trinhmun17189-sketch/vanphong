import os
import os
import re
import json
import time
import random
import subprocess
import asyncio
import requests
from PIL import Image, ImageDraw
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH KÊNH STICKMAN VIEW NGOẠI (9:16) ==================
TARGET_MAX_SECONDS = 45        # 25-45s là thời lượng vàng cho Shorts hành động Stickman
VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
PRIVACY_STATUS = "public"      # "public" hoặc "unlisted"
TTS_VOICE = "en-US-ChristopherNeural"  # Giọng nam Mỹ cực cuốn
OUTPUT_DIR = "output"
LOCAL_CLIPS_DIR = "stickman_clips"     # Bỏ sẵn video stickman (.mp4) vào đây nếu có
BGM_DIR = "bgm"                        # Thư mục nhạc nền kịch tính (.mp3/.wav)
HISTORY_FILE = "posted_stickman.json"

STICKMAN_SEARCH_QUERIES = [
    "stickman fight animation",
    "stick figure battle",
    "stickman martial arts",
    "stickman action",
    "stickman parkour",
    "stick figure duel",
]
# ==============================================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(LOCAL_CLIPS_DIR, exist_ok=True)


def get_youtube_service():
    creds = None
    for path in ["token.json", "../token.json"]:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                creds = Credentials.from_authorized_user_info(json.load(f))
            break

    if creds is None:
        client_id = (os.environ.get("YT_CLIENT_ID") or os.environ.get("YOUTUBE_CLIENT_ID") or "").strip()
        client_secret = (os.environ.get("YT_CLIENT_SECRET") or os.environ.get("YOUTUBE_CLIENT_SECRET") or "").strip()
        refresh_token = (os.environ.get("YT_REFRESH_TOKEN") or os.environ.get("YOUTUBE_REFRESH_TOKEN") or "").strip()
        if client_id and client_secret and refresh_token:
            creds = Credentials(
                token=None,
                refresh_token=refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
            )

    if creds is None:
        raise RuntimeError("Missing YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN.")

    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    return build("youtube", "v3", credentials=creds)


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(video_id, source_id, title):
    items = load_history()
    items.append({"youtube_id": video_id, "source_id": str(source_id), "title": title})
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(items[-500:], f, ensure_ascii=False, indent=2)


def call_gemini_json(prompt):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY.")

    models = [
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
    ]
    last_err = None
    for model in models:
        for attempt in range(2):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                    timeout=45,
                )
                if r.status_code in (429, 500, 503):
                    last_err = f"HTTP {r.status_code} ({model})"
                    time.sleep(5 * (attempt + 1))
                    continue
                if r.status_code == 404:
                    break
                r.raise_for_status()
                raw_text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                raw_text = raw_text.replace("```json", "").replace("```", "").strip()
                return json.loads(raw_text)
            except Exception as e:
                last_err = e
                time.sleep(2)
    raise RuntimeError(f"Gemini API failed: {last_err}")


def fetch_stickman_video(out_raw_video):
    """
    Lấy video người que từ thư mục local hoặc tải tự động từ Pixabay / Pexels API.
    """
    history = load_history()
    used_sources = {str(x.get("source_id")) for x in history if isinstance(x, dict)}

    # 1. Ưu tiên lấy từ thư mục stickman_clips/ nếu bạn có bỏ sẵn video vào
    local_files = [
        f for f in os.listdir(LOCAL_CLIPS_DIR)
        if f.lower().endswith((".mp4", ".mov", ".mkv")) and f not in used_sources
    ]
    if local_files:
        chosen = random.choice(local_files)
        src_path = os.path.join(LOCAL_CLIPS_DIR, chosen)
        subprocess.run(["cp", src_path, out_raw_video], check=True)
        print(f"-> Lấy video Stickman từ thư mục local: {chosen}")
        return chosen

    # 2. Tìm trên Pixabay API (nếu có PIXABAY_API_KEY)
    pixabay_key = (os.environ.get("PIXABAY_API_KEY") or "").strip()
    if pixabay_key:
        query = random.choice(STICKMAN_SEARCH_QUERIES)
        try:
            r = requests.get(
                "https://pixabay.com/api/videos/",
                params={"key": pixabay_key, "q": query, "per_page": 30},
                timeout=25,
            )
            if r.status_code == 200:
                hits = r.json().get("hits", [])
                random.shuffle(hits)
                for h in hits:
                    vid_id = f"pixabay_{h['id']}"
                    if vid_id in used_sources:
                        continue
                    videos_dict = h.get("videos", {})
                    dl_url = (videos_dict.get("large") or videos_dict.get("medium") or {}).get("url")
                    if dl_url:
                        print(f"-> Đang tải video Stickman từ Pixabay ({vid_id})...")
                        vr = requests.get(dl_url, timeout=60)
                        vr.raise_for_status()
                        with open(out_raw_video, "wb") as f:
                            f.write(vr.content)
                        return vid_id
        except Exception as e:
            print(f"Lỗi Pixabay API: {e}")

    # 3. Tìm trên Pexels API (nếu có PEXELS_API_KEY)
    pexels_key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    if pexels_key:
        query = random.choice(["stickman", "stick figure", "cartoon fight", " martial arts animation"])
        try:
            r = requests.get(
                "https://api.pexels.com/videos/search",
                headers={"Authorization": pexels_key},
                params={"query": query, "orientation": "portrait", "per_page": 30},
                timeout=25,
            )
            if r.status_code == 200:
                vids = r.json().get("videos", [])
                random.shuffle(vids)
                for v in vids:
                    vid_id = f"pexels_{v['id']}"
                    if vid_id in used_sources:
                        continue
                    files = sorted(v.get("video_files", []), key=lambda x: x.get("width", 0), reverse=True)
                    if files:
                        dl_url = files[0]["link"]
                        print(f"-> Đang tải video Stickman từ Pexels ({vid_id})...")
                        vr = requests.get(dl_url, timeout=60)
                        vr.raise_for_status()
                        with open(out_raw_video, "wb") as f:
                            f.write(vr.content)
                        return vid_id
        except Exception as e:
            print(f"Lỗi Pexels API: {e}")

    raise RuntimeError(
        "Không tìm thấy video mới! Hãy thêm video người que (.mp4) vào thư mục 'stickman_clips/' "
        "hoặc thiết lập biến môi trường PIXABAY_API_KEY / PEXELS_API_KEY."
    )


def generate_english_stickman_metadata():
    """Tạo kịch bản bình luận + Tiêu đề/Mô tả/Tags 100% Tiếng Anh chuẩn thuật toán Mỹ."""
    prompt = (
        "You are a viral YouTube Shorts creator specializing in epic Stickman Fight & Animation clips (like Alan Becker / stickman combat).\n"
        "Generate an intense, high-energy English commentary script (around 50-75 words, ~25-35 seconds) reacting to an insane stickman battle.\n"
        "Requirements:\n"
        "- Hook viewers in the first 3 seconds (e.g., 'Watch closely because this stickman fight goes completely insane!').\n"
        "- Fast-paced, hyped, natural American English.\n"
        "- Viral click-worthy English title under 60 characters ending with #shorts.\n"
        "- Engaging English description with viral hashtags.\n\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "title": "Insane Stickman Fight You Have To See! #shorts",\n'
        '  "description": "This stickman battle went way too hard! Who won this fight? Comment below!\\n\\n#shorts #stickman #stickmanfight #animation #epicfight",\n'
        '  "tags": ["shorts", "stickman", "stickman fight", "stick figure animation", "epic battle", "animation", "viral shorts"],\n'
        '  "narration": "Watch closely because this stickman fight goes completely insane! Look at the speed of those combos—he dodges the first strike and counters with a devastating blow. Nobody expected that ending! Drop a like if that animation was clean."\n'
        "}"
    )
    return call_gemini_json(prompt)


async def synthesize_english_tts(text, out_audio):
    import edge_tts
    voices = [TTS_VOICE, "en-US-GuyNeural", "en-US-AndrewNeural"]
    for voice in voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="+12%")
                await communicate.save(out_audio)
                if os.path.exists(out_audio) and os.path.getsize(out_audio) > 1000:
                    return
            except Exception as e:
                print(f"Edge TTS ({voice}) retry {attempt + 1}: {e}")
                await asyncio.sleep(2)
    raise RuntimeError("Failed to synthesize English TTS audio.")


def get_media_duration(media_path):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", media_path],
        capture_output=True, text=True, check=True,
    )
    return max(1.0, float(res.stdout.strip()))


def build_english_ass_subtitles(narration, total_duration, ass_path):
    """Phụ đề tiếng Anh kiểu Shorts hiện đại: chữ trắng to viền đen đậm ở Safe Zone."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {VIDEO_WIDTH}\n"
        f"PlayResY: {VIDEO_HEIGHT}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial Black,58,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,80,80,380,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    def fmt_ts(sec):
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    words = narration.split()
    chunks = [" ".join(words[i:i + 4]).upper() for i in range(0, len(words), 4)] or [narration.upper()]
    chunk_dur = total_duration / len(chunks)

    lines = [header]
    cur = 0.0
    for ch in chunks:
        lines.append(f"Dialogue: 0,{fmt_ts(cur)},{fmt_ts(cur + chunk_dur)},Default,,0,0,0,,{ch}\n")
        cur += chunk_dur

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def pick_royalty_free_bgm():
    if os.path.isdir(BGM_DIR):
        files = [os.path.join(BGM_DIR, f) for f in os.listdir(BGM_DIR) if f.lower().endswith((".mp3", ".wav", ".m4a"))]
        if files:
            return random.choice(files)
    return None


def render_stickman_short(raw_video, tts_audio, ass_path, final_path):
    """
    Chuyển đổi video Stickman sang khung dọc 9:16 (1080x1920) sắc nét (nền mờ sang trọng + khung chính giữa không mất chi tiết),
    ghép giọng đọc tiếng Anh, phụ đề và nhạc nền.
    """
    tts_dur = get_media_duration(tts_audio)
    vid_dur = get_media_duration(raw_video)
    target_dur = min(TARGET_MAX_SECONDS, max(tts_dur + 0.5, min(vid_dur, TARGET_MAX_SECONDS)))

    ass_escaped = ass_path.replace("\\", "/").replace(":", "\\:")
    bgm_file = pick_royalty_free_bgm()

    # Filter làm nền mờ 9:16 + đặt video Stickman rõ nét ở chính giữa để không bị cắt mất nhân vật
    vf_complex = (
        f"[0:v]scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},boxblur=25:5[bg];"
        f"[0:v]scale={VIDEO_WIDTH}:-2:force_original_aspect_ratio=decrease[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,ass='{ass_escaped}',format=yuv420p[v]"
    )

    if bgm_file:
        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", raw_video,
            "-i", tts_audio,
            "-stream_loop", "-1", "-i", bgm_file,
            "-t", f"{target_dur:.2f}",
            "-filter_complex",
            f"{vf_complex};[1:a]volume=1.2[a1];[2:a]volume=0.15[a2];[a1][a2]amix=inputs=2:duration=first[a]",
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            final_path,
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", raw_video,
            "-i", tts_audio,
            "-t", f"{target_dur:.2f}",
            "-filter_complex", vf_complex,
            "-map", "[v]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            final_path,
        ]

    subprocess.run(cmd, check=True)


def upload_to_youtube_en(youtube, video_path, meta):
    title = str(meta.get("title") or "Insane Stickman Fight! #shorts")[:95]
    desc = str(meta.get("description") or "Epic stickman battle animation! #shorts #stickman #animation").strip()[:4900]
    tags = [str(t).strip()[:30] for t in (meta.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": title,
            "description": desc,
            "tags": tags,
            "categoryId": "20",              # Gaming / Animation
            "defaultLanguage": "en",         # Ép ngôn ngữ tiêu đề/mô tả là Tiếng Anh
            "defaultAudioLanguage": "en",    # Ép ngôn ngữ âm thanh là Tiếng Anh để ăn đề xuất Mỹ
        },
        "status": {
            "privacyStatus": PRIVACY_STATUS,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(video_path, chunksize=5 * 1024 * 1024, resumable=True)
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = req.next_chunk()
        if status:
            print(f"Uploading YouTube Shorts (EN): {int(status.progress() * 100)}%")
    print(f"PUBLISHED! Link: https://youtube.com/shorts/{response['id']}")
    return response["id"]


def main():
    youtube = get_youtube_service()

    print("1. Fetching Stickman Fight video...")
    raw_video = os.path.join(OUTPUT_DIR, "raw_stickman.mp4")
    source_id = fetch_stickman_video(raw_video)

    print("2. Generating viral English title, description & commentary...")
    meta = generate_english_stickman_metadata()
    print(f"-> Title: {meta['title']}")

    print("3. Synthesizing American English voiceover...")
    tts_audio = os.path.join(OUTPUT_DIR, "voice_en.mp3")
    asyncio.run(synthesize_english_tts(meta["narration"], tts_audio))
    tts_dur = get_media_duration(tts_audio)

    ass_path = os.path.join(OUTPUT_DIR, "subtitles_en.ass")
    build_english_ass_subtitles(meta["narration"], tts_dur, ass_path)

    final_path = os.path.join(OUTPUT_DIR, "final_stickman_short.mp4")
    print("4. Rendering 9:16 Stickman Short with FFmpeg...")
    render_stickman_short(raw_video, tts_audio, ass_path, final_path)

    print("5. Publishing to YouTube (Target: US/Global English audience)...")
    vid_id = upload_to_youtube_en(youtube, final_path, meta)
    save_history(vid_id, source_id, meta["title"])


if __name__ == "__main__":
    main()
