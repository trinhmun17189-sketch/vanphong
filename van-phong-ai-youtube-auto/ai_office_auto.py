import os
import sys
import json
import subprocess
import asyncio
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH NHANH ==================
DURATION_SECONDS = 300          # Cắt đúng 5 phút (300 giây)
SEARCH_QUERY = "xu hướng việt nam mới nhất 2026"  # Đổi thành "stickman animation" nếu chỉ lấy Stickman
PRIVACY_STATUS = "public"       # "public" (công khai) hoặc "unlisted" (không công khai)
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
HISTORY_FILE = "uploaded_ids.txt"

# Danh sách kênh dự phòng qua YouTube RSS (không bao giờ bị chặn)
FALLBACK_CHANNELS = [
    "UCbKWv2x9t6u8yZoB3KcPtnw",  # Alan Becker (Stickman)
    "UCX6OQ3DkcsbYNE6H8uQQuVA",  # MrBeast
    "UC-lHJZR3Gqxm24_Vd_AJ5Yw",  # PewDiePie
]
# ====================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)


def setup_cookies():
    """Tự động xuất biến môi trường YT_COOKIES thành file cookies.txt nếu có."""
    yt_cookies = os.environ.get("YT_COOKIES", "").strip()
    if yt_cookies and not os.path.exists("cookies.txt"):
        with open("cookies.txt", "w", encoding="utf-8") as f:
            f.write(yt_cookies)


def get_youtube_service():
    """Khởi tạo YouTube API chuẩn theo đúng scope gốc của token."""
    creds = None

    for path in ["token.json", "../token.json"]:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                creds = Credentials.from_authorized_user_info(json.load(f))
            break

    if creds is None:
        client_id = os.environ.get("YT_CLIENT_ID") or os.environ.get("YOUTUBE_CLIENT_ID")
        client_secret = os.environ.get("YT_CLIENT_SECRET") or os.environ.get("YOUTUBE_CLIENT_SECRET")
        refresh_token = os.environ.get("YT_REFRESH_TOKEN") or os.environ.get("YOUTUBE_REFRESH_TOKEN")
        if client_id and client_secret and refresh_token:
            creds = Credentials(
                token=None,
                refresh_token=refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
            )

    if creds is None:
        raise RuntimeError("Không tìm thấy YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN.")

    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    return build("youtube", "v3", credentials=creds)


def load_uploaded_ids():
    if not os.path.exists(HISTORY_FILE):
        return set()
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def save_uploaded_id(video_id):
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"{video_id}\n")


def find_trending_video():
    """Tìm video mới/xu hướng nhất qua yt-dlp search, dự phòng bằng YouTube RSS Feed."""
    uploaded = load_uploaded_ids()
    cookie_args = ["--cookies", "cookies.txt"] if os.path.exists("cookies.txt") else []

    # Cách 1: Tìm bằng yt-dlp ytsearch
    query = SEARCH_QUERY.strip() or "trending vietnam"
    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-single-json",
        *cookie_args,
        f"ytsearch15:{query}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
            for item in data.get("entries", []):
                vid = item.get("id")
                title = item.get("title") or f"Video Xu Hướng {vid}"
                duration = item.get("duration") or 0
                if vid and len(vid) == 11 and vid not in uploaded and (duration == 0 or duration >= 90):
                    return {
                        "id": vid,
                        "title": title,
                        "url": f"https://www.youtube.com/watch?v={vid}",
                    }
        except Exception as e:
            print(f"Cảnh báo parse ytsearch: {e}")

    # Cách 2: Dự phòng qua YouTube RSS Feed công khai (100% không bị chặn)
    print(">> Chuyển sang lấy video mới nhất từ YouTube RSS Feed...")
    ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    for channel_id in FALLBACK_CHANNELS:
        try:
            r = requests.get(
                f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
                timeout=15,
            )
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for entry in root.findall("atom:entry", ns):
                    vid_el = entry.find("yt:videoId", ns)
                    title_el = entry.find("atom:title", ns)
                    if vid_el is not None and vid_el.text not in uploaded:
                        vid = vid_el.text.strip()
                        title = title_el.text.strip() if title_el is not None else f"Video Hot {vid}"
                        return {
                            "id": vid,
                            "title": title,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                        }
        except Exception as e:
            print(f"Cảnh báo RSS kênh {channel_id}: {e}")

    raise RuntimeError("Không lấy được danh sách video mới nào chưa đăng.")


