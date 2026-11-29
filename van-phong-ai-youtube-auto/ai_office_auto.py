import os
import re
import glob
import json
import time
import random
import asyncio
import subprocess
import logging

import edge_tts
from gtts import gTTS
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================= CONFIG =================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_COOKIES = os.environ.get("YT_COOKIES", "").strip()

OUT_DIR = "output"
HISTORY_FILE = "posted_topics.json"

os.makedirs(OUT_DIR, exist_ok=True)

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

TTS_VOICES = [
    "vi-VN-NamMinhNeural",
    "vi-VN-HoaiMyNeural",
]

MODEL_CACHE = None


def run_command(cmd, timeout=300):
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout
    )

    if result.returncode != 0:
        raise RuntimeError(
            (result.stderr or result.stdout or "Command failed")[-3000:]
        )

    return result


def check_environment():
    for program in ["ffmpeg", "ffprobe", "yt-dlp"]:
        path = subprocess.run(
            ["which", program],
            capture_output=True,
            text=True
        )

        if path.returncode != 0:
            raise RuntimeError(
                f"Không tìm thấy chương trình: {program}"
            )

        print(f" -> Đã tìm thấy {program}: {path.stdout.strip()}")

    result = subprocess.run(
        ["ffmpeg", "-version"],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"FFmpeg không chạy được: {result.stderr}"
        )

    print(" -> FFmpeg hoạt động bình thường!")


def get_duration(path):
    result = run_command([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path
    ], 30)

    return float(result.stdout.strip())


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-300:], f, ensure_ascii=False, indent=2)


def setup_cookies():
    if not YT_COOKIES:
        return []

    path = os.path.join(OUT_DIR, "cookies.txt")

    with open(path, "w", encoding="utf-8") as f:
        f.write(YT_COOKIES)

    return ["--cookies", path]


# ================= GEMINI =================

def resolve_models(client):
    global MODEL_CACHE

    if MODEL_CACHE is not None:
        return MODEL_CACHE

    found = []

    try:
        for model in client.models.list():
            name = (
                getattr(model, "name", "") or ""
            ).replace("models/", "")

            low = name.lower()

            if (
                "gemini" in low
                and not any(x in low for x in [
                    "image", "imagen", "veo",
                    "audio", "tts", "embedding",
                    "live", "aqa"
                ])
                and name not in found
            ):
                found.append(name)

    except Exception as e:
        logging.warning("Không lấy được model list: %s", e)

    ordered = [x for x in PREFERRED_MODELS if x in found]

    for name in found:
        if "flash" in name.lower() and name not in ordered:
            ordered.append(name)

    for name in found:
        if name not in ordered:
            ordered.append(name)

    MODEL_CACHE = ordered or PREFERRED_MODELS

    return MODEL_CACHE


def generate_with_fallback(client, contents, config):
    last_error = None

    for model in resolve_models(client):
        for attempt in range(3):
            try:
                print(" -> Gemini:", model)

                result = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config
                )

                if not result.text:
                    raise RuntimeError("Gemini trả nội dung rỗng.")

                return result, model

            except Exception as e:
                last_error = e
                error = str(e).lower()

                print(" -> Gemini lỗi:", str(e)[:200])

                temporary = any(x in error for x in [
                    "429", "500", "503", "504",
                    "quota", "unavailable",
                    "resource_exhausted", "timeout"
                ])

                if temporary:
                    time.sleep(min(30, 3 * (2 ** attempt)))
                    continue

                break

        print(" -> Chuyển model khác...")

    raise RuntimeError(f"Tất cả Gemini thất bại: {last_error}")


