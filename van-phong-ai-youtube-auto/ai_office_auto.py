import os
import re
import json
import math
import time
import random
import textwrap
import subprocess
import asyncio
import requests
import xml.etree.ElementTree as ET
from PIL import Image, ImageDraw, ImageFont
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH VIDEO PHÂN TÍCH 1-3 PHÚT ==================
TARGET_MIN_SECONDS = 65        # Tối thiểu > 1 phút
TARGET_MAX_SECONDS = 175       # Tối đa < 3 phút (an toàn cho Shorts 3 phút)
VIDEO_WIDTH = 1080             # 1080x1920 cho Shorts 9:16 (hoặc đổi 1920x1080 cho video ngang)
VIDEO_HEIGHT = 1920
PRIVACY_STATUS = "public"      # "public" hoặc "unlisted"
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
BGM_DIR = "bgm"                # Thư mục chứa nhạc nền không bản quyền (.mp3/.wav) nếu có
TOPICS_HISTORY_FILE = "posted_topics.json"

RSS_SOURCES = [
    "https://vnexpress.net/rss/khoa-hoc.rss",
    "https://vnexpress.net/rss/so-hoa.rss",
    "https://vnexpress.net/rss/kinh-doanh.rss",
]

FALLBACK_TOPICS = [
    "Nghịch lý lựa chọn: Tại sao càng nhiều lựa chọn con người càng khó hạnh phúc?",
    "Hiệu ứng Dunning-Kruger: Vì sao người biết ít thường tự tin hơn chuyên gia?",
    "Quy luật 80/20 trong thực tế: 20% hành động tạo ra 80% kết quả như thế nào?",
    "Bẫy chi phí chìm: Tại sao chúng ta biết lỗ nhưng vẫn cố đâm đầu vào?",
    "Hiệu ứng mỏ neo giá: Cách siêu thị và thương hiệu điều khiển quyết định mua hàng của bạn",
    "Tại sao thời gian trôi nhanh hơn khi bạn trưởng thành dưới góc nhìn não bộ?",
]
# =======================================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)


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


