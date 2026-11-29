import os
import re
import glob
import json
import time
import random
import asyncio
import subprocess
import edge_tts
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# =====================================================================
# VĂN PHÒNG AI 5 NHÂN VIÊN - SĂN & REVIEW HOẠT HÌNH NGƯỜI QUE (16:9)
# =====================================================================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_COOKIES = os.environ.get("YT_COOKIES", "").strip()

HISTORY_FILE = "posted_topics.json"
OUT_DIR = "output"
COOKIES_FILE = os.path.join(OUT_DIR, "cookies.txt")
os.makedirs(OUT_DIR, exist_ok=True)

# Từ khóa săn video hoạt hình người que võ hiệp (chuẩn gu kênh Nguoi Que)
SEARCH_QUERIES = [
    "火柴人 打斗 动画",
    "火柴人 功夫 动画",
    "火柴人 武侠 动画",
    "stickman martial arts fight animation",
    "stickman sword fight animation",
]

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
]

BLOCKED_MODEL_KEYWORDS = ("image", "imagen", "veo", "audio", "tts", "embedding", "live", "aqa")
_RESOLVED_MODELS_CACHE: list[str] | None = None


def setup_cookies() -> list[str]:
    if YT_COOKIES:
        with open(COOKIES_FILE, "w", encoding="utf-8") as f:
            f.write(YT_COOKIES)
        return ["--cookies", COOKIES_FILE]
    return []


def _resolve_available_models(client: genai.Client) -> list[str]:
    global _RESOLVED_MODELS_CACHE
    if _RESOLVED_MODELS_CACHE is not None:
        return _RESOLVED_MODELS_CACHE

    found: list[str] = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            low = name.lower()
            if not name or "gemini" not in low or any(k in low for k in BLOCKED_MODEL_KEYWORDS):
                continue
            if name not in found:
                found.append(name)
    except Exception:
        pass

    ordered = [p for p in PREFERRED_MODELS if p in found]
    for name in found:
        if "flash" in name.lower() and name not in ordered:
            ordered.append(name)
    for name in found:
        if name not in ordered:
            ordered.append(name)

    _RESOLVED_MODELS_CACHE = ordered if ordered else PREFERRED_MODELS
    return _RESOLVED_MODELS_CACHE


def _generate_with_fallback(client: genai.Client, contents, config: types.GenerateContentConfig):
    candidates = _resolve_available_models(client)
    last_err = None
    for model_name in candidates:
        for attempt in range(2):
            try:
                res = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
                return res, model_name
            except Exception as e:
                last_err = e
                err_str = str(e).lower()
                if any(k in err_str for k in ("404", "not found", "503", "unavailable", "429", "quota", "resource_exhausted")):
                    if ("503" in err_str or "unavailable" in err_str) and attempt == 0:
                        time.sleep(2)
                        continue
                    print(f" -> Model {model_name} bận/không hỗ trợ, chuyển model tiếp...")
                    break
                raise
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


def load_history() -> list[str]:
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history: list[str]):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-300:], f, ensure_ascii=False, indent=2)


def get_media_duration(path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path,
    ]
    return float(subprocess.check_output(cmd).decode().strip())