def parse_json(raw):
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
    raw = re.sub(r"\s*```$", "", raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")

        if start < 0 or end <= start:
            raise ValueError("Gemini không trả JSON hợp lệ.")

        data = json.loads(raw[start:end + 1])

    if not isinstance(data, dict):
        raise ValueError("JSON không phải object.")

    for key in ["youtube_title", "youtube_description", "segments"]:
        if key not in data:
            raise ValueError(f"Thiếu trường {key}")

    data["segments"] = [
        str(x).strip()
        for x in data["segments"]
        if str(x).strip()
    ]

    if not data["segments"]:
        raise ValueError("Không có lời thuyết minh.")

    data.setdefault("tags", [])

    return data
    # ================= EMPLOYEE 1: HUNTER =================

def search_videos(expression, source, history, extra_args):
    found = []

    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--ignore-errors",
        *extra_args,
        expression
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=90
        )

        for line in result.stdout.splitlines():
            try:
                info = json.loads(line)
            except Exception:
                continue

            vid = str(info.get("id") or "").strip()
            title = str(info.get("title") or "").strip()
            duration = info.get("duration") or 0

            url = info.get("webpage_url") or ""

            if not url and vid:
                if source == "youtube":
                    url = f"https://www.youtube.com/watch?v={vid}"
                elif source == "bilibili":
                    url = f"https://www.bilibili.com/video/{vid}"

            if (
                vid and url
                and 60 <= duration <= 360
                and vid not in history
            ):
                found.append({
                    "id": vid,
                    "title": title,
                    "duration": int(duration),
                    "url": url,
                    "source": source
                })

    except Exception as e:
        print(" -> Bỏ qua truy vấn:", e)

    return found


def agent_hunter(history):
    print("[1/5] Nhân viên Săn nguồn...")

    cookies = setup_cookies()
    queries = SEARCH_QUERIES[:]
    random.shuffle(queries)

    candidates = []

    # Tim video YouTube
    for query in queries[:3]:
        candidates.extend(
            search_videos(
                f"ytsearch8:{query}",
                "youtube",
                history,
                cookies
            )
        )

        if len(candidates) >= 8:
            break

    # Thu video Bilibili
    for query in ["火柴人 打斗 动画", "火柴人 武侠"]:
        candidates.extend(
            search_videos(
                f"bilisearch6:{query}",
                "bilibili",
                history,
                []
            )
        )

        if len(candidates) >= 12:
            break

    if not candidates:
        print(" -> Không tìm được video online.")
        print(" -> Chuyển sang chế độ video dự phòng.")

    print(f" -> Tìm được {len(candidates)} video.")

    return candidates


# ================= EMPLOYEE 2: DIRECTOR =================


def download_video(candidate):
    output = os.path.join(
        OUT_DIR,
        "source_stickman.%(ext)s"
    )

    source = candidate.get("source", "youtube")
    url = candidate.get("url", "").strip()

    if not url:
        print(" -> Video không có URL!")
        return None

    strategies = [
        (
            "Best 720p + Node",
            [
                "--js-runtimes", "node",
                "--remote-components", "ejs:github",
                "-f", "bv*+ba/b",
                "-S", "res:720"
            ]
        ),
        (
            "Best available",
            [
                "-f", "best"
            ]
        ),
        (
            "MP4 fallback",
            [
                "-f", "best[ext=mp4]/best"
            ]
        )
    ]

    for old in glob.glob(
        os.path.join(OUT_DIR, "source_stickman.*")
    ):
        try:
            os.remove(old)
        except OSError:
            pass

    for label, extra in strategies:
        print(f" -> Thử chiến thuật: {label}")

        cmd = [
            "yt-dlp",
            "--verbose",
            "--no-warnings",
            "--no-playlist",
            "--retries", "3",
            "--fragment-retries", "3",
            "--socket-timeout", "30",
            *extra,
        ]

        if source == "youtube":
            cmd += [
                "--js-runtimes", "node",
                "--remote-components", "ejs:github"
            ]

            cmd += setup_cookies()

        cmd += [
            "-o", output,
            url
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300
            )

            if result.stdout:
                print(result.stdout[-1500:])

            if result.returncode != 0:
                print(
                    " -> YT-DLP ERROR:",
                    (result.stderr or "")[-3500:]
                )
                continue

            files = [
                f for f in glob.glob(
                    os.path.join(
                        OUT_DIR,
                        "source_stickman.*"
                    )
                )
                if not f.endswith((".part", ".ytdl"))
                and os.path.getsize(f) > 300_000
            ]

            for path in files:
                try:
                    duration = get_duration(path)

                    if duration > 0:
                        print(
                            f" -> TẢI THÀNH CÔNG: {path}"
                        )
                        return path

                except Exception as e:
                    print(" -> File lỗi:", e)

        except subprocess.TimeoutExpired:
            print(" -> Quá thời gian tải 300 giây.")

        except Exception as e:
            print(" -> Lỗi:", str(e))

        for old in glob.glob(
            os.path.join(OUT_DIR, "source_stickman.*")
        ):
            try:
                os.remove(old)
            except OSError:
                pass

    print(" -> Đã thử hết chiến thuật:", url)
    return None