def load_posted_topics():
    if not os.path.exists(TOPICS_HISTORY_FILE):
        return []
    try:
        with open(TOPICS_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_posted_topic(video_id, topic, title):
    topics = load_posted_topics()
    topics.append({"id": video_id, "topic": topic, "title": title})
    with open(TOPICS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(topics[-200:], f, ensure_ascii=False, indent=2)


def pick_fresh_topic():
    history = load_posted_topics()
    used_topics = set()
    for item in history:
        val = (item.get("topic") or item.get("title") or "") if isinstance(item, dict) else str(item)
        if val:
            used_topics.add(val.lower().strip())
    candidates = []

    for rss_url in RSS_SOURCES:
        try:
            r = requests.get(rss_url, timeout=15)
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for item in root.findall("./channel/item")[:10]:
                    title_el = item.find("title")
                    desc_el = item.find("description")
                    if title_el is not None and title_el.text:
                        t = re.sub(r"<[^>]+>", "", title_el.text).strip()
                        d = re.sub(r"<[^>]+>", "", desc_el.text or "").strip() if desc_el is not None else ""
                        if t.lower() not in used_topics:
                            candidates.append(f"{t} ({d[:160]})" if d else t)
        except Exception:
            continue

    if candidates:
        return random.choice(candidates[:15])

    unused_fallback = [t for t in FALLBACK_TOPICS if t.lower() not in used_topics]
    return random.choice(unused_fallback or FALLBACK_TOPICS)


def generate_analysis_script(topic):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Thiếu GEMINI_API_KEY để tự động biên kịch.")

    prompt = (
        f'Bạn là biên kịch kênh phân tích thông minh (phong cách súc tích, logic, dễ hiểu).\n'
        f'Chủ đề thô: "{topic}"\n\n'
        "Hãy viết một kịch bản video phân tích dài khoảng 1 phút 30 giây đến 2 phút 30 giây (tổng 260 đến 380 từ tiếng Việt).\n"
        "Trả về ĐÚNG 1 JSON hợp lệ (không thêm markdown) theo cấu trúc:\n"
        "{\n"
        '  "title": "Tiêu đề tiếng Việt gây tò mò, dưới 70 ký tự, kết thúc bằng #shorts",\n'
        '  "description": "Mô tả 2-3 dòng tóm tắt giá trị video kèm hashtag #shorts #phantich #kienthuc",\n'
        '  "tags": ["shorts", "phân tích", "kiến thức", "tư duy", "khoa học"],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "narration": "Lời thoại cảnh này (20-38 từ). Cảnh 1 PHẢI là câu Hook 3 giây đầu cực cuốn, nêu nghịch lý hoặc con số bất ngờ.",\n'
        '      "keyword": "TỪ KHÓA CHÍNH (3-6 từ viết hoa ngắn gọn hiện trên bảng)",\n'
        '      "subtext": "1 dòng giải thích phụ ngắn dưới 10 từ",\n'
        '      "pose": "Chọn 1 trong: explain, point_up, think, shock, chart, celebrate"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Yêu cầu tạo từ 9 đến 12 cảnh trong mảng scenes, mạch lạc từ Mở đầu gây tò mò -> Phân tích 3 luận điểm sắc bén -> Kết luận đắt giá."
    )

    models = [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-2.5-flash-lite",
        "gemini-3.1-flash-lite",
    ]
    last_err = None
    for round_idx in range(2):
        for model in models:
            for attempt in range(2):
                try:
                    r = requests.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                        json={
                            "contents": [{"parts": [{"text": prompt}]}],
                            "generationConfig": {"responseMimeType": "application/json"},
                        },
                        timeout=45,
                    )
                    if r.status_code in (429, 500, 503):
                        last_err = f"HTTP {r.status_code} ({model})"
                        wait_s = 6 * (attempt + 1) + round_idx * 5
                        print(f"Model {model} đang bận ({r.status_code}), đợi {wait_s}s...")
                        time.sleep(wait_s)
                        continue
                    if r.status_code == 404:
                        break
                    r.raise_for_status()
                    raw_text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                    raw_text = raw_text.replace("```json", "").replace("```", "").strip()
                    data = json.loads(raw_text)
                    if isinstance(data.get("scenes"), list) and len(data["scenes"]) >= 4:
                        return data
                except Exception as e:
                    last_err = e
                    time.sleep(3)
    raise RuntimeError(f"Không gọi được Gemini sau nhiều lần thử: {last_err}")


async def synthesize_tts(text, out_audio):
    import edge_tts
    voices = [TTS_VOICE, "vi-VN-HoaiMyNeural"]
    for voice in voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="+8%")
                await communicate.save(out_audio)
                if os.path.exists(out_audio) and os.path.getsize(out_audio) > 1000:
                    return
            except Exception as e:
                print(f"Edge TTS ({voice}) lỗi lần {attempt + 1}: {e}")
                await asyncio.sleep(2)

    # Dự phòng bằng Google TTS khi IP GitHub bị Edge TTS chặn
    print("-> Chuyển sang giọng đọc dự phòng Google TTS...")
    chunks = textwrap.wrap(text, width=180, break_long_words=False) or [text]
    with open(out_audio, "wb") as f_out:
        for chunk in chunks:
            r = requests.get(
                "https://translate.google.com/translate_tts",
                params={"ie": "UTF-8", "q": chunk, "tl": "vi", "client": "tw-ob"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=20,
            )
            r.raise_for_status()
            f_out.write(r.content)


def get_audio_duration(audio_path):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
        capture_output=True, text=True, check=True,
    )
    return max(1.5, float(res.stdout.strip()))