# ---------------------------------------------------------------------
# NHÂN VIÊN 1: THỢ SĂN NGUỒN (YOUTUBE + DỰ PHÒNG BILIBILI)
# ---------------------------------------------------------------------
def _search_yt_dlp(search_expr: str, source_name: str, history: list[str], extra_args: list[str]) -> list[dict]:
    found = []
    cmd = [
        "yt-dlp", "--flat-playlist", "--dump-json",
        "--no-warnings", "--ignore-errors",
        *extra_args,
        search_expr,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        for line in proc.stdout.splitlines():
            if not line.strip():
                continue
            try:
                info = json.loads(line)
            except Exception:
                continue
            vid_id = str(info.get("id") or "").strip()
            title = str(info.get("title") or "").strip()
            dur = info.get("duration") or 0
            url = info.get("url") or info.get("webpage_url") or ""
            if not url and vid_id and source_name == "youtube":
                url = f"[https://www.youtube.com/watch?v=](https://www.youtube.com/watch?v=){vid_id}"
            if vid_id and url and 60 <= dur <= 360 and vid_id not in history:
                found.append({
                    "id": vid_id,
                    "title": title,
                    "duration": int(dur),
                    "url": url,
                    "source": source_name,
                })
    except Exception as e:
        print(f" -> Bỏ qua truy vấn '{search_expr}': {e}")
    return found


def agent_hunter(history: list[str]) -> list[dict]:
    print("[1/5] Nhân viên Săn nguồn: Đang tìm video hoạt hình Người Que...")
    cookie_args = setup_cookies()
    queries = SEARCH_QUERIES[:]
    random.shuffle(queries)
    candidates = []

    for q in queries[:3]:
        candidates.extend(_search_yt_dlp(f"ytsearch8:{q}", "youtube", history, cookie_args))
        if len(candidates) >= 8:
            break

    # Săn thêm nguồn dự phòng Bilibili (kho người que gốc, không bị YouTube chặn)
    bili_queries = ["火柴人 打斗 动画", "火柴人 武侠"]
    for bq in bili_queries:
        candidates.extend(
            _search_yt_dlp(
                f"bilisearch6:{bq}",
                "bilibili",
                history,
                ["--user-agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"],
            )
        )
        if len([c for c in candidates if c["source"] == "bilibili"]) >= 4:
            break

    if not candidates:
        raise RuntimeError("Không săn được video nguồn nào phù hợp!")
    print(f" -> Đã săn được {len(candidates)} video hoạt hình tiềm năng.")
    return candidates


# ---------------------------------------------------------------------
# NHÂN VIÊN 2: ĐẠO DIỄN (TẢI ĐA LỚP VƯỢT CHẶN + CHỤP 10 KHUNG HÌNH)
# ---------------------------------------------------------------------
def _try_download_single(cand: dict, cookie_args: list[str], out_template: str) -> str | None:
    if cand["source"] == "bilibili":
        strategies = [
            (
                "Bilibili",
                [
                    "yt-dlp",
                    "--user-agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "-S", "res:720",
                    "--no-warnings",
                    "-o", out_template,
                    cand["url"],
                ],
            )
        ]
    else:
        # 3 lớp chiến thuật cho YouTube (tự xoay nếu bị ẩn định dạng)
        strategies = [
            (
                "YT-Default+Node",
                [
                    "yt-dlp",
                    "--js-runtimes", "node",
                    "--remote-components", "ejs:github",
                    "-S", "res:720",
                    "-f", "bv*/b",
                    "--no-warnings",
                    *cookie_args,
                    "-o", out_template,
                    cand["url"],
                ],
            ),
            (
                "YT-WebSafari",
                [
                    "yt-dlp",
                    "--js-runtimes", "node",
                    "--remote-components", "ejs:github",
                    "--extractor-args", "youtube:player_client=web_safari,mweb",
                    "-f", "bv*/b",
                    "--no-warnings",
                    *cookie_args,
                    "-o", out_template,
                    cand["url"],
                ],
            ),
            (
                "YT-AndroidVR",
                [
                    "yt-dlp",
                    "--extractor-args", "youtube:player_client=android_vr,ios",
                    "-f", "bv*/b",
                    "--no-warnings",
                    "-o", out_template,
                    cand["url"],
                ],
            ),
        ]

    for label, cmd in strategies:
        for old_f in glob.glob(os.path.join(OUT_DIR, "source_stickman.*")):
            os.remove(old_f)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        except Exception:
            continue
        downloaded = [
            f for f in glob.glob(os.path.join(OUT_DIR, "source_stickman.*"))
            if not f.endswith((".part", ".ytdl")) and os.path.getsize(f) > 300_000
        ]
        if res.returncode == 0 and downloaded:
            print(f" -> Tải THÀNH CÔNG bằng [{label}]: {os.path.basename(downloaded[0])}")
            return downloaded[0]
        err_tail = (res.stderr or "").strip().splitlines()[-1:]
        print(f"    [{label}] thất bại: {' '.join(err_tail)}")
    return None


def agent_director(candidates: list[dict]) -> tuple[dict, str, list[str]]:
    print("[2/5] Nhân viên Đạo diễn: Đang tải video nguồn & chụp khung hình phân tích...")
    cookie_args = setup_cookies()

    yt_cands = [c for c in candidates if c["source"] == "youtube"]
    bili_cands = [c for c in candidates if c["source"] == "bilibili"]
    random.shuffle(yt_cands)
    random.shuffle(bili_cands)
    ordered = yt_cands[:4] + bili_cands[:4]

    out_template = os.path.join(OUT_DIR, "source_stickman.%(ext)s")
    raw_video = None
    chosen = None

    for cand in ordered:
        print(f" -> Thử tải ({cand['source']}): {cand['title']} ({cand['duration']}s)")
        raw_video = _try_download_single(cand, cookie_args, out_template)
        if raw_video:
            chosen = cand
            break

    if not chosen or not raw_video:
        raise RuntimeError(
            "Tải video nguồn thất bại trên cả YouTube và Bilibili. Hãy kiểm tra lại log phía trên!"
        )

    # Trích xuất 10 khung hình rải đều video để Gemini "xem" diễn biến thật
    dur = get_media_duration(raw_video)
    chosen["duration"] = int(dur)
    frame_paths = []
    num_frames = 10
    for i in range(num_frames):
        ts = max(1.0, (dur * (i + 0.5)) / num_frames)
        fp = os.path.join(OUT_DIR, f"frame_{i:02d}.jpg")
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", f"{ts:.2f}", "-i", raw_video,
                "-vframes", "1", "-vf", "scale=640:-1", "-q:v", "4", fp,
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if os.path.exists(fp):
            frame_paths.append(fp)

    print(f" -> Đã tải xong video ({int(dur)}s) và chụp {len(frame_paths)} khung hình.")
    return chosen, raw_video, frame_paths


# ---------------------------------------------------------------------
# NHÂN VIÊN 3: BIÊN KỊCH REVIEW (XEM ẢNH & VIẾT THUYẾT MINH KIỂU NGƯỜI QUE)
# ---------------------------------------------------------------------
def agent_scriptwriter(client: genai.Client, video_info: dict, frame_paths: list[str]) -> dict:
    print("[3/5] Nhân viên Biên kịch: Đang xem khung hình & viết thuyết minh võ hiệp...")
    dur = video_info["duration"]
    target_segments = max(10, min(28, int(dur / 8)))

    prompt = f"""
Bạn là Biên kịch chuyên thuyết minh hoạt hình Người Que võ hiệp (phong cách kênh YouTube "Nguoi Que").
Tiêu đề gốc của video: "{video_info['title']}"
Thời lượng video: {dur} giây.
Tôi gửi kèm {len(frame_paths)} khung hình chụp theo đúng thứ tự thời gian từ đầu đến cuối video.

Hãy quan sát kỹ các khung hình và viết kịch bản thuyết minh tiếng Việt theo đúng diễn biến hành động trong ảnh:
- Phong cách: Kể chuyện võ hiệp kịch tính xen lẫn hài hước kiểu review phim Trung Quốc (có thể dùng từ vui như "ăn cơm hộp", "bay màu", "ao chình", "đại hội tỷ võ", đặt tên nhân vật dễ nhớ như Tiểu Lam, Tiểu Hắc, Hắc Y Nhân...).
- Mở đầu phải cuốn hút ngay lập tức, dẫn dắt mạch lạc từ đầu đến cao trào cuối video.
- Chia thành đúng {target_segments} câu/đoạn thoại ngắn (mỗi đoạn 18-30 chữ) để đọc vừa khít thời lượng {dur} giây.

Trả về JSON đúng cấu trúc:
{{
  "youtube_title": "Hoạt Hình Người Que | Tiêu đề võ hiệp giật tít hấp dẫn dưới 85 ký tự",
  "youtube_description": "Mô tả ngắn 2-3 dòng về tập phim kèm hashtag #hoathinhnguoique #nguoique #stickman #reviewphim",
  "tags": ["hoat hinh nguoi que", "nguoi que", "stickman fight", "review hoat hinh", "vo hiep"],
  "segments": [
    "Đoạn lời thuyết minh 1...",
    "Đoạn lời thuyết minh 2..."
  ]
}}
"""
    parts = [prompt]
    for fp in frame_paths:
        with open(fp, "rb") as f:
            parts.append(types.Part.from_bytes(data=f.read(), mime_type="image/jpeg"))

    res, used_model = _generate_with_fallback(
        client=client,
        contents=parts,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.75),
    )
    script = _parse_json_response(res.text)
    print(f" -> Đã viết xong {len(script['segments'])} đoạn thuyết minh (dùng {used_model}).")
    return script


