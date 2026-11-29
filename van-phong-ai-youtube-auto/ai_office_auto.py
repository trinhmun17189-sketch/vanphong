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
from google.genai import types
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================= CẤU HÌNH VIDEO 3 PHÚT + XU HƯỚNG 2026 =================
SEARCH_TOPICS = [
    "animation 2026",
    "cartoon 2026",
    "3d animation viral",
    "stickman fight animation",
    "anime action short",
    "funny animation viral",
]

MAX_VIDEO_SECONDS = 179.0  # Tối đa 3 phút (179s chuẩn Shorts)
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
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)
    return dest.exists() and dest.stat().st_size > 100_000


def fetch_from_pexels(topic: str, posted_ids: set[str]) -> dict | None:
    """Lấy video từ Pexels API nếu có PEXELS_API_KEY."""
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None

    q = urllib.parse.quote(topic)
    url = f"https://api.pexels.com/videos/search?query={q}&per_page=15"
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
        mp4_files.sort(key=lambda x: abs((x.get("height") or 1280) - 1280))
        if not mp4_files:
            continue

        chosen_url = mp4_files[0]["link"]
        if _download_file(chosen_url, RAW_VIDEO):
            return {
                "id": vid,
                "title": f"{topic.title()} #{v.get('id')}",
                "url": v.get("url", chosen_url),
            }
    return None


def _search_archive_docs(query_str: str) -> list[dict]:
    q = urllib.parse.quote(query_str)
    # Ưu tiên sắp xếp theo lượt tải (xu hướng) và mới nhất
    api_url = (
        f"https://archive.org/advancedsearch.php?q={q}"
        "&fl[]=identifier&fl[]=title"
        "&sort[]=downloads+desc"
        "&rows=20&page=1&output=json"
    )
    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; AI-Shorts-Bot/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("response", {}).get("docs", [])


def fetch_from_archive(topic: str, posted_ids: set[str]) -> dict | None:
    """Tìm clip hoạt hình xu hướng năm 2026 (có âm thanh gốc) trên Internet Archive."""
    # Bước 1: Ưu tiên tìm video đăng năm 2026
    docs = _search_archive_docs(
        f"({topic}) AND mediatype:movies AND format:MPEG4 AND year:2026"
    )
    # Bước 2: Nếu chủ đề đó ít video 2026 thì mở rộng sang 2025-2026 / phổ biến nhất
    if not docs:
        docs = _search_archive_docs(
            f"({topic}) AND mediatype:movies AND format:MPEG4"
        )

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
            # Nâng giới hạn lên 120MB để lấy được video dài 3 phút
            if name.lower().endswith(".mp4") and 500_000 < size < 120_000_000:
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
    """Tự động tìm và tải 1 clip hoạt hình xu hướng 2026."""
    posted_ids = set(load_posted_ids())
    topics = SEARCH_TOPICS.copy()
    random.shuffle(topics)

    for topic in topics:
        print(f"[1/5] Đang tìm clip xu hướng 2026 chủ đề: {topic}", flush=True)
        try:
            item = fetch_from_archive(topic, posted_ids)
            if item:
                print(f"-> Đã tải hoạt hình (có tiếng gốc): {item['title']}", flush=True)
                return item
        except Exception as exc:
            print(f"-> Nguồn Archive tạm bận ({exc}), thử Pexels...", flush=True)

        try:
            item = fetch_from_pexels(topic, posted_ids)
            if item:
                print(f"-> Đã tải từ Pexels: {item['title']}", flush=True)
                return item
        except Exception as exc:
            print(f"-> Pexels chưa dùng được ({exc}), thử chủ đề khác...", flush=True)

    raise RuntimeError("Hiện không tải được video từ các nguồn.")