def agent_director(candidates):
    print("[2/5] Nhân viên Đạo diễn...")

    youtube = [
        x for x in candidates
        if x["source"] == "youtube"
    ]

    bili = [
        x for x in candidates
        if x["source"] == "bilibili"
    ]

    random.shuffle(youtube)
    random.shuffle(bili)

    chosen = None
    raw_video = None

    # Ưu tiên Bilibili, sau đó mới thử YouTube
    for candidate in bili + youtube:
        print(
            f" -> Đang tải: {candidate['title']} "
            f"({candidate['duration']}s)"
        )

        raw_video = download_video(candidate)

        if raw_video:
            chosen = candidate
            break

    # Nếu tải online thất bại, tìm video trong input
    if not chosen:
        print(" -> Không tải được video online.")
        print(" -> Đang tìm video dự phòng trong input...")

        local_videos = (
            glob.glob("input/*.mp4")
            + glob.glob("input/*.mkv")
            + glob.glob("input/*.mov")
        )

        for path in local_videos:
            try:
                duration = get_duration(path)

                if duration > 0:
                    raw_video = path
                    chosen = {
                        "id": os.path.basename(path),
                        "title": "Video nguồn dự phòng",
                        "duration": int(duration),
                        "url": "",
                        "source": "local"
                    }

                    print(" -> Đã chọn video:", path)
                    break

            except Exception as e:
                print(" -> Bỏ qua video lỗi:", path, e)

    if not chosen:
        raise RuntimeError(
            "Không có video hợp lệ. "
            "Hãy thêm video vào thư mục input."
        )

    # Đọc thời lượng video
    duration = get_duration(raw_video)
    chosen["duration"] = int(duration)

    # Trích xuất 10 khung hình
    frames = []

    for i in range(10):
        timestamp = max(
            0.5,
            duration * (i + 0.5) / 10
        )

        frame = os.path.join(
            OUT_DIR,
            f"frame_{i:02d}.jpg"
        )

        try:
            run_command([
                "ffmpeg", "-y",
                "-ss", str(timestamp),
                "-i", raw_video,
                "-frames:v", "1",
                "-vf", "scale=640:-1",
                "-q:v", "4",
                frame
            ], 30)

            if os.path.exists(frame):
                frames.append(frame)

        except Exception as e:
            print(" -> Lỗi trích xuất khung hình:", e)

    if not frames:
        raise RuntimeError(
            "Không trích xuất được khung hình."
        )

    print(
        f" -> Video {duration:.1f}s, "
        f"có {len(frames)} khung hình."
    )

    return chosen, raw_video, frames


if not chosen:
    raise RuntimeError(
        "Không có video hợp lệ. "
        "Hãy thêm video MP4 vào thư mục input."
    )

    duration = get_duration(raw_video)
    chosen["duration"] = int(duration)

    frames = []

    for i in range(10):
        timestamp = max(
            0.5,
            duration * (i + 0.5) / 10
        )

        frame = os.path.join(
            OUT_DIR,
            f"frame_{i:02d}.jpg"
        )

        try:
            run_command([
                "ffmpeg", "-y",
                "-ss", str(timestamp),
                "-i", raw_video,
                "-frames:v", "1",
                "-vf", "scale=640:-1",
                "-q:v", "4",
                frame
            ], 30)

            if os.path.exists(frame):
                frames.append(frame)

        except Exception:
            pass

    if not frames:
        raise RuntimeError(
            "Không trích xuất được khung hình."
        )

    print(
        f" -> Video {duration:.1f}s, "
        f"có {len(frames)} khung hình."
    )

    return chosen, raw_video, frames
    # ================= EMPLOYEE 3: SCRIPTWRITER =================

