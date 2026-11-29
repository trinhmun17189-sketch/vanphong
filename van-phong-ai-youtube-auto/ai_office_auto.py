import os
import re
import json
import random
import subprocess
import asyncio
import requests
import xml.etree.ElementTree as ET
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH NHANH ==================
DURATION_SECONDS = 300          # Cắt đúng 5 phút (300 giây)
PRIVACY_STATUS = "public"       # "public" (công khai) hoặc "unlisted" (không công khai)
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
HISTORY_FILE = "uploaded_ids.txt"
TOPICS_HISTORY_FILE = "posted_topics.json"

SEARCH_QUERIES = [
    "xu hướng việt nam mới nhất 2026",
    "tin tức nóng việt nam hôm nay",
    "review công nghệ ai mới nhất",
    "kênh giải trí hot việt nam",
    "podcast kinh tế nhân sự 2026",
    "video triệu view việt nam gần đây",
]

FALLBACK_CHANNELS = [
    "UCbKWv2x9t6u8yZoB3KcPtnw",  # Alan Becker
    "UCX6OQ3DkcsbYNE6H8uQQuVA",  # MrBeast
    "UC-lHJZR3Gqxm24_Vd_AJ5Yw",  # PewDiePie
]
# ====================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)


def setup_cookies():
    """Xuất secret YT_COOKIES ra file cookies.txt nếu có."""
    yt_cookies = (os.environ.get("YT_COOKIES") or "").strip()
    if yt_cookies:
        with open("cookies.txt", "w", encoding="utf-8") as f:
            f.write(yt_cookies.replace("\r\n", "\n"))


def clean_proxy(raw_proxy):
    """Làm sạch tuyệt đối chuỗi proxy."""
    if not raw_proxy:
        return ""
    cleaned = re.sub(r"[\r\n\t\"']", "", raw_proxy).strip().rstrip("/")
    if cleaned and not cleaned.startswith(("http://", "https://", "socks4://", "socks5://")):
        cleaned = "http://" + cleaned
    return cleaned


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
        raise RuntimeError("Không tìm thấy YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN.")

    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    return build("youtube", "v3", credentials=creds)