def load_font(size):
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def draw_stickman(draw, cx, cy, scale, pose="explain", mouth_open=False, bob_y=0):
    """Vẽ nhân vật Stickman minh họa với các tư thế và biểu cảm khác nhau."""
    cy = cy + bob_y
    line_w = max(6, int(10 * scale))
    white = (248, 250, 252)
    accent = (56, 189, 248)
    head_r = int(52 * scale)
    head_y = cy - int(170 * scale)

    # Đầu
    draw.ellipse(
        [cx - head_r, head_y - head_r, cx + head_r, head_y + head_r],
        fill=(15, 23, 42), outline=white, width=line_w
    )

    # Mắt
    eye_y = head_y - int(8 * scale)
    eye_dx = int(18 * scale)
    eye_r = max(3, int(6 * scale))
    if pose == "shock":
        draw.ellipse([cx - eye_dx - eye_r - 3, eye_y - eye_r - 3, cx - eye_dx + eye_r + 3, eye_y + eye_r + 3], outline=accent, width=3)
        draw.ellipse([cx + eye_dx - eye_r - 3, eye_y - eye_r - 3, cx + eye_dx + eye_r + 3, eye_y + eye_r + 3], outline=accent, width=3)
    else:
        draw.ellipse([cx - eye_dx - eye_r, eye_y - eye_r, cx - eye_dx + eye_r, eye_y + eye_r], fill=white)
        draw.ellipse([cx + eye_dx - eye_r, eye_y - eye_r, cx + eye_dx + eye_r, eye_y + eye_r], fill=white)

    # Miệng (đóng/mở để tạo hiệu ứng đang nói)
    mouth_y = head_y + int(20 * scale)
    if mouth_open:
        draw.ellipse([cx - int(14 * scale), mouth_y - int(8 * scale), cx + int(14 * scale), mouth_y + int(12 * scale)], fill=accent)
    else:
        draw.line([(cx - int(14 * scale), mouth_y), (cx + int(14 * scale), mouth_y)], fill=white, width=max(3, int(5 * scale)))

    # Thân
    neck_y = head_y + head_r
    hip_y = neck_y + int(130 * scale)
    draw.line([(cx, neck_y), (cx, hip_y)], fill=white, width=line_w)

    # Tay theo tư thế
    sh_y = neck_y + int(22 * scale)
    if pose == "point_up":
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y - int(40 * scale)), (cx - int(115 * scale), sh_y - int(120 * scale))], fill=accent, width=line_w)
        draw.line([(cx, sh_y), (cx + int(60 * scale), sh_y + int(45 * scale)), (cx + int(40 * scale), sh_y + int(90 * scale))], fill=white, width=line_w)
    elif pose == "think":
        draw.line([(cx, sh_y), (cx - int(55 * scale), sh_y + int(40 * scale)), (cx - int(25 * scale), head_y + int(35 * scale))], fill=white, width=line_w)
        draw.line([(cx, sh_y), (cx + int(60 * scale), sh_y + int(50 * scale)), (cx + int(20 * scale), sh_y + int(85 * scale))], fill=white, width=line_w)
    elif pose == "shock":
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y - int(35 * scale)), (cx - int(65 * scale), head_y)], fill=accent, width=line_w)
        draw.line([(cx, sh_y), (cx + int(75 * scale), sh_y - int(35 * scale)), (cx + int(65 * scale), head_y)], fill=accent, width=line_w)
    elif pose == "celebrate":
        draw.line([(cx, sh_y), (cx - int(70 * scale), sh_y - int(80 * scale))], fill=accent, width=line_w)
        draw.line([(cx, sh_y), (cx + int(70 * scale), sh_y - int(80 * scale))], fill=accent, width=line_w)
    elif pose == "chart":
        draw.line([(cx, sh_y), (cx - int(90 * scale), sh_y - int(70 * scale))], fill=accent, width=line_w)
        draw.line([(cx, sh_y), (cx + int(65 * scale), sh_y + int(55 * scale))], fill=white, width=line_w)
    else:  # explain
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y + int(15 * scale)), (cx - int(105 * scale), sh_y - int(25 * scale))], fill=white, width=line_w)
        draw.line([(cx, sh_y), (cx + int(70 * scale), sh_y + int(30 * scale)), (cx + int(95 * scale), sh_y + int(5 * scale))], fill=white, width=line_w)

    # Chân
    draw.line([(cx, hip_y), (cx - int(45 * scale), hip_y + int(105 * scale))], fill=white, width=line_w)
    draw.line([(cx, hip_y), (cx + int(45 * scale), hip_y + int(105 * scale))], fill=white, width=line_w)