def download_video_5min(url, raw_path):
    """Tải video có 3 lớp dự phòng chống chặn bot và tự giới hạn 5 phút."""
    cookie_args = ["--cookies", "cookies.txt"] if os.path.exists("cookies.txt") else []

    cmd1 = [
        "yt-dlp",
        "--extractor-args", "youtube:player_client=android_vr,ios,tv_embedded",
        "--download-sections", f"*0-{DURATION_SECONDS}",
        "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/18",
        "--merge-output-format", "mp4",
        "-o", raw_path,
        *cookie_args,
        url,
    ]
    print(">> [1/3] Đang tải bằng yt-dlp (android_vr/ios)...")
    if subprocess.run(cmd1).returncode == 0 and os.path.exists(raw_path):
        return raw_path

    cmd2 = [
        "yt-dlp",
        "--extractor-args", "youtube:player_client=mweb,web_safari",
        "-f", "18/best[ext=mp4]",
        "-o", raw_path,
        *cookie_args,
        url,
    ]
    print(">> [2/3] Thử dự phòng yt-dlp (mweb)...")
    if subprocess.run(cmd2).returncode == 0 and os.path.exists(raw_path):
        return raw_path

    print(">> [3/3] Thử dự phòng qua Cobalt API...")
    resp = requests.post(
        "https://api.cobalt.tools/",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
        json={"url": url, "videoQuality": "720"},
        timeout=30,
    )
    resp.raise_for_status()
    dl_url = resp.json().get("url")
    if not dl_url:
        raise RuntimeError(f"Cobalt không trả về link tải: {resp.text}")

    with requests.get(dl_url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(raw_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)

    return raw_path


def generate_metadata_with_gemini(original_title):
    """Dùng Gemini 2.5 Flash viết tiêu đề, mô tả, tags và lời dẫn mở đầu tiếng Việt."""
    api_key = os.environ.get("GEMINI_API_KEY")
    fallback = {
        "title": f"{original_title[:80]} | Bản Cắt 5 Phút Cực Cuốn",
        "description": f"Tổng hợp diễn biến hấp dẫn nhất trong 5 phút từ video đang gây bão: {original_title}\n\n#trending #xuhuong #videohay",
        "tags": ["trending", "xu hướng", "video hot", "giải trí"],
        "intro_hook": "Chào mừng các bạn quay trở lại! Đây là những diễn biến hấp dẫn và kịch tính nhất trong 5 phút của video đang gây bão hôm nay. Cùng xem ngay nhé!",
    }
    if not api_key:
        return fallback

    prompt = (
        f'Dựa trên tiêu đề video YouTube đang xu hướng: "{original_title}". '
        "Hãy trả về đúng 1 JSON hợp lệ (không thêm markdown) gồm 4 trường:\n"
        '{"title": "Tiêu đề tiếng Việt giật gân, dưới 90 ký tự", '
        '"description": "Mô tả tiếng Việt ngắn gọn 3 dòng kèm hashtag", '
        '"tags": ["tag1", "tag2", "tag3", "tag4", "tag5"], '
        '"intro_hook": "Lời dẫn mở đầu tiếng Việt tự nhiên khoảng 25-35 từ để đọc bằng AI ở đầu video"}'
    )
    try:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=30,
        )
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        text = text.replace("```json", "").replace("```", "").strip()
        data = json.loads(text)
        return {
            "title": str(data.get("title", fallback["title"]))[:95],
            "description": str(data.get("description", fallback["description"])),
            "tags": data.get("tags", fallback["tags"]),
            "intro_hook": str(data.get("intro_hook", fallback["intro_hook"])),
        }
    except Exception as e:
        print(f"Cảnh báo Gemini lỗi, dùng metadata mặc định: {e}")
        return fallback


async def create_voiceover(text, audio_path):
    import edge_tts
    communicate = edge_tts.Communicate(text, TTS_VOICE)
    await communicate.save(audio_path)


def edit_video_5min(raw_path, voice_path, final_path):
    """Cắt chuẩn tối đa 5 phút (300s), chuẩn hóa 16:9 720p, trộn giọng AI mở đầu."""
    cmd = [
        "ffmpeg", "-y",
        "-i", raw_path,
        "-i", voice_path,
        "-t", str(DURATION_SECONDS),
        "-filter_complex",
        "[0:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,eq=contrast=1.03:saturation=1.05[v];"
        "[0:a]volume=0.85[a0];"
        "[1:a]volume=1.6[a1];"
        "[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[a]",
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        final_path,
    ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(youtube, video_path, meta):
    body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta["tags"],
            "categoryId": "24",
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
            print(f"Đang đăng YouTube: {int(status.progress() * 100)}%")
    print(f"ĐĂNG THÀNH CÔNG! Link: https://youtu.be/{response['id']}")
    return response["id"]


def main():
    setup_cookies()
    youtube = get_youtube_service()

    print("1. Đang tìm video mới nhất / xu hướng nhất trên YouTube...")
    video = find_trending_video()
    print(f"-> Chọn video: {video['title']} ({video['url']})")

    raw_path = os.path.join(OUTPUT_DIR, "raw_input.mp4")
    voice_path = os.path.join(OUTPUT_DIR, "intro_voice.mp3")
    final_path = os.path.join(OUTPUT_DIR, "final_5min.mp4")

    print("2. Đang tải video (tối đa 5 phút)...")
    download_video_5min(video["url"], raw_path)

    print("3. Đang tạo tiêu đề & lời dẫn AI...")
    meta = generate_metadata_with_gemini(video["title"])
    asyncio.run(create_voiceover(meta["intro_hook"], voice_path))

    print("4. Đang dựng & cắt đúng 5 phút bằng FFmpeg...")
    edit_video_5min(raw_path, voice_path, final_path)

    print("5. Đang đăng lên kênh YouTube...")
    upload_to_youtube(youtube, final_path, meta)
    save_uploaded_id(video["id"])


if __name__ == "__main__":
    main()