def agent_scriptwriter(client, video_info, frames):
    print("[3/5] Nhân viên Biên kịch...")

    duration = video_info["duration"]
    count = max(10, min(28, int(duration / 8)))

    prompt = f"""
Bạn là biên kịch review hoạt hình người que võ hiệp.

Tiêu đề nguồn: {video_info['title']}
Thời lượng: {duration} giây.

Quan sát các khung hình theo thứ tự thời gian.
Viết lời thuyết minh tiếng Việt sáng tạo,
hài hước, kịch tính và bám sát diễn biến thực tế.

Yêu cầu:
- Mở đầu hấp dẫn.
- Diễn biến mạch lạc.
- Có cao trào.
- Không bịa tình tiết không nhìn thấy.
- Chia đúng {count} đoạn ngắn.
- Dễ đọc bằng giọng AI.

Trả về JSON:

{{
 "youtube_title": "Tiêu đề hấp dẫn dưới 95 ký tự",
 "youtube_description": "Mô tả video và hashtag",
 "tags": ["hoat hinh nguoi que", "stickman", "vo hiep"],
 "segments": [
   "Lời bình luận đoạn 1",
   "Lời bình luận đoạn 2"
 ]
}}
"""

    parts = [prompt]

    for frame in frames:
        with open(frame, "rb") as f:
            parts.append(
                types.Part.from_bytes(
                    data=f.read(),
                    mime_type="image/jpeg"
                )
            )

    result, model = generate_with_fallback(
        client,
        parts,
        types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.75
        )
    )

    script = parse_json(result.text)

    print(
        f" -> Viết xong {len(script['segments'])} đoạn "
        f"bằng {model}."
    )

    return script


# ================= EMPLOYEE 4: TTS =================

async def generate_tts(text, output):
    text = re.sub(r"\s+", " ", str(text)).strip()

    if not text:
        raise ValueError("Đoạn thoại rỗng.")

    last_error = None

    for voice in TTS_VOICES:
        for attempt in range(3):
            try:
                if os.path.exists(output):
                    os.remove(output)

                print(
                    f" -> Edge TTS: {voice}, "
                    f"lần {attempt + 1}"
                )

                communicate = edge_tts.Communicate(
                    text=text,
                    voice=voice,
                    rate="+8%",
                    pitch="+0Hz"
                )

                await asyncio.wait_for(
                    communicate.save(output),
                    timeout=90
                )

                if (
                    os.path.exists(output)
                    and os.path.getsize(output) > 1024
                ):
                    get_duration(output)
                    return output

                raise RuntimeError(
                    "File âm thanh không hợp lệ."
                )

            except Exception as e:
                last_error = e
                print(" -> Edge TTS lỗi:", str(e)[:200])

                if os.path.exists(output):
                    os.remove(output)

                await asyncio.sleep(2 ** attempt)

    # Google TTS dự phòng
    print(" -> Chuyển sang Google TTS...")

    try:
        def google_tts():
            tts = gTTS(
                text=text,
                lang="vi",
                slow=False
            )
            tts.save(output)

        await asyncio.wait_for(
            asyncio.to_thread(google_tts),
            timeout=120
        )

        if (
            os.path.exists(output)
            and os.path.getsize(output) > 1024
        ):
            get_duration(output)
            return output

    except Exception as e:
        last_error = e
        print(" -> Google TTS lỗi:", e)

    if os.path.exists(output):
        os.remove(output)

    raise RuntimeError(
        f"Tất cả TTS thất bại: {last_error}"
    )


async def generate_all_audio(segments):
    results = []

    for i, text in enumerate(segments):
        output = os.path.join(
            OUT_DIR,
            f"seg_{i:03d}.mp3"
        )

        await generate_tts(text, output)

        results.append({
            "path": output,
            "text": text,
            "duration": get_duration(output)
        })

    return results


# ================= SUBTITLES =================

def ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60

    return f"{h}:{m:02d}:{s:05.2f}"


def build_subtitles(entries, output):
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

    for start, end, text in entries:
        clean = (
            str(text)
            .replace("{", "")
            .replace("}", "")
            .replace("\n", " ")
            .strip()
        )

        lines.append(
            f"Dialogue: 0,{ass_time(start)},"
            f"{ass_time(end)},Default,,0,0,0,,{clean}\n"
        )

    with open(output, "w", encoding="utf-8-sig") as f:
        f.writelines(lines)


# ================= VIDEO EDITOR =================

