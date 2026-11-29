import asyncio
import json
import os
import random
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import edge_tts
from google import genai
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================= CẤU HÌNH TỰ ĐỘNG LẤY VIDEO & ĐĂNG SHORTS =================
SEARCH_TOPICS = [
    "action fight",
    "parkour tricks",
    "satisfying motion",
    "gaming neon",
    "street workout",
    "futuristic technology",
]

VOICE_NAME = "vi-VN-NamMinhNeural"  # Giọng nam tiếng Việt
GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
POSTED_FILE = BASE_DIR / "posted_topics.json"
RAW_VIDEO = OUTPUT_DIR / "raw_short.mp4"
VOICE_FILE = OUTPUT_DIR / "voice.mp3"
FINAL_VIDEO = OUTPUT_DIR / "final_short.mp4"


def load_posted_ids() -> list[str]:
    if not POSTED_FILE.exists():
        return []
    try:
        data = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_posted_id(video_id: str) -> None:
    posted = load_posted_ids()
    if video_id not in posted:
        posted.append(video_id)
    POSTED_FILE.write_text(
        json.dumps(posted, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _download_file(url: str, dest: Path) -> bool:
    if dest.exists():
        dest.unlink()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)
    return dest.exists() and dest.stat().st_size > 100_000


def fetch_from_pexels(topic: str, posted_ids: set[str]) -> dict | None:
    """Lấy video clip từ Pexels API nếu có cấu hình PEXELS_API_KEY."""
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None

    q = urllib.parse.quote(topic)
    url = f"https://api.pexels.com/videos/search?query={q}&per_page=15&orientation=portrait"
    req = urllib.request.Request(url, headers={"Authorization": api_key})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    videos = payload.get("videos", [])
    random.shuffle(videos)

    for v in videos:
        vid = f"pexels_{v.get('id')}"
        if vid in posted_ids:
            continue
        files = v.get("video_files", [])
        mp4_files = [
            f for f in files
            if f.get("file_type") == "video/mp4" and f.get("link")
        ]
        # Ưu tiên độ phân giải vừa phải để tải nhanh trên GitHub
        mp4_files.sort(key=lambda x: abs((x.get("height") or 1280) - 1280))
        if not mp4_files:
            continue

        chosen_url = mp4_files[0]["link"]
        if _download_file(chosen_url, RAW_VIDEO):
            return {
                "id": vid,
                "title": f"{topic.title()} Clip #{v.get('id')}",
                "url": v.get("url", chosen_url),
            }
    return None


def fetch_from_archive(topic: str, posted_ids: set[str]) -> dict | None:
    """Nguồn dự phòng miễn phí không cần API key và không bị chặn bot (Internet Archive)."""
    q = urllib.parse.quote(f"({topic}) AND mediatype:movies AND format:MPEG4")
    api_url = (
        f"https://archive.org/advancedsearch.php?q={q}"
        "&fl[]=identifier&fl[]=title&rows=15&page=1&output=json"
    )
    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Shorts-Bot/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    docs = data.get("response", {}).get("docs", [])
    random.shuffle(docs)

    for doc in docs:
        ident = doc.get("identifier")
        if not ident:
            continue
        vid = f"ia_{ident}"
        if vid in posted_ids:
            continue

        meta_url = f"https://archive.org/metadata/{urllib.parse.quote(ident)}"
        m_req = urllib.request.Request(
            meta_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Shorts-Bot/1.0)"},
        )
        try:
            with urllib.request.urlopen(m_req, timeout=30) as m_resp:
                meta = json.loads(m_resp.read().decode("utf-8"))
        except Exception:
            continue

        mp4_candidates = []
        for f_info in meta.get("files", []):
            name = f_info.get("name", "")
            size = int(f_info.get("size") or 0)
            if name.lower().endswith(".mp4") and 200_000 < size < 35_000_000:
                mp4_candidates.append(name)

        if not mp4_candidates:
            continue

        chosen_file = random.choice(mp4_candidates)
        dl_url = f"https://archive.org/download/{urllib.parse.quote(ident)}/{urllib.parse.quote(chosen_file)}"
        try:
            if _download_file(dl_url, RAW_VIDEO):
                title = doc.get("title") or ident
                if isinstance(title, list):
                    title = title[0]
                return {
                    "id": vid,
                    "title": str(title),
                    "url": dl_url,
                }
        except Exception:
            continue

    return None


