import asyncio
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import edge_tts
from google import genai
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================= CẤU HÌNH TỰ ĐỘNG QUÉT SHORTS =================
SEARCH_TOPICS = [
    "stickman fight animation #shorts",
    "satisfying moments #shorts",
    "funny moments viral #shorts",
    "amazing skills #shorts",
    "action animation #shorts",
    "epic gaming moments #shorts",
]

VOICE_NAME = "vi-VN-NamMinhNeural"  # Giọng nam tiếng Việt
GEMINI_MODEL = "gemini-2.5-flash"

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
POSTED_FILE = BASE_DIR / "posted_topics.json"
COOKIES_FILE = OUTPUT_DIR / "cookies.txt"
RAW_VIDEO = OUTPUT_DIR / "raw_short.mp4"
VOICE_FILE = OUTPUT_DIR / "voice.mp3"
FINAL_VIDEO = OUTPUT_DIR / "final_short.mp4"


def prepare_cookies_file() -> Path | None:
    """Chuẩn hóa nội dung YT_COOKIES thành file Netscape hợp lệ nếu có."""
    raw = os.getenv("YT_COOKIES", "").strip()
    if not raw:
        return None

    lines = [line.strip("\r") for line in raw.splitlines() if line.strip()]
    if not lines:
        return None

    # Nếu người dùng dán thiếu header Netscape thì bổ sung để yt-dlp đọc chuẩn
    if not lines[0].startswith("# Netscape HTTP Cookie File"):
        lines.insert(0, "# Netscape HTTP Cookie File")

    COOKIES_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return COOKIES_FILE


def get_ytdlp_auth_args(use_cookies: bool = True) -> list[str]:
    """Lấy tham số xác thực cho yt-dlp (ưu tiên cookies hợp lệ, fallback android,ios)."""
    cookie_path = prepare_cookies_file() if use_cookies else None
    if cookie_path and cookie_path.exists():
        return ["--cookies", str(cookie_path)]
    return ["--extractor-args", "youtube:player_client=android,ios"]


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


def _run_ytdlp_search(query: str) -> tuple[list[dict], str]:
    """Quét danh sách video theo từ khóa; nếu cookies lỗi thì thử lại bằng android,ios."""
    last_err = ""
    for use_cookies in (True, False):
        auth_args = get_ytdlp_auth_args(use_cookies=use_cookies)
        if not use_cookies and not os.getenv("YT_COOKIES", "").strip():
            break

        cmd_list = [
            "yt-dlp",
            "--flat-playlist",
            "--dump-json",
            "--no-warnings",
            *auth_args,
            query,
        ]
        res = subprocess.run(cmd_list, capture_output=True, text=True, check=False)
        if res.returncode == 0 and res.stdout.strip():
            items = []
            for line in res.stdout.splitlines():
                if line.strip():
                    items.append(json.loads(line))
            return items, ""

        err_lines = [l.strip() for l in (res.stderr or "").splitlines() if l.strip()]
        last_err = err_lines[-1] if err_lines else "Không rõ lỗi quét"
        if use_cookies:
            print("-> Cookies không quét được danh sách, thử chế độ dự phòng...")

    return [], last_err