# ---------------------------------------------------------------------
# NHÂN VIÊN 4: BIÊN TẬP (LỒNG TIẾNG + PHỤ ĐỀ + LÁCH BẢN QUYỀN FFMPEG)
# ---------------------------------------------------------------------
async def generate_tts(text: str, out_mp3: str):
    communicate = edge_tts.Communicate(text, voice="vi-VN-NamMinhNeural", rate="+12%", pitch="+0Hz")
    await communicate.save(out_mp3)


def _fmt_ass_time(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass_subtitles(sub_entries: list[tuple[float, float, str]], out_ass: str):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,34,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,40,40,36,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for st, en, txt in sub_entries:
        clean = txt.replace("\n", " ").replace("{", "").replace("}", "").strip()
        lines.append(f"Dialogue: 0,{_fmt_ass_time(st)},{_fmt_ass_time(en)},Default,,0,0,0,,{clean}\n")
    with open(out_ass, "w", encoding="utf-8") as f:
        f.writelines(lines)


def agent_editor(raw_video: str, script: dict) -> str:
    print("[4/5] Nhân viên Biên tập: Đang thu âm, tạo phụ đề & xử lý hình ảnh...")
    audio_files = []
    sub_entries = []
    cursor = 0.0

    for idx, seg_text in enumerate(script["segments"]):
        seg_text = (seg_text or "").strip()
        if not seg_text:
            continue
        mp3_path = os.path.join(OUT_DIR, f"seg_{idx:03d}.mp3")
        asyncio.run(generate_tts(seg_text, mp3_path))
        d = get_media_duration(mp3_path)
        audio_files.append(mp3_path)
        sub_entries.append((cursor, cursor + d, seg_text))
        cursor += d

    if not audio_files:
        raise RuntimeError("Không tạo được file giọng đọc nào!")

    concat_audio_txt = os.path.join(OUT_DIR, "concat_audio.txt")
    with open(concat_audio_txt, "w", encoding="utf-8") as f:
        for af in audio_files:
            f.write(f"file '{os.path.abspath(af)}'\n")

    full_voice = os.path.join(OUT_DIR, "full_voice.mp3")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_audio_txt, "-c", "copy", full_voice],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    audio_dur = get_media_duration(full_voice)
    vid_dur = get_media_duration(raw_video)

    ass_path = os.path.join(OUT_DIR, "subs.ass")
    build_ass_subtitles(sub_entries, ass_path)

    speed_factor = max(0.85, min(1.25, audio_dur / max(vid_dur, 1.0)))

    ass_escaped = ass_path.replace("\\", "/").replace(":", "\\:")
    vf_chain = (
        f"setpts={speed_factor:.4f}*PTS,"
        f"hflip,"
        f"scale=1360:765:force_original_aspect_ratio=increase,"
        f"crop=1280:720,"
        f"eq=contrast=1.06:saturation=1.12,"
        f"fps=30,setsar=1,"
        f"ass='{ass_escaped}'"
    )

    final_mp4 = os.path.join(OUT_DIR, "final_short.mp4")
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", raw_video,
        "-i", full_voice,
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", vf_chain,
        "-af", "loudnorm=I=-13:TP=-1.0:LRA=6,volume=1.2",
        "-t", f"{audio_dur + 0.5:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-pix_fmt", "yuv420p",
        final_mp4,
    ]
    subprocess.run(cmd, check=True)
    print(f" -> Đã xuất xong video Review Người Que ({audio_dur:.1f}s): {final_mp4}")
    return final_mp4


