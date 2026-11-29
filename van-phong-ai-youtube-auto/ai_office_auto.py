import os
import sys
import json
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
SEARCH_QUERY = "xu hướng việt nam mới nhất 2026"
PRIVACY_STATUS = "public"       # "public" (công khai) hoặc "unlisted" (không công khai)
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
HISTORY_FILE = "uploaded_ids.txt"

FALLBACK_CHANNELS = [
    "UCbKWv2x9t6u8yZoB3KcPtnw",  # Alan Becker
    "UCX6OQ3DkcsbYNE6H8uQQuVA",  # MrBeast
    "UC-lHJZR3Gqxm24_Vd_AJ5Yw",  # PewDiePie
]
# ====================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)


def setup_cookies():
    """Luôn ghi đè cookies.txt từ secret YT_COOKIES nếu có (tránh dùng nhầm file cũ hết hạn)."""
    yt_cookies = os.environ.get("YT_COOKIES", "").strip()
    if yt_cookies:
        with open("cookies.txt", "w", encoding="utf-8") as f:
            f.write(yt_cookies)


def get_youtube_service():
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


def get_candidate_videos():
    """Trả về danh sách nhiều video ứng viên để nếu 1 video bị chặn IP thì tự thử video kế tiếp."""
    uploaded = load_uploaded_ids()
    candidates = []
    seen = set()

    query = SEARCH_QUERY.strip() or "trending vietnam"
    cmd = ["yt-dlp", "--flat-playlist", "--dump-single-json", f"ytsearch15:{query}"]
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

    ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    for channel_id in FALLBACK_CHANNELS:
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

    if not candidates:
        raise RuntimeError("Không tìm thấy video ứng viên nào chưa đăng.")
    return candidates


def download_via_piped_or_invidious(video_id, raw_path):
    """Lấy luồng MP4 trực tiếp qua các server Piped/Invidious không cần cookies."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    piped_instances = [
        "https://pipedapi.kavin.rocks",
        "https://pipedapi.adminforge.de",
        "https://api.piped.private.coffee",
        "https://pipedapi.drgns.space",
    ]
    for base in piped_instances:
        try:
            r = requests.get(f"{base}/streams/{video_id}", headers=headers, timeout=15)
            if r.status_code != 200:
                continue
            data = r.json()
            # Ưu tiên videoStreams có sẵn tiếng (videoOnly == False)
            streams = [
                s for s in data.get("videoStreams", [])
                if not s.get("videoOnly", True) and s.get("url") and "mp4" in s.get("mimeType", "")
            ]
            if streams:
                stream_url = streams[0]["url"]
                with requests.get(stream_url, headers=headers, stream=True, timeout=90) as resp:
                    if resp.status_code == 200:
                        with open(raw_path, "wb") as f:
                            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                                if chunk:
                                    f.write(chunk)
                        if os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
                            return True
        except Exception:
            continue

    invidious_instances = [
        "https://inv.nadeko.net",
        "https://invidious.nerdvpn.de",
        "https://yewtu.be",
    ]
    for base in invidious_instances:
        try:
            r = requests.get(f"{base}/api/v1/videos/{video_id}", headers=headers, timeout=15)
            if r.status_code != 200:
                continue
            formats = r.json().get("formatStreams", [])
            mp4s = [f for f in formats if "mp4" in f.get("type", "") and f.get("url")]
            if mp4s:
                with requests.get(mp4s[0]["url"], headers=headers, stream=True, timeout=90) as resp:
                    if resp.status_code == 200:
                        with open(raw_path, "wb") as f:
                            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                                if chunk:
                                    f.write(chunk)
                        if os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
                            return True
        except Exception:
            continue
    return False


def download_video_5min(video, raw_path):
    """Tải video bằng 4 phương pháp liên hoàn (có cookies, không cookies, Piped/Invidious)."""
    url = video["url"]
    vid = video["id"]
    if os.path.exists(raw_path):
        os.remove(raw_path)

    # Lớp 1: yt-dlp kèm cookies.txt (nếu có)
    if os.path.exists("cookies.txt") and os.path.getsize("cookies.txt") > 50:
        print(">> [1/4] Thử tải bằng yt-dlp + cookies.txt...")
        cmd1 = [
            "yt-dlp",
            "--cookies", "cookies.txt",
            "--extractor-args", "youtube:player_client=web,mweb",
            "-f", "18/best[height<=720][ext=mp4]/best[ext=mp4]",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd1).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
            return True

    # Lớp 2: yt-dlp không dùng cookies (tránh lỗi cookies hết hạn) với client tv / android_vr
    print(">> [2/4] Thử tải bằng yt-dlp (tv/android_vr không cookies)...")
    cmd2 = [
        "yt-dlp",
        "--extractor-args", "youtube:player_client=tv,android_vr",
        "-f", "18/best[height<=720][ext=mp4]/best[ext=mp4]",
        "-o", raw_path,
        url,
    ]
    if subprocess.run(cmd2).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
        return True

    # Lớp 3: Tải qua Piped / Invidious API (không đụng trực tiếp YouTube)
    print(">> [3/4] Thử tải qua Piped / Invidious...")
    if download_via_piped_or_invidious(vid, raw_path):
        return True

    # Lớp 4: Thử các Cobalt instance cộng đồng mở
    print(">> [4/4] Thử tải qua Cobalt mirror...")
    for cobalt_url in ["https://cobalt-api.meowing.de/", "https://capi.3kh0.net/"]:
        try:
            resp = requests.post(
                cobalt_url,
                headers={"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                json={"url": url, "videoQuality": "720"},
                timeout=20,
            )
            if resp.status_code == 200:
                dl_url = resp.json().get("url")
                if dl_url:
                    with requests.get(dl_url, stream=True, timeout=90) as r:
                        if r.status_code == 200:
                            with open(raw_path, "wb") as f:
                                for chunk in r.iter_content(chunk_size=1024 * 1024):
                                    if chunk:
                                        f.write(chunk)
                            if os.path.exists(raw_path) and os.path.getsize(raw_path) > 500_000:
                                return True
        except Exception:
            continue

    return False


def generate_metadata_with_gemini(original_title):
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

    print("1. Đang quét danh sách video xu hướng trên YouTube...")
    candidates = get_candidate_videos()

    raw_path = os.path.join(OUTPUT_DIR, "raw_input.mp4")
    voice_path = os.path.join(OUTPUT_DIR, "intro_voice.mp3")
    final_path = os.path.join(OUTPUT_DIR, "final_5min.mp4")

    selected_video = None
    for idx, video in enumerate(candidates[:6], start=1):
        print(f"2. Thử video #{idx}: {video['title']} ({video['url']})")
        if download_video_5min(video, raw_path):
            selected_video = video
            break
        print("-> Video này bị chặn tải trên server, tự chuyển sang video tiếp theo...")

    if not selected_video:
        raise RuntimeError("Cả 6 video ứng viên đều bị chặn tải. Bạn cần cập nhật lại secret YT_COOKIES mới từ trình duyệt.")

    print("3. Đang tạo tiêu đề & lời dẫn AI...")
    meta = generate_metadata_with_gemini(selected_video["title"])
    asyncio.run(create_voiceover(meta["intro_hook"], voice_path))

    print("4. Đang dựng & cắt đúng 5 phút bằng FFmpeg...")
    edit_video_5min(raw_path, voice_path, final_path)

    print("5. Đang đăng lên kênh YouTube...")
    upload_to_youtube(youtube, final_path, meta)
    save_uploaded_id(selected_video["id"])


if __name__ == "__main__":
    main()