def _download_video_with_fallback(url: str) -> tuple[bool, str]:
    """Tải video bằng nhiều phương án client để tránh lỗi xác thực bot."""
    if RAW_VIDEO.exists():
        RAW_VIDEO.unlink()

    attempts: list[list[str]] = []
    if prepare_cookies_file():
        attempts.append(["--cookies", str(COOKIES_FILE)])
    attempts.extend([
        ["--extractor-args", "youtube:player_client=android,ios"],
        ["--extractor-args", "youtube:player_client=mweb"],
        ["--extractor-args", "youtube:player_client=tv_embedded"],
    ])

    last_stderr = ""
    for idx, extra_args in enumerate(attempts, start=1):
        cmd_dl = [
            "yt-dlp",
            "-f", "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--merge-output-format", "mp4",
            "--no-warnings",
            *extra_args,
            "-o", str(RAW_VIDEO),
            url,
        ]
        dl = subprocess.run(cmd_dl, capture_output=True, text=True, check=False)
        if dl.returncode == 0 and RAW_VIDEO.exists() and RAW_VIDEO.stat().st_size > 0:
            return True, ""

        if RAW_VIDEO.exists():
            RAW_VIDEO.unlink()
        err_lines = [l.strip() for l in (dl.stderr or "").splitlines() if l.strip()]
        last_stderr = "\n".join(err_lines[-6:]) if err_lines else "Lỗi không xác định"
        print(f"-> Lần tải {idx}/{len(attempts)} chưa thành công, thử phương án khác...")

    return False, last_stderr


def fetch_latest_short() -> dict:
    """Tự quét và tải 1 video Shorts phù hợp từ danh sách chủ đề ngẫu nhiên."""
    posted_ids = set(load_posted_ids())
    topics = SEARCH_TOPICS.copy()
    random.shuffle(topics)

    last_err = ""
    for topic in topics:
        query = f"ytsearch15:{topic}"
        print(f"[1/5] Đang quét Shorts: {topic}")

        items, err = _run_ytdlp_search(query)
        if err:
            last_err = err
            print(f"-> Bỏ qua '{topic}': {last_err}")
            continue

        candidates = []
        for item in items:
            vid = item.get("id")
            duration = item.get("duration") or 0
            if not vid or vid in posted_ids:
                continue
            if duration and (duration < 6 or duration > 60):
                continue
            candidates.append({
                "id": vid,
                "title": item.get("title", "Viral Short"),
                "url": f"https://www.youtube.com/watch?v={vid}",
            })

        random.shuffle(candidates)
        for chosen in candidates[:4]:
            print(f"-> Thử tải: {chosen['title']} ({chosen['url']})")
            ok, dl_err = _download_video_with_fallback(chosen["url"])
            if ok:
                print(f"-> Đã tải xong: {RAW_VIDEO}")
                return chosen
            last_err = dl_err
            print(f"-> Video này bị chặn tải, chuyển sang video khác...")

    raise RuntimeError(f"Không tải được video Shorts nào. Chi tiết lỗi:\n{last_err}")


def generate_script_and_metadata(source_title: str) -> dict:
    """Dùng Gemini viết kịch bản lồng tiếng ngắn + tiêu đề/mô tả YouTube Shorts."""
    print("[2/5] Đang tạo kịch bản & tiêu đề bằng Gemini...")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Thiếu biến môi trường GEMINI_API_KEY.")

    client = genai.Client(api_key=api_key)
    prompt = f"""
Bạn là biên tập viên YouTube Shorts tiếng Việt chuyên làm video giải trí cuốn hút.
Dựa vào tiêu đề video gốc: "{source_title}"

Hãy trả về ĐÚNG 1 đối tượng JSON (không thêm markdown ```json) gồm các trường:
- "title": Tiêu đề YouTube Shorts tiếng Việt thật tò mò, dưới 70 ký tự, có kèm #shorts.
- "description": Mô tả ngắn 2-3 dòng tiếng Việt kèm 4 hashtag liên quan (#shorts #viral #giaitri #xuhuong).
- "tags": Danh sách 6 từ khóa tiếng Việt.
- "narration": Lời bình luận lồng tiếng Việt tự nhiên, kịch tính, dài khoảng 35-55 từ (đọc hết trong 15-25 giây), không dùng emoji hay ký tự đặc biệt.
"""
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
    )
    raw_text = response.text.strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.strip("`").replace("json", "", 1).strip()

    data = json.loads(raw_text)
    print(f"-> Tiêu đề mới: {data['title']}")
    return data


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
    """Ghép video dọc 9:16 (1080x1920), lặp hình nếu ngắn hơn giọng đọc, trộn tiếng Việt."""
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
