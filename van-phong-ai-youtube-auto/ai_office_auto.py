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

# ================== CẤU HÌNH NGÁCH STICKMAN SHORTS ==================
CLIP_DOWNLOAD_SECONDS = 60      # Tải 60s gốc
FINAL_SHORTS_SECONDS = 55       # Xuất tối đa 55s để YouTube luôn tính là Shorts
PRIVACY_STATUS = "public"       # "public" hoặc "unlisted"
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
HISTORY_FILE = "uploaded_ids.txt"
TOPICS_HISTORY_FILE = "posted_topics.json"

# Bộ từ khóa xoay vòng đúng ngách Stickman hành động / hài hước
STICKMAN_QUERIES = [
    "stickman fight animation epic",
    "stickman battle animation smooth",
    "stickman funny animation short",
    "stickman parkour action animation",
    "stickman vs boss fight animation",
    "stickman ninja fight animation",
]

# Chỉ giữ kênh chuẩn ngách hoạt hình Stickman (đã bỏ MrBeast, PewDiePie)
FALLBACK_CHANNELS = [
    "UCbKWv2x9t6u8yZoB3KcPtnw",  # Alan Becker
]
# ====================================================================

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

    # Chọn ngẫu nhiên 2 từ khóa Stickman mỗi lần chạy để đa dạng nhưng vẫn đúng ngách
    selected_queries = random.sample(STICKMAN_QUERIES, k=min(2, len(STICKMAN_QUERIES)))
    for query in selected_queries:
        print(f">> Đang tìm nguồn Stickman với từ khóa: {query}")
        cmd = [
            "yt-dlp",
            "--js-runtimes", "node",
            "--flat-playlist",
            "--dump-single-json",
            f"ytsearch12:{query}",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and res.stdout.strip():
            try:
                data = json.loads(res.stdout)
                for item in data.get("entries", []):
                    vid = item.get("id")
                    title = item.get("title") or f"Stickman Battle {vid}"
                    duration = item.get("duration") or 0
                    # Lọc video từ 35 giây đến 15 phút để đảm bảo là hoạt hình hành động chuẩn
                    if (
                        vid
                        and len(vid) == 11
                        and vid not in uploaded
                        and vid not in seen
                        and (duration == 0 or 35 <= duration <= 900)
                    ):
                        seen.add(vid)
                        candidates.append({
                            "id": vid,
                            "title": title,
                            "duration": duration,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                        })
            except Exception:
                pass

    # Nguồn dự phòng từ kênh Stickman chuẩn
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
                            title = title_el.text.strip() if title_el is not None else f"Stickman Hot {vid}"
                            candidates.append({
                                "id": vid,
                                "title": title,
                                "duration": 120,
                                "url": f"https://www.youtube.com/watch?v={vid}",
                            })
        except Exception:
            continue

    random.shuffle(candidates)
    if not candidates:
        raise RuntimeError("Không tìm thấy video Stickman nào chưa đăng.")
    return candidates


def download_video_clip(video, raw_path, proxy):
    url = video["url"]
    if os.path.exists(raw_path):
        os.remove(raw_path)

    # Nếu video dài >= 85s thì bỏ qua 15s intro, cắt thẳng vào đoạn hành động
    duration = video.get("duration") or 0
    start_sec = 15 if duration >= 85 else 0
    end_sec = start_sec + CLIP_DOWNLOAD_SECONDS
    section_range = f"*{start_sec}-{end_sec}"

    has_cookies = os.path.exists("cookies.txt") and os.path.getsize("cookies.txt") > 100
    cookie_args = ["--cookies", "cookies.txt"] if has_cookies else []
    proxy_args = ["--proxy", proxy] if proxy else []

    if has_cookies:
        print(f">> [1/3] Đang tải đoạn {section_range} bằng yt-dlp + cookies.txt...")
        cmd_cookies = [
            "yt-dlp",
            "--js-runtimes", "node",
            *cookie_args,
            "--extractor-args", "youtube:player_client=web",
            "--download-sections", section_range,
            "-f", "18/best[height<=720][ext=mp4]/best[ext=mp4]",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_cookies).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 200_000:
            return True

    if has_cookies and proxy:
        print(f">> [2/3] Đang tải đoạn {section_range} bằng cookies.txt + proxy...")
        cmd_both = [
            "yt-dlp",
            "--js-runtimes", "node",
            *cookie_args,
            *proxy_args,
            "--extractor-args", "youtube:player_client=web,mweb",
            "--download-sections", section_range,
            "-f", "18/best[height<=720][ext=mp4]/best[ext=mp4]",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_both).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 200_000:
            return True

    if proxy:
        print(f">> [3/3] Đang tải đoạn {section_range} qua proxy...")
        cmd_proxy = [
            "yt-dlp",
            "--js-runtimes", "node",
            *proxy_args,
            "--extractor-args", "youtube:player_client=android_vr,ios,web",
            "--download-sections", section_range,
            "-f", "18/best[height<=720][ext=mp4]/best[ext=mp4]",
            "--merge-output-format", "mp4",
            "-o", raw_path,
            url,
        ]
        if subprocess.run(cmd_proxy).returncode == 0 and os.path.exists(raw_path) and os.path.getsize(raw_path) > 200_000:
            return True

    return False


def sanitize_title(raw_title, fallback_title="Trận Chiến Người Que Cực Đỉnh #shorts"):
    cleaned = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(raw_title or ""))
    cleaned = cleaned.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = fallback_title
    if "#shorts" not in cleaned.lower():
        cleaned = f"{cleaned[:82]} #shorts"
    return cleaned[:95]