def generate_script_and_metadata(source_title: str) -> dict:
    """Dùng Gemini viết câu dẫn mở đầu (hook) thật cuốn chỉ dài 5-8 giây."""
    print("[2/5] Đang tạo câu dẫn mở đầu & tiêu đề xu hướng 2026...", flush=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=20000),
            )
            prompt = f"""
Bạn là biên tập viên YouTube Shorts hoạt hình tiếng Việt cực bắt trend năm 2026.
Dựa vào tên clip gốc: "{source_title}"

Hãy trả về ĐÚNG 1 đối tượng JSON (không thêm markdown ```json) gồm các trường:
- "title": Tiêu đề YouTube Shorts tiếng Việt thật tò mò, bắt trend 2026, dưới 70 ký tự, có kèm #shorts.
- "description": Mô tả ngắn 2 dòng tiếng Việt kèm 4 hashtag (#shorts #xuhuong2026 #hoathinh #viral).
- "tags": Danh sách 6 từ khóa tiếng Việt xu hướng 2026.
- "narration": CHỈ 1-2 câu dẫn mở đầu thật thu hút, gây tò mò (dài khoảng 15-22 từ, đọc hết trong 5-7 giây đầu tiên rồi nhường lại tiếng gốc của phim). Không dùng emoji hay ký tự đặc biệt.
"""
            for model_name in GEMINI_MODELS:
                try:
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
                    print(f"-> Model '{model_name}' lỗi ({exc}), thử model tiếp...", flush=True)
        except Exception as exc:
            print(f"-> Gemini gặp sự cố ({exc}), dùng câu dẫn dự phòng.", flush=True)

    short_topic = source_title[:45].strip() or "Đoạn hoạt hình cực hot 2026"
    return {
        "title": f"{short_topic} - Đang gây bão 2026! #shorts",
        "description": f"Đoạn hoạt hình đang cực hot năm 2026: {short_topic}.\n#shorts #xuhuong2026 #hoathinh #viral",
        "tags": ["shorts", "xuhuong2026", "hoathinh", "viral", "trend2026", "giaitri"],
        "narration": "Khoan đã, đừng lướt qua! Xem ngay đoạn hoạt hình đang cực kỳ gây bão năm 2026 này nhé.",
    }


async def _make_tts(text: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text, VOICE_NAME, rate="+10%")
    await communicate.save(str(out_path))


def create_voiceover(text: str) -> None:
    print("[3/5] Đang tạo giọng đọc mở đầu tiếng Việt...", flush=True)
    if VOICE_FILE.exists():
        VOICE_FILE.unlink()
    asyncio.run(_make_tts(text, VOICE_FILE))
    print(f"-> Đã tạo giọng đọc: {VOICE_FILE}", flush=True)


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


def has_audio_stream(file_path: Path) -> bool:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=codec_type",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return "audio" in (res.stdout or "")


def render_final_short() -> None:
    """
    Dựng video dọc 9:16 (tối đa 3 phút - 179 giây):
    - Khúc đầu (trong lúc đọc voice): giảm nhỏ tiếng gốc xuống 15%, phát rõ giọng đọc Việt.
    - Phần còn lại sau khi đọc xong: tự động trả tiếng gốc video lên 100% đến hết video.
    """
    print("[4/5] Đang dựng video 9:16 (tối đa 3 phút) + trộn âm thanh gốc...", flush=True)
    if FINAL_VIDEO.exists():
        FINAL_VIDEO.unlink()

    voice_dur = get_media_duration(VOICE_FILE)
    raw_dur = get_media_duration(RAW_VIDEO)
    target_dur = min(max(raw_dur, voice_dur + 2.0), MAX_VIDEO_SECONDS)
    video_has_audio = has_audio_stream(RAW_VIDEO)

    v_filter = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v]"
    )

    if video_has_audio:
        a_filter = (
            f"[0:a]volume='if(lt(t,{voice_dur:.2f}),0.15,1.0)':eval=frame[orig_a];"
            "[1:a]volume=1.35[hook_a];"
            "[orig_a][hook_a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]"
        )
    else:
        a_filter = "[1:a]volume=1.35,apad[a]"

    filter_complex = f"{v_filter};{a_filter}"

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
    print(f"-> Đã xuất video hoàn chỉnh ({target_dur:.1f}s): {FINAL_VIDEO}", flush=True)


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
                "Thiếu Secret YouTube (YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN)."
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
    print("[5/5] Đang đăng video lên YouTube Shorts...", flush=True)
    youtube = get_youtube_service()

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"],
            "tags": meta.get("tags", ["shorts", "xuhuong2026"]),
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
    print(f"-> ĐĂNG THÀNH CÔNG! Link: https://youtube.com/shorts/{video_id}", flush=True)
    return video_id


def main() -> None:
    video = fetch_latest_short()
    meta = generate_script_and_metadata(video["title"])
    create_voiceover(meta["narration"])
    render_final_short()
    upload_to_youtube(meta)
    save_posted_id(video["id"])
    print("HOÀN TẤT TOÀN BỘ QUY TRÌNH!", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[LỖI] {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