def fetch_latest_short() -> dict:
    """Tự động tìm và tải video nguồn không bị chặn bot."""
    posted_ids = set(load_posted_ids())
    topics = SEARCH_TOPICS.copy()
    random.shuffle(topics)

    for topic in topics:
        print(f"[1/5] Đang tìm video nguồn chủ đề: {topic}")
        try:
            item = fetch_from_pexels(topic, posted_ids)
            if item:
                print(f"-> Đã tải từ Pexels: {item['title']}")
                return item
        except Exception as exc:
            print(f"-> Pexels chưa dùng được ({exc}), chuyển sang nguồn mở...")

        try:
            item = fetch_from_archive(topic, posted_ids)
            if item:
                print(f"-> Đã tải từ nguồn mở: {item['title']}")
                return item
        except Exception as exc:
            print(f"-> Nguồn mở tạm bận ({exc}), thử chủ đề khác...")

    raise RuntimeError("Hiện không tải được video nguồn từ các kênh dự phòng.")


def generate_script_and_metadata(source_title: str) -> dict:
    """Dùng Gemini viết kịch bản lồng tiếng ngắn + tiêu đề/mô tả YouTube Shorts."""
    print("[2/5] Đang tạo kịch bản & tiêu đề bằng Gemini...", flush=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=20000),
            )
            prompt = f"""
Bạn là biên tập viên YouTube Shorts tiếng Việt chuyên làm video giải trí cuốn hút.
Dựa vào chủ đề/tiêu đề video gốc: "{source_title}"

Hãy trả về ĐÚNG 1 đối tượng JSON (không thêm markdown ```json) gồm các trường:
- "title": Tiêu đề YouTube Shorts tiếng Việt thật tò mò, dưới 70 ký tự, có kèm #shorts.
- "description": Mô tả ngắn 2-3 dòng tiếng Việt kèm 4 hashtag liên quan (#shorts #viral #giaitri #xuhuong).
- "tags": Danh sách 6 từ khóa tiếng Việt.
- "narration": Lời bình luận lồng tiếng Việt tự nhiên, kịch tính, dài khoảng 35-55 từ (đọc hết trong 15-25 giây), không dùng emoji hay ký tự đặc biệt.
"""
            for model_name in GEMINI_MODELS:
                print(f"-> Thử model Gemini: {model_name}", flush=True)
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                )
                raw_text = (response.text or "").strip()
                if raw_text.startswith("```"):
                    raw_text = raw_text.strip("`").replace("json", "", 1).strip()
                data = json.loads(raw_text)
                if data.get("title") and data.get("narration"):
                    print(f"-> Thành công với model: {model_name}", flush=True)
                    return data
        except Exception as exc:
            print(f"-> Gemini gặp sự cố ({exc}), dùng kịch bản dự phòng để không bị đứng.", flush=True)

    short_topic = source_title[:45].strip() or "Khoảnh khắc cực cháy"
    return {
        "title": f"{short_topic} - Xem ngay kẻo lỡ! #shorts",
        "description": f"Tổng hợp clip giải trí hấp dẫn: {short_topic}.\n#shorts #viral #giaitri #xuhuong",
        "tags": ["shorts", "viral", "giaitri", "xuhuong", "clip hay", "thinh hanh"],
        "narration": "Cảnh quay cực kỳ cuốn hút khiến ai xem cũng phải dán mắt vào màn hình. Theo dõi ngay để không bỏ lỡ những khoảnh khắc đỉnh cao tiếp theo.",
    }