def agent_editor(raw_video, script):
    print("[4/5] Nhân viên Biên tập...")

    audio_data = asyncio.run(
        generate_all_audio(script["segments"])
    )

    if not audio_data:
        raise RuntimeError("Không tạo được âm thanh.")

    audio_list = []
    subtitles = []
    cursor = 0.0

    for item in audio_data:
        audio_list.append(item["path"])

        subtitles.append((
            cursor,
            cursor + item["duration"],
            item["text"]
        ))

        cursor += item["duration"]

    concat_file = os.path.join(
        OUT_DIR,
        "concat_audio.txt"
    )

    with open(concat_file, "w", encoding="utf-8") as f:
        for path in audio_list:
            absolute = os.path.abspath(path)
            f.write(f"file '{absolute}'\n")

    full_audio = os.path.join(
        OUT_DIR,
        "full_voice.mp3"
    )

    run_command([
        "ffmpeg", "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", concat_file,
        "-c:a", "libmp3lame",
        "-q:a", "2",
        full_audio
    ], 300)

    audio_duration = get_duration(full_audio)

    ass_path = os.path.abspath(
        os.path.join(OUT_DIR, "subs.ass")
    )

    build_subtitles(subtitles, ass_path)

    ass_filter = (
        ass_path.replace("\\", "/")
        .replace(":", "\\:")
        .replace("'", r"\'")
    )

    final_video = os.path.join(
        OUT_DIR,
        "final_short.mp4"
    )

    vf = (
        "scale=1280:720:force_original_aspect_ratio=decrease,"
        "pad=1280:720:(ow-iw)/2:(oh-ih)/2,"
        "setsar=1,fps=30,"
        f"ass='{ass_filter}'"
    )

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1",
        "-i", raw_video,
        "-i", full_audio,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-vf", vf,
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=7",
        "-t", f"{audio_duration + 0.3:.2f}",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "22",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "44100",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        final_video
    ]

    run_command(cmd, 1800)

    if (
        not os.path.exists(final_video)
        or os.path.getsize(final_video) < 100_000
    ):
        raise RuntimeError("Video đầu ra không hợp lệ.")

    print(
        f" -> Xuất video thành công: {final_video}"
    )

    return final_video
    # ================= EMPLOYEE 5: YOUTUBE PUBLISHER =================

def agent_publisher(video_path, script):
    print("[5/5] Nhân viên Đăng YouTube...")

    if not all([
        YT_CLIENT_ID,
        YT_CLIENT_SECRET,
        YT_REFRESH_TOKEN
    ]):
        print(" -> Chưa cấu hình YouTube OAuth.")
        print(" -> Video đã lưu tại:", video_path)
        return

    credentials = Credentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload"
        ]
    )

    youtube = build(
        "youtube",
        "v3",
        credentials=credentials,
        cache_discovery=False
    )

    body = {
        "snippet": {
            "title": script["youtube_title"][:95],
            "description": script["youtube_description"],
            "tags": script.get("tags", []),
            "categoryId": "1"
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False
        }
    }

    media = MediaFileUpload(
        video_path,
        chunksize=8 * 1024 * 1024,
        resumable=True,
        mimetype="video/mp4"
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    response = None

    while response is None:
        status, response = request.next_chunk()

        if status:
            print(
                f" -> Upload: {int(status.progress() * 100)}%"
            )

    video_id = response.get("id")

    if not video_id:
        raise RuntimeError("Không nhận được Video ID.")

    print(" -> Upload thành công!")
    print(
        f" -> https://www.youtube.com/watch?v={video_id}"
    )
    print(" -> Video đang ở chế độ riêng tư.")


# ================= MAIN =================

def main():
    print("=" * 55)
    print("VAN PHONG AI - 5 NHAN VIEN")
    print("=" * 55)

    if not GEMINI_API_KEY:
        raise RuntimeError("Thiếu GEMINI_API_KEY!")

    check_environment()

    client = genai.Client(
        api_key=GEMINI_API_KEY,
        http_options={"timeout": 120000}
    )

    history = load_history()

    candidates = agent_hunter(history)

    chosen, raw_video, frames = agent_director(
        candidates
    )

    script = agent_scriptwriter(
        client,
        chosen,
        frames
    )

    video_path = agent_editor(
        raw_video,
        script
    )

    agent_publisher(
        video_path,
        script
    )

    history.append(chosen["id"])
    save_history(history)

    print("=" * 55)
    print("HOAN TAT CA LAM VIEC!")
    print("Video:", video_path)
    print("=" * 55)


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print("Đã dừng chương trình.")

    except Exception as e:
        logging.exception(
            "CHƯƠNG TRÌNH GẶP LỖI: %s", e
        )
        raise