def render_scene_frames(scene_idx, total_scenes, scene, out_dir):
    """Vẽ 2 khung hình (miệng đóng/mở + nhún nhẹ) cho mỗi phân cảnh."""
    font_title = load_font(64)
    font_sub = load_font(40)
    font_badge = load_font(30)

    pose = scene.get("pose", "explain")
    keyword = str(scene.get("keyword", "PHÂN TÍCH")).upper()
    subtext = str(scene.get("subtext", ""))

    frame_paths = []
    for f_idx, (mouth_open, bob_y) in enumerate([(False, 0), (True, -8)]):
        img = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (15, 23, 42))
        draw = ImageDraw.Draw(img)

        # Lưới nền hiện đại
        for gx in range(0, VIDEO_WIDTH, 90):
            draw.line([(gx, 0), (gx, VIDEO_HEIGHT)], fill=(24, 34, 56), width=2)
        for gy in range(0, VIDEO_HEIGHT, 90):
            draw.line([(0, gy), (VIDEO_WIDTH, gy)], fill=(24, 34, 56), width=2)

        # Thanh tiến trình phía trên
        progress_w = int((VIDEO_WIDTH - 120) * ((scene_idx + 1) / max(1, total_scenes)))
        draw.rounded_rectangle([60, 70, VIDEO_WIDTH - 60, 86], radius=8, fill=(30, 41, 59))
        draw.rounded_rectangle([60, 70, 60 + progress_w, 86], radius=8, fill=(56, 189, 248))

        # Nhãn phần
        draw.rounded_rectangle([60, 120, 290, 175], radius=24, fill=(30, 58, 138))
        draw.text((175, 147), f"PHẦN {scene_idx + 1}/{total_scenes}", font=font_badge, fill=(186, 230, 253), anchor="mm")

        # Bảng phân tích trung tâm (nửa trên màn hình)
        card_top, card_bottom = 220, 920
        draw.rounded_rectangle([60, card_top, VIDEO_WIDTH - 60, card_bottom], radius=36, fill=(30, 41, 59), outline=(56, 189, 248), width=4)

        wrapped_kw = textwrap.wrap(keyword, width=18)
        y_cursor = card_top + 130
        for line in wrapped_kw[:3]:
            draw.text((VIDEO_WIDTH // 2, y_cursor), line, font=font_title, fill=(248, 250, 252), anchor="mm")
            y_cursor += 86

        if subtext:
            wrapped_sub = textwrap.wrap(subtext, width=28)
            y_cursor += 30
            for line in wrapped_sub[:3]:
                draw.text((VIDEO_WIDTH // 2, y_cursor), line, font=font_sub, fill=(148, 163, 184), anchor="mm")
                y_cursor += 54

        # Vẽ minh họa biểu đồ nhỏ nếu pose là chart
        if pose == "chart":
            bars = [90, 140, 200, 270]
            bx = 270
            for i, bh in enumerate(bars):
                color = (56, 189, 248) if i == len(bars) - 1 else (71, 85, 105)
                draw.rounded_rectangle([bx, 840 - bh, bx + 90, 840], radius=10, fill=color)
                bx += 140

        # Nhân vật Stickman dẫn chuyện ở nửa dưới
        draw_stickman(draw, cx=VIDEO_WIDTH // 2, cy=1350, scale=1.35, pose=pose, mouth_open=mouth_open, bob_y=bob_y)

        p = os.path.join(out_dir, f"scene_{scene_idx:02d}_f{f_idx}.png")
        img.save(p)
        frame_paths.append(p)

    return frame_paths


def build_ass_subtitles(scenes_meta, ass_path):
    """Tạo file phụ đề .ass hiển thị chữ tiếng Việt rõ nét ở phần dưới."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {VIDEO_WIDTH}\n"
        f"PlayResY: {VIDEO_HEIGHT}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,DejaVu Sans,56,&H00FFFFFF,&H0000FFFF,&H000F172A,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,70,70,220,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    def fmt_ts(sec):
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    lines = [header]
    cur = 0.0
    for item in scenes_meta:
        dur = item["duration"]
        words = item["narration"].split()
        chunks = [" ".join(words[i:i + 9]) for i in range(0, len(words), 9)] or [item["narration"]]
        chunk_dur = dur / len(chunks)
        for ch in chunks:
            lines.append(f"Dialogue: 0,{fmt_ts(cur)},{fmt_ts(cur + chunk_dur)},Default,,0,0,0,,{ch}\n")
            cur += chunk_dur

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def pick_royalty_free_bgm():
    if os.path.isdir(BGM_DIR):
        files = [os.path.join(BGM_DIR, f) for f in os.listdir(BGM_DIR) if f.lower().endswith((".mp3", ".wav", ".m4a"))]
        if files:
            return random.choice(files)
    return None


def render_final_video(scenes_meta, ass_path, final_path):
    """Dựng từng cảnh (2 ảnh luân phiên tạo cảm giác nói) rồi ghép lại với phụ đề & nhạc nền."""
    clip_paths = []
    concat_list_path = os.path.join(OUTPUT_DIR, "concat.txt")

    for idx, item in enumerate(scenes_meta):
        dur = item["duration"]
        f0, f1 = item["frames"]
        clip_out = os.path.join(OUTPUT_DIR, f"clip_{idx:02d}.mp4")

        seq_file = os.path.join(OUTPUT_DIR, f"seq_{idx:02d}.txt")
        steps = max(2, int(math.ceil(dur / 0.18)))
        with open(seq_file, "w", encoding="utf-8") as sf:
            for s in range(steps):
                sf.write(f"file '{os.path.abspath(f0 if s % 2 == 0 else f1)}'\n")
                sf.write("duration 0.18\n")
            sf.write(f"file '{os.path.abspath(f0)}'\n")

        subprocess.run([
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", seq_file,
            "-i", item["audio"],
            "-t", f"{dur:.3f}",
            "-vf", f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT},fps=30,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "128k",
            clip_out,
        ], check=True)
        clip_paths.append(clip_out)

    with open(concat_list_path, "w", encoding="utf-8") as cf:
        for cp in clip_paths:
            cf.write(f"file '{os.path.abspath(cp)}'\n")

    merged_raw = os.path.join(OUTPUT_DIR, "merged_raw.mp4")
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", concat_list_path,
        "-c", "copy",
        merged_raw,
    ], check=True)

    bgm_file = pick_royalty_free_bgm()
    ass_escaped = ass_path.replace("\\", "/").replace(":", "\\:")

    if bgm_file:
        cmd = [
            "ffmpeg", "-y",
            "-i", merged_raw,
            "-stream_loop", "-1", "-i", bgm_file,
            "-t", str(TARGET_MAX_SECONDS),
            "-filter_complex", f"[0:v]ass='{ass_escaped}'[v];[0:a]volume=1.15[a0];[1:a]volume=0.10[a1];[a0][a1]amix=inputs=2:duration=first[a]",
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            final_path,
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", merged_raw,
            "-t", str(TARGET_MAX_SECONDS),
            "-vf", f"ass='{ass_escaped}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "copy", "-movflags", "+faststart",
            final_path,
        ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(youtube, video_path, script_data):
    title = str(script_data.get("title") or "Phân Tích Thú Vị Mỗi Ngày #shorts")[:95]
    desc = str(script_data.get("description") or "Video phân tích tự động #shorts #phantich").strip()[:4900]
    tags = [str(t).strip()[:30] for t in (script_data.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": title,
            "description": desc,
            "tags": tags,
            "categoryId": "27",  # 27 = Education (Giáo dục & Phân tích)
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
    print(f"ĐĂNG THÀNH CÔNG! Link: https://youtube.com/watch?v={response['id']}")
    return response["id"]


def main():
    youtube = get_youtube_service()

    print("1. Đang chọn chủ đề phân tích mới...")
    topic = pick_fresh_topic()
    print(f"-> Chủ đề: {topic}")

    print("2. Đang gọi Gemini biên kịch phân cảnh 1-3 phút...")
    script_data = generate_analysis_script(topic)

    scenes_meta = []
    total_duration = 0.0
    total_scenes = len(script_data["scenes"])

    print(f"3. Đang tạo giọng đọc & vẽ nhân vật Stickman cho {total_scenes} cảnh...")
    for idx, scene in enumerate(script_data["scenes"]):
        audio_path = os.path.join(OUTPUT_DIR, f"voice_{idx:02d}.mp3")
        asyncio.run(synthesize_tts(scene["narration"], audio_path))
        dur = get_audio_duration(audio_path) + 0.25
        frames = render_scene_frames(idx, total_scenes, scene, OUTPUT_DIR)
        scenes_meta.append({
            "narration": scene["narration"],
            "audio": audio_path,
            "duration": dur,
            "frames": frames,
        })
        total_duration += dur

    print(f"-> Tổng thời lượng dự kiến: {total_duration:.1f} giây")
    ass_path = os.path.join(OUTPUT_DIR, "subtitles.ass")
    build_ass_subtitles(scenes_meta, ass_path)

    final_path = os.path.join(OUTPUT_DIR, "final_analysis.mp4")
    print("4. Đang render video hoàn chỉnh bằng FFmpeg...")
    render_final_video(scenes_meta, ass_path, final_path)

    print("5. Đang đăng lên kênh YouTube...")
    vid_id = upload_to_youtube(youtube, final_path, script_data)
    save_posted_topic(vid_id, topic, script_data.get("title", ""))


if __name__ == "__main__":
    main()