async def _make_tts(text: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text, VOICE_NAME, rate="+8%")
    await communicate.save(str(out_path))


def create_voiceover(text: str) -> None:
    print("[3/5] Đang tạo giọng đọc tiếng Việt...")
    if VOICE_FILE.exists():
        VOICE_FILE.unlink()
    asyncio.run(_make_tts(text, VOICE_FILE))
    print(f"-> Đã tạo giọng đọc: {VOICE_FILE}")


def get_media_duration(file_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def render_final_short() -> None:
    """Ghép video dọc 9:16 (1080x1920), tự lặp hình khớp giọng đọc, trộn tiếng Việt."""
    print("[4/5] Đang dựng video Shorts 9:16 bằng FFmpeg...")
    if FINAL_VIDEO.exists():
        FINAL_VIDEO.unlink()

    voice_dur = get_media_duration(VOICE_FILE)
    target_dur = min(max(voice_dur + 0.8, 10.0), 59.0)

    filter_complex = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v];"
        "[1:a]volume=1.3[a]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1",
        "-i", str(RAW_VIDEO),
        "-i", str(VOICE_FILE),
        "-filter_complex", filter_complex,
        "-map", "[v]",
        "-map", "[a]",
        "-t", f"{target_dur:.2f}",
        "-c:v", "libx264",
        "-preset", "fast",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        str(FINAL_VIDEO),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not FINAL_VIDEO.exists():
        raise RuntimeError(f"Lỗi dựng video FFmpeg:\n{res.stderr}")
    print(f"-> Đã xuất video hoàn chỉnh: {FINAL_VIDEO}")


def get_youtube_service():
    """Hỗ trợ đầy đủ YT_CLIENT_ID / YOUTUBE_CLIENT_ID và YOUTUBE_TOKEN_JSON."""
    token_json = os.getenv("YOUTUBE_TOKEN_JSON")
    if token_json:
        info = json.loads(token_json)
        creds = Credentials.from_authorized_user_info(info)
    else:
        client_id = os.getenv("YT_CLIENT_ID") or os.getenv("YOUTUBE_CLIENT_ID")
        client_secret = os.getenv("YT_CLIENT_SECRET") or os.getenv("YOUTUBE_CLIENT_SECRET")
        refresh_token = os.getenv("YT_REFRESH_TOKEN") or os.getenv("YOUTUBE_REFRESH_TOKEN")
        if not all([client_id, client_secret, refresh_token]):
            raise RuntimeError(
                "Thiếu Secret YouTube (YT_CLIENT_ID, YT_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN)."
            )
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
            scopes=["https://www.googleapis.com/auth/youtube.upload"],
        )

    if not creds.valid:
        creds.refresh(Request())

    return build("youtube", "v3", credentials=creds)


def upload_to_youtube(meta: dict) -> str:
    print("[5/5] Đang đăng video lên YouTube Shorts...")
    youtube = get_youtube_service()

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"],
            "tags": meta.get("tags", ["shorts", "viral"]),
            "categoryId": "24",
        },
        "status": {
            "privacyStatus": os.getenv("YOUTUBE_PRIVACY", "public"),
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        str(FINAL_VIDEO),
        mimetype="video/mp4",
        resumable=True,
    )
    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )
    response = request.execute()
    video_id = response["id"]
    print(f"-> ĐĂNG THÀNH CÔNG! Link: https://youtube.com/shorts/{video_id}")
    return video_id


def main() -> None:
    video = fetch_latest_short()
    meta = generate_script_and_metadata(video["title"])
    create_voiceover(meta["narration"])
    render_final_short()
    upload_to_youtube(meta)
    save_posted_id(video["id"])
    print("HOÀN TẤT TOÀN BỘ QUY TRÌNH!")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[LỖI] {exc}", file=sys.stderr)
        sys.exit(1)