# ---------------------------------------------------------------------
# NHÂN VIÊN 5: CẮM KÊNH (ĐĂNG YOUTUBE TỰ ĐỘNG)
# ---------------------------------------------------------------------
def agent_publisher(video_path: str, script: dict):
    print("[5/5] Nhân viên Cắm kênh: Đang tải video lên YouTube...")

    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        print(" -> Chưa cấu hình YouTube OAuth Secrets. Video đã lưu ở output/final_short.mp4")
        return

    creds = Credentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="[https://oauth2.googleapis.com/token](https://oauth2.googleapis.com/token)",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=["[https://www.googleapis.com/auth/youtube.upload](https://www.googleapis.com/auth/youtube.upload)"],
    )

    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": script["youtube_title"][:95],
            "description": script["youtube_description"],
            "tags": script.get("tags", []),
            "categoryId": "1",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(video_path, chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = req.next_chunk()
        if status:
            print(f" -> Đang tải video: {int(status.progress() * 100)}%")

    vid_id = response.get("id")
    print(f" -> ĐĂNG THÀNH CÔNG! Video ID: {vid_id}")
    print(f" -> Link video: [https://www.youtube.com/watch?v=](https://www.youtube.com/watch?v=){vid_id}")


def main():
    if not GEMINI_API_KEY:
        raise RuntimeError("Thiếu GEMINI_API_KEY!")
    client = genai.Client(api_key=GEMINI_API_KEY)
    history = load_history()

    candidates = agent_hunter(history)
    chosen, raw_video, frame_paths = agent_director(candidates)
    script = agent_scriptwriter(client, chosen, frame_paths)
    video_path = agent_editor(raw_video, script)
    agent_publisher(video_path, script)

    history.append(chosen["id"])
    save_history(history)
    print("=== HOÀN TẤT CA LÀM VIỆC REVIEW NGƯỜI QUE ===")


if __name__ == "__main__":
    main()
