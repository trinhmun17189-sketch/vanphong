import asyncio
import json
import os
import random
import subprocess
import sys
import time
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

# ================= CẤU HÌNH STICKMAN ACTION 3 PHÚT (KIỂU ALAN BECKER) =================
SEARCH_QUERIES = [
    "stickman fight animation",
    "animator vs animation",
    "hyuns dojo stickman fight",
    "epic stickman battle animation",
    "stickman action animation",
]

MAX_VIDEO_SECONDS = 175.0  # Tối đa ~3 phút chuẩn YouTube Shorts
VOICE_NAME = "vi-VN-NamMinhNeural"  # Giọng nam tiếng Việt
GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-2.5-flash-lite",
]

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

POSTED_FILE = BASE_DIR / "posted_topics.json"
COOKIES_FILE = OUTPUT_DIR / "cookies.txt"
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


def prepare_cookies() -> Path | None:
    """Tạo file cookies.txt từ GitHub Secret YT_COOKIES nếu có."""
    raw_cookies = os.getenv("YT_COOKIES", "").strip()
    if not raw_cookies:
        return None
    COOKIES_FILE.write_text(raw_cookies, encoding="utf-8")
    return COOKIES_FILE


def fetch_stickman_from_youtube() -> dict:
    """Tìm video hoạt hình Stickman trên YouTube và chỉ cắt tải 1 đoạn tối đa 3 phút."""
    posted_ids = set(load_posted_ids())
    cookies_path = prepare_cookies()
    queries = SEARCH_QUERIES.copy()
    random.shuffle(queries)

    base_args = ["yt-dlp", "--no-warnings"]
    if cookies_path:
        base_args.extend(["--cookies", str(cookies_path)])
    else:
        print("-> Cảnh báo: Chưa có Secret YT_COOKIES, YouTube có thể chặn bot.", flush=True)

    for query in queries:
        print(f"[1/5] Đang tìm video Stickman trên YouTube: {query}", flush=True)
        search_cmd = base_args + [
            "--flat-playlist",
            "--dump-json",
            f"ytsearch15:{query}",
        ]
        res = subprocess.run(search_cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            print(f"-> Tìm kiếm tạm lỗi, thử từ khóa khác...", flush=True)
            continue

        candidates = []
        for line in res.stdout.strip().splitlines():
            try:
                info = json.loads(line)
            except Exception:
                continue
            vid = info.get("id")
            dur = info.get("duration") or 0
            if not vid or f"yt_{vid}" in posted_ids:
                continue
            # Bỏ qua video quá ngắn dưới 45s hoặc livestream (dur == 0)
            if dur and dur < 45:
                continue
            candidates.append(info)

        random.shuffle(candidates)

        for item in candidates[:5]:
            vid = item["id"]
            title = item.get("title") or f"Stickman Fight #{vid}"
            dur = float(item.get("duration") or 180)
            url = f"https://www.youtube.com/watch?v={vid}"

            # Nếu video dài hơn 4 phút thì bỏ qua 25s intro để vào thẳng khúc đánh nhau
            start_sec = 25 if dur > 240 else 0
            end_sec = min(start_sec + int(MAX_VIDEO_SECONDS), int(dur)) if dur > 0 else int(MAX_VIDEO_SECONDS)
            section = f"*{start_sec}-{end_sec}"

            if RAW_VIDEO.exists():
                RAW_VIDEO.unlink()

            print(f"-> Đang cắt tải đoạn {start_sec}s-{end_sec}s: {title}", flush=True)
            dl_cmd = base_args + [
                "--download-sections", section,
                "--force-keyframes-at-cuts",
                "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
                "--merge-output-format", "mp4",
                "-o", str(RAW_VIDEO),
                url,
            ]
            dl_res = subprocess.run(dl_cmd, capture_output=True, text=True, check=False)
            if dl_res.returncode == 0 and RAW_VIDEO.exists() and RAW_VIDEO.stat().st_size > 200_000:
                print(f"-> Tải thành công ({RAW_VIDEO.stat().st_size / 1_048_576:.1f} MB): {title}", flush=True)
                return {
                    "id": f"yt_{vid}",
                    "title": title,
                    "url": url,
                }
            else:
                err_msg = (dl_res.stderr or "").strip().splitlines()[-1:] or ["Lỗi không rõ"]
                print(f"-> Không tải được clip này ({err_msg[0]}), thử clip khác...", flush=True)

    raise RuntimeError(
        "Không tải được video Stickman từ YouTube. Hãy kiểm tra lại Secret YT_COOKIES còn hạn không."
    )


def generate_hook_and_metadata(source_title: str) -> dict:
    """Dùng Gemini viết câu dẫn mở đầu (hook) thật cuốn chỉ dài 5-8 giây."""
    print("[2/5] Đang tạo câu dẫn mở đầu & tiêu đề bằng Gemini...", flush=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=20000),
            )
            prompt = f"""
Bạn là biên tập viên kênh YouTube Shorts hoạt hình người que (Stickman Fight) tiếng Việt.
Dựa vào tên video gốc: "{source_title}"

Hãy trả về ĐÚNG 1 đối tượng JSON (không thêm markdown ```json) gồm các trường:
- "title": Tiêu đề YouTube Shorts tiếng Việt thật kịch tính, tò mò, dưới 65 ký tự, có kèm #shorts.
- "description": Mô tả ngắn 2 dòng tiếng Việt kèm 4 hashtag (#shorts #stickman #hoathinh #xuhuong2026).
- "tags": Danh sách 6 từ khóa tiếng Việt.
- "narration": CHỈ 1-2 câu dẫn mở đầu cực cuốn để giữ chân người xem (khoảng 15-22 từ, đọc hết trong 5-7 giây đầu rồi nhường lại toàn bộ tiếng đánh nhau gốc). Không dùng emoji hay ký tự đặc biệt.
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

    return {
        "title": "Trận chiến người que đỉnh cao không thể rời mắt! #shorts",
        "description": f"Pha giao tranh Stickman cực cháy: {source_title}.\n#shorts #stickman #hoathinh #xuhuong2026",
        "tags": ["shorts", "stickman", "hoathinh", "nguoique", "xuhuong2026", "viral"],
        "narration": "Đừng chớp mắt! Xem ngay màn solo người que cực kỳ mãn nhãn và cái kết không ai ngờ tới.",
    }


async def _edge_tts_once(text: str, voice: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text, voice, rate="+10%")
    await communicate.save(str(out_path))


def _google_tts_fallback(text: str, out_path: Path) -> None:
    q = urllib.parse.quote(text[:180])
    url = f"https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=vi&q={q}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = resp.read()
    if len(data) < 1000:
        raise RuntimeError("Google TTS dự phòng không trả về âm thanh.")
    out_path.write_bytes(data)


def create_voiceover(text: str) -> None:
    print("[3/5] Đang tạo giọng đọc mở đầu tiếng Việt...", flush=True)
    if VOICE_FILE.exists():
        VOICE_FILE.unlink()

    clean_text = " ".join(text.strip().split())
    for voice in (VOICE_NAME, "vi-VN-HoaiMyNeural"):
        try:
            asyncio.run(_edge_tts_once(clean_text, voice, VOICE_FILE))
            if VOICE_FILE.exists() and VOICE_FILE.stat().st_size > 1000:
                print(f"-> Đã tạo giọng đọc ({voice}): {VOICE_FILE}", flush=True)
                return
        except Exception as exc:
            print(f"-> Edge-TTS {voice} lỗi ({exc}), thử dự phòng...", flush=True)
            time.sleep(1.0)

    _google_tts_fallback(clean_text, VOICE_FILE)
    print(f"-> Đã tạo giọng đọc Google dự phòng: {VOICE_FILE}", flush=True)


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
    Dựng video dọc 9:16 nền mờ đẹp mắt (tối đa 3 phút):
    - 5-8 giây đầu: giọng đọc Việt nổi bật, tiếng đánh nhau gốc hạ xuống 15%.
    - Phần còn lại: tiếng đánh nhau gốc bật lại 100% đến hết video.
    """
    print("[4/5] Đang dựng video 9:16 nền mờ + trộn âm thanh gốc...", flush=True)
    if FINAL_VIDEO.exists():
        FINAL_VIDEO.unlink()

    voice_dur = get_media_duration(VOICE_FILE)
    raw_dur = get_media_duration(RAW_VIDEO)
    target_dur = min(raw_dur, MAX_VIDEO_SECONDS)
    video_has_audio = has_audio_stream(RAW_VIDEO)

    # Tạo nền mờ 9:16 + đặt video 16:9 sắc nét ở giữa
    v_filter = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=20:5[bg];"
        "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]"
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
    print("[5/5] Đang đăng video Stickman lên YouTube Shorts...", flush=True)
    youtube = get_youtube_service()

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"],
            "tags": meta.get("tags", ["shorts", "stickman", "hoathinh"]),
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
    video = fetch_stickman_from_youtube()
    meta = generate_hook_and_metadata(video["title"])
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