def generate_metadata_with_gemini(original_title):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    safe_orig = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(original_title or "Stickman Fight")).strip()
    fallback = {
        "title": sanitize_title(f"Người Que Đại Chiến Cực Mãn Nhãn | {safe_orig[:45]} #shorts"),
        "description": (
            f"Pha giao tranh cực đỉnh của các chiến binh người que! Đừng quên bấm Like và Đăng ký để xem thêm hoạt hình Stickman mỗi ngày.\n\n"
            "#shorts #stickman #hoathinh #nguoique #animation"
        ),
        "tags": ["shorts", "stickman", "hoạt hình người que", "stickman fight", "animation", "hành động"],
        "intro_hook": "Pha đối đầu người que này tốc độ đến mức bạn không dám chớp mắt đâu, xem hết cuối clip nhé!",
    }
    if not api_key:
        return fallback

    prompt = (
        f'Dựa trên video hoạt hình Stickman có tiêu đề gốc: "{safe_orig}". '
        "Hãy viết nội dung chuẩn YouTube Shorts tiếng Việt, trả về đúng 1 JSON hợp lệ (không thêm markdown) gồm 4 trường:\n"
        '{"title": "Tiêu đề tiếng Việt ngắn gọn, kịch tính, gây tò mò cho video hoạt hình người que, dưới 65 ký tự, kết thúc bằng #shorts", '
        '"description": "Mô tả tiếng Việt 2 dòng cuốn hút kèm hashtag #shorts #stickman #nguoique #hoathinh", '
        '"tags": ["shorts", "stickman", "người que", "hoạt hình", "stickman fight", "animation"], '
        '"intro_hook": "1 câu dẫn mở đầu tiếng Việt cực ngắn (15-20 từ), giọng hào hứng gây tò mò để giữ chân người xem trong 3 giây đầu"}'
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
        print(f"Cảnh báo Gemini lỗi, dùng metadata mặc định: {e}")
        return fallback


async def create_voiceover(text, audio_path):
    import edge_tts
    # Tăng tốc độ đọc +10% cho hợp nhịp YouTube Shorts
    communicate = edge_tts.Communicate(text, TTS_VOICE, rate="+10%")
    await communicate.save(audio_path)


def edit_video_shorts(raw_path, voice_path, final_path):
    """
    Dựng chuẩn YouTube Shorts 9:16 (1080x1920):
    - Tự tạo nền mờ cho video ngang (xóa sạch viền đen).
    - Tăng nhẹ tốc độ 1.05x + tăng tương phản/độ rực màu để cuốn mắt và tránh trùng hash.
    - Trộn giọng hook tiếng Việt vào đầu video.
    """
    filter_complex = (
        "[0:v]setpts=0.952*PTS,split=2[bg][fg];"
        "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,boxblur=25:5,eq=brightness=-0.12[bg_blur];"
        "[fg]scale=1080:1920:force_original_aspect_ratio=decrease,setsar=1,eq=contrast=1.06:saturation=1.12[fg_scaled];"
        "[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2[v];"
        "[0:a]atempo=1.05,volume=0.65[a0];"
        "[1:a]volume=1.5[a1];"
        "[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[a]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-i", raw_path,
        "-i", voice_path,
        "-t", str(FINAL_SHORTS_SECONDS),
        "-filter_complex", filter_complex,
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-r", "30",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        final_path,
    ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(youtube, video_path, meta):
    safe_title = sanitize_title(meta.get("title"), "Trận Chiến Người Que Cực Đỉnh #shorts")
    safe_desc = str(meta.get("description") or "Hoạt hình Stickman cực cuốn! #shorts #stickman").strip()[:4900]
    safe_tags = [str(t).strip()[:30] for t in (meta.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": safe_title,
            "description": safe_desc,
            "tags": safe_tags,
            "categoryId": "1",  # 1 = Film & Animation (đúng tệp hoạt hình)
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
            print(f"Đang đăng YouTube Shorts: {int(status.progress() * 100)}%")
    print(f"ĐĂNG SHORTS THÀNH CÔNG! Link: https://youtube.com/shorts/{response['id']}")
    return response["id"]


def main():
    setup_cookies()
    proxy = clean_proxy(os.environ.get("YT_PROXY", ""))
    youtube = get_youtube_service()

    print("1. Đang quét danh sách hoạt hình Stickman trên YouTube...")
    candidates = get_candidate_videos()

    raw_path = os.path.join(OUTPUT_DIR, "raw_input.mp4")
    voice_path = os.path.join(OUTPUT_DIR, "intro_voice.mp3")
    final_path = os.path.join(OUTPUT_DIR, "final_shorts.mp4")

    selected_video = None
    for idx, video in enumerate(candidates[:8], start=1):
        print(f"2. Thử video #{idx}: {video['title']} ({video['url']})")
        if download_video_clip(video, raw_path, proxy):
            selected_video = video
            break
        print("-> Video này bị chặn tải, tự chuyển sang video tiếp theo...")

    if not selected_video:
        raise RuntimeError("Không tải được video nào. Hãy kiểm tra lại secret YT_COOKIES hoặc YT_PROXY.")

    print("3. Đang tạo tiêu đề & câu hook Shorts bằng Gemini...")
    meta = generate_metadata_with_gemini(selected_video["title"])
    asyncio.run(create_voiceover(meta["intro_hook"], voice_path))

    print("4. Đang dựng chuẩn Shorts 9:16 (55 giây) bằng FFmpeg...")
    edit_video_shorts(raw_path, voice_path, final_path)

    print("5. Đang đăng lên kênh YouTube Shorts...")
    upload_to_youtube(youtube, final_path, meta)
    save_uploaded_id(selected_video["id"], selected_video["title"])


if __name__ == "__main__":
    main()