def load_uploaded_ids():
    if not os.path.exists(HISTORY_FILE):
        return set()
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def save_uploaded_id(video_id, title=""):
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"{video_id}\n")

    topics = []
    if os.path.exists(TOPICS_HISTORY_FILE):
        try:
            with open(TOPICS_HISTORY_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    topics = loaded
        except Exception:
            topics = []

    topics.append({"id": video_id, "title": title})
    with open(TOPICS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(topics, f, ensure_ascii=False, indent=2)


def get_candidate_videos():
    uploaded = load_uploaded_ids()
    candidates = []
    seen = set()

    queries = SEARCH_QUERIES.copy()
    random.shuffle(queries)
    selected_query = queries[0]
    print(f">> Từ khóa tìm kiếm lần này: {selected_query}")

    cmd = [
        "yt-dlp",
        "--js-runtimes", "node",
        "--flat-playlist",
        "--dump-single-json",
        f"ytsearch20:{selected_query}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
            for item in data.get("entries", []):
                vid = item.get("id")
                title = item.get("title") or f"Video Xu Hướng {vid}"
                duration = item.get("duration") or 0
                if vid and len(vid) == 11 and vid not in uploaded and vid not in seen and (duration == 0 or duration >= 90):
                    seen.add(vid)
                    candidates.append({"id": vid, "title": title, "url": f"https://www.youtube.com/watch?v={vid}"})
        except Exception:
            pass

    channels = FALLBACK_CHANNELS.copy()
    random.shuffle(channels)
    ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    for channel_id in channels:
        try:
            r = requests.get(f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}", timeout=15)
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for entry in root.findall("atom:entry", ns):
                    vid_el = entry.find("yt:videoId", ns)
                    title_el = entry.find("atom:title", ns)
                    if vid_el is not None:
                        vid = vid_el.text.strip()
                        if vid not in uploaded and vid not in seen:
                            seen.add(vid)
                            title = title_el.text.strip() if title_el is not None else f"Video Hot {vid}"
                            candidates.append({"id": vid, "title": title, "url": f"https://www.youtube.com/watch?v={vid}"})
        except Exception:
            continue

    random.shuffle(candidates)
    if not candidates:
        raise RuntimeError("Không tìm thấy video ứng viên nào chưa đăng.")
    return candidates


def download_video_5min(video, raw_path, proxy):
    url = video["url"]
    if os.path.exists(raw_path):
        os.remove(raw_path)

    has_cookies = os.path.exists("cookies.txt") and os.path.getsize("cookies.txt") > 100
    cookie_args = ["--cookies", "cookies.txt"] if has_cookies else []
    proxy_args = ["--proxy", proxy] if proxy else []

    if has_cookies:
        print(">> [1/3] Đang tải bằng yt-dlp + cookies.txt + node...")
        cmd_cookies = [
            "yt-dlp",
            "--js-runtimes", "node",
            *cookie_args,
            "--download-sections", f"*0-{DURATION_SECONDS}",
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_cookies).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
            return True

    if has_cookies and proxy:
        print(f">> [2/3] Đang tải bằng yt-dlp + cookies.txt + proxy ({proxy.split('@')[-1]})...")
        cmd_both = [
            "yt-dlp",
            "--js-runtimes", "node",
            *cookie_args,
            *proxy_args,
            "--download-sections", f"*0-{DURATION_SECONDS}",
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_both).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
            return True

    if proxy:
        print(f">> [3/3] Đang tải qua proxy ({proxy.split('@')[-1]})...")
        cmd_proxy = [
            "yt-dlp",
            "--js-runtimes", "node",
            *proxy_args,
            "--extractor-args", "youtube:player_client=android_vr,ios,web",
            "--download-sections", f"*0-{DURATION_SECONDS}",
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_proxy).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
            return True

    return False


def sanitize_title(raw_title, fallback_title="Video Xu Huong 5 Phut"):
    cleaned = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(raw_title or ""))
    cleaned = cleaned.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = re.sub(r"\s+", " ", str(fallback_title or "Video Xu Huong 5 Phut")).strip()
    return cleaned[:95]


def generate_metadata_with_gemini(original_title):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    safe_orig = sanitize_title(original_title, "Video Xu Huong")
    fallback = {
        "title": sanitize_title(f"{safe_orig[:75]} | Ban Cat 5 Phut"),
        "description": f"Tong hop dien bien hap dan nhat trong 5 phut tu video: {safe_orig}\n\n#trending #xuhuong #videohay",
        "tags": ["trending", "xu huong", "video hot", "giai tri"],
        "intro_hook": "Chao mung cac ban quay tro lai! Day la nhung dien bien hap dan va kich tinh nhat trong 5 phut cua video dang gay bao hom nay. Cung xem ngay nhe!",
    }
    if not api_key:
        return fallback

    prompt = (
        f'Dựa trên tiêu đề video YouTube đang xu hướng: "{safe_orig}". '
        "Hãy trả về đúng 1 JSON hợp lệ (không thêm markdown) gồm 4 trường:\n"
        '{"title": "Tiêu đề tiếng Việt hấp dẫn, dưới 90 ký tự, không dùng ký tự < >", '
        '"description": "Mô tả tiếng Việt ngắn gọn 3 dòng kèm hashtag", '
        '"tags": ["tag1", "tag2", "tag3", "tag4", "tag5"], '
        '"intro_hook": "Lời dẫn mở đầu tiếng Việt tự nhiên khoảng 25-35 từ để đọc bằng AI ở đầu video"}'
    )

    for model_name in ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=30,
            )
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            text = text.replace("```json", "").replace("```", "").strip()
            data = json.loads(text)
            raw_t = data.get("title") or fallback["title"]
            raw_d = str(data.get("description") or fallback["description"]).strip() or fallback["description"]
            raw_tags = data.get("tags") if isinstance(data.get("tags"), list) else fallback["tags"]
            clean_tags = [str(t).strip()[:30] for t in raw_tags if str(t).strip()][:15]
            hook = str(data.get("intro_hook") or fallback["intro_hook"]).strip() or fallback["intro_hook"]
            return {
                "title": sanitize_title(raw_t, fallback["title"]),
                "description": raw_d[:4900],
                "tags": clean_tags or fallback["tags"],
                "intro_hook": hook,
            }
        except Exception as e:
            print(f"Cảnh báo model {model_name} lỗi: {e}")

    print("Dùng metadata mặc định an toàn.")
    return fallback


async def create_voiceover(text, audio_path):
    import edge_tts
    communicate = edge_tts.Communicate(text, TTS_VOICE)
    await communicate.save(audio_path)


def edit_video_5min(raw_path, voice_path, final_path):
    cmd = [
        "ffmpeg", "-y",
        "-i", raw_path,
        "-i", voice_path,
        "-t", str(DURATION_SECONDS),
        "-filter_complex",
        "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,unsharp=5:5:0.5:5:5:0.0,eq=contrast=1.04:saturation=1.06[v];"
        "[0:a]volume=0.85[a0];"
        "[1:a]volume=1.6[a1];"
        "[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[a]",
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        final_path,
    ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(youtube, video_path, meta):
    safe_title = sanitize_title(meta.get("title"), "Video Xu Huong 5 Phut")
    safe_desc = str(meta.get("description") or "Video tong hop hap dan.").strip()[:4900]
    safe_tags = [str(t).strip()[:30] for t in (meta.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": safe_title,
            "description": safe_desc,
            "tags": safe_tags,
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
    proxy = clean_proxy(os.environ.get("YT_PROXY", ""))
    youtube = get_youtube_service()

    print("1. Đang quét danh sách video xu hướng trên YouTube...")
    candidates = get_candidate_videos()

    raw_path = os.path.join(OUTPUT_DIR, "raw_input.mp4")
    voice_path = os.path.join(OUTPUT_DIR, "intro_voice.mp3")
    final_path = os.path.join(OUTPUT_DIR, "final_5min.mp4")

    selected_video = None
    for idx, video in enumerate(candidates[:6], start=1):
        print(f"2. Thử video #{idx}: {video['title']} ({video['url']})")
        if download_video_5min(video, raw_path, proxy):
            selected_video = video
            break
        print("-> Video này bị chặn tải, tự chuyển sang video tiếp theo...")

    if not selected_video:
        raise RuntimeError("Không tải được video nào. Hãy kiểm tra lại secret YT_COOKIES hoặc YT_PROXY.")

    print("3. Đang tạo tiêu đề & lời dẫn AI...")
    meta = generate_metadata_with_gemini(selected_video["title"])
    asyncio.run(create_voiceover(meta["intro_hook"], voice_path))

    print("4. Đang dựng & cắt đúng 5 phút bằng FFmpeg...")
    edit_video_5min(raw_path, voice_path, final_path)

    print("5. Đang đăng lên kênh YouTube...")
    upload_to_youtube(youtube, final_path, meta)
    save_uploaded_id(selected_video["id"], selected_video["title"])


if __name__ == "__main__":
    main()
