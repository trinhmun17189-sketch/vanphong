import os
import re
import json
import math
import time
import base64
import random
import urllib.parse
import textwrap
import subprocess
import asyncio
import requests
from PIL import Image, ImageDraw, ImageFont
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH KỂ CHUYỆN LỊCH SỬ VIỆT NAM (9:16) ==================
TARGET_MAX_SECONDS = 90        # 55-90s (chuẩn Shorts kể chuyện cuốn hút)
VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
PRIVACY_STATUS = "public"      # "public" hoặc "unlisted"
TTS_VOICE = "vi-VN-NamMinhNeural"
OUTPUT_DIR = "output"
BGM_DIR = "bgm"                # Thư mục nhạc nền không bản quyền (.mp3/.wav) nếu có
TOPICS_HISTORY_FILE = "posted_topics.json"

VN_HISTORY_TOPICS = [
    "Trần Hưng Đạo và câu nói 'Nếu bệ hạ muốn hàng, trước hết hãy chém đầu thần đi'",
    "Ngô Quyền và trận thủy chiến đóng cọc trên sông Bạch Đằng năm 938",
    "Lý Thường Kiệt và bản tuyên ngôn độc lập đầu tiên Nam Quốc Sơn Hà",
    "Vua Quang Trung hành quân thần tốc đại phá 29 vạn quân Thanh dịp Tết Kỷ Dậu",
    "Trần Quốc Toản bóp nát quả cam vì tuổi nhỏ không được dự bàn việc nước",
    "Hai Bà Trưng phất cờ khởi nghĩa ở Hát Môn giành lại độc lập",
    "Bà Triệu và câu nói bất hủ 'Tôi muốn cưỡi cơn gió mạnh, đạp luồng sóng dữ'",
    "Lê Lợi trả gươm thần cho Rùa Vàng ở hồ Hoàn Kiếm sau 10 năm kháng chiến",
    "Yết Kiêu và biệt tài lặn nước đục thuyền giặc Nguyên Mông",
    "Phạm Ngũ Lão ngồi đan sọt giữa đường bị đâm trúng đùi vẫn không hay biết",
    "Nguyễn Trãi và bức thư dụ hàng quân Minh bằng sức mạnh của ngòi bút",
    "Vua Trần Nhân Tông hai lần lãnh đạo quân dân đánh thắng đế chế Mông-Nguyên",
    "Đinh Bộ Lĩnh tập trận cờ lau và công cuộc dẹp loạn 12 sứ quân thống nhất đất nước",
    "Lý Công Uẩn và Chiếu dời đô nhìn thấy long mạch thành Thăng Long",
    "Nữ tướng Bùi Thị Xuân và đội tượng binh lẫy lừng thời Tây Sơn",
    "Trần Bình Trọng và khí phách 'Ta thà làm quỷ nước Nam chứ không thèm làm vương đất Bắc'",
    "Lê Đại Hành phá tan quân Tống trên sông Bạch Đằng và chiêu ngoại giao khéo léo",
    "An Dương Vương và bi kịch nỏ thần Cổ Loa cùng mối tình Mỵ Châu - Trọng Thủy",
    "Nguyễn Huệ đại thắng Rạch Gầm - Xoài Mút bằng kế phục binh thiên tài",
    "Võ Thị Sáu và những bước chân hiên ngang trước giờ phút cuối ở Côn Đảo",
]
# ==============================================================================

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
        json.dump(topics[-300:], f, ensure_ascii=False, indent=2)


def pick_fresh_history_topic():
    history = load_posted_topics()
    used_topics = set()
    for item in history:
        val = (item.get("topic") or item.get("title") or "") if isinstance(item, dict) else str(item)
        if val:
            used_topics.add(val.lower().strip())

    unused = [t for t in VN_HISTORY_TOPICS if t.lower().strip() not in used_topics]
    if unused:
        return random.choice(unused)
    return f"Một câu chuyện lịch sử Việt Nam hào hùng chưa từng kể (ngẫu nhiên #{random.randint(100, 999)})"


def call_gemini_json(prompt):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Thiếu GEMINI_API_KEY để tự động biên kịch.")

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
                    return json.loads(raw_text)
                except Exception as e:
                    last_err = e
                    time.sleep(3)
    raise RuntimeError(f"Không gọi được Gemini: {last_err}")


def generate_history_story_script(topic):
    prompt = (
        f'Bạn là người kể chuyện Lịch sử Việt Nam xuất sắc trên YouTube Shorts (giọng kể truyền cảm, kịch tính, có cao trào như phim ngắn).\n'
        f'Chủ đề lịch sử: "{topic}"\n\n'
        "Hãy viết một kịch bản kể chuyện ngắn dài khoảng 55 đến 75 giây (tổng 170 đến 230 từ tiếng Việt).\n"
        "Yêu cầu:\n"
        "- Câu mở đầu đi thẳng vào bối cảnh gay cấn hoặc nghịch lý lịch sử, không chào hỏi.\n"
        "- Lời văn tự nhiên, giàu hình ảnh, dễ nghe, đoạn cuối đọng lại cảm xúc tự hào.\n"
        "- Chia thành 7 đến 9 cảnh liên tiếp. Mỗi cảnh kèm 1 mô tả hình ảnh 3D điện ảnh bằng tiếng Anh (bối cảnh cổ trang Việt Nam, áo giáp/áo dài/sông núi Việt Nam, ánh sáng kịch tính, phong cách 3D Pixar/Unreal Engine, không chữ).\n\n"
        "Trả về ĐÚNG 1 JSON hợp lệ:\n"
        "{\n"
        '  "title": "Tiêu đề ngắn gây tò mò về lịch sử Việt Nam, dưới 65 ký tự, kết thúc bằng #shorts",\n'
        '  "description": "Mô tả 2 dòng ý nghĩa lịch sử kèm hashtag #shorts #lichsuvietnam #lichsu",\n'
        '  "tags": ["shorts", "lịch sử việt nam", "sử việt", "kể chuyện lịch sử", "hào khí việt nam"],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "narration": "Lời kể cảnh này (20-30 từ tiếng Việt tự nhiên)",\n'
        '      "visual_prompt": "Vertical 9:16 3D cinematic animated scene of ancient Vietnamese history, ..., dramatic golden hour lighting, Unreal Engine 5 stylized 3D render, no text, no watermark"\n'
        "    }\n"
        "  ]\n"
        "}"
    )
    data = call_gemini_json(prompt)
    if not isinstance(data.get("scenes"), list) or len(data["scenes"]) < 4:
        raise RuntimeError("Kịch bản AI trả về không đủ phân cảnh.")
    return data


def fetch_fullscreen_3d_art(scene_idx, visual_prompt, out_path):
    """Tạo ảnh 3D toàn màn hình 9:16 cho từng cảnh kể chuyện."""
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if api_key and visual_prompt:
        for img_model in ["gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-2.5-flash-image"]:
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{img_model}:generateContent?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": visual_prompt}]}],
                        "generationConfig": {"responseModalities": ["IMAGE"]},
                    },
                    timeout=45,
                )
                if r.status_code == 200:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    for p in parts:
                        if "inlineData" in p and p["inlineData"].get("data"):
                            with open(out_path, "wb") as f:
                                f.write(base64.b64decode(p["inlineData"]["data"]))
                            print(f"  [Cảnh {scene_idx + 1}] Tạo ảnh 3D thành công ({img_model})")
                            return True
            except Exception:
                pass

    # Dự phòng Pollinations 9:16 (miễn phí, không cần key)
    for attempt in range(2):
        try:
            encoded = urllib.parse.quote(visual_prompt[:300])
            url = f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&model=flux&nologo=true&seed={random.randint(1, 99999)}"
            r = requests.get(url, timeout=45)
            if r.status_code == 200 and len(r.content) > 15000:
                with open(out_path, "wb") as f:
                    f.write(r.content)
                print(f"  [Cảnh {scene_idx + 1}] Tạo ảnh 3D thành công (Pollinations)")
                return True
        except Exception:
            time.sleep(2)

    # Nền điện ảnh dự phòng tối giản nếu cả 2 nguồn ảnh bị nghẽn
    print(f"  [Cảnh {scene_idx + 1}] Cảnh báo: API ảnh bị nghẽn, dùng nền sử thi dự phòng.")
    img = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (18, 14, 12))
    draw = ImageDraw.Draw(img)
    for y in range(VIDEO_HEIGHT):
        ratio = y / VIDEO_HEIGHT
        r_c = int(28 * (1 - ratio) + 12 * ratio)
        g_c = int(18 * (1 - ratio) + 10 * ratio)
        b_c = int(12 * (1 - ratio) + 14 * ratio)
        draw.line([(0, y), (VIDEO_WIDTH, y)], fill=(r_c, g_c, b_c))
    # Họa tiết vòng tròn trống đồng mờ ở giữa
    cx, cy = VIDEO_WIDTH // 2, VIDEO_HEIGHT // 2 - 80
    for rad in [160, 250, 340, 420]:
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(120, 82, 34), width=3)
    img.save(out_path)
    return False


def fit_9_16_image(src_path, dst_path):
    """Chuẩn hóa ảnh về đúng 1080x1920 sắc nét để đưa vào zoompan."""
    im = Image.open(src_path).convert("RGB")
    ratio = max(VIDEO_WIDTH / im.width, VIDEO_HEIGHT / im.height)
    im = im.resize((int(im.width * ratio), int(im.height * ratio)), Image.LANCZOS)
    left = (im.width - VIDEO_WIDTH) // 2
    top = (im.height - VIDEO_HEIGHT) // 2
    im = im.crop((left, top, left + VIDEO_WIDTH, top + VIDEO_HEIGHT))
    im.save(dst_path, quality=95)


async def synthesize_tts(text, out_audio):
    import edge_tts
    voices = [TTS_VOICE, "vi-VN-HoaiMyNeural"]
    for voice in voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="+10%")
                await communicate.save(out_audio)
                if os.path.exists(out_audio) and os.path.getsize(out_audio) > 1000:
                    return
            except Exception as e:
                print(f"Edge TTS ({voice}) lỗi lần {attempt + 1}: {e}")
                await asyncio.sleep(2)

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


def build_ass_subtitles(scenes_meta, ass_path):
    """Phụ đề kiểu kể chuyện Shorts: chữ trắng to viền đen đậm, nằm gọn trong Safe Zone dưới."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {VIDEO_WIDTH}\n"
        f"PlayResY: {VIDEO_HEIGHT}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,DejaVu Sans,54,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,80,160,400,1\n\n"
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
        chunks = [" ".join(words[i:i + 5]) for i in range(0, len(words), 5)] or [item["narration"]]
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
    """Dựng từng cảnh full-screen 9:16 chuyển động zoompan xen kẽ rồi ghép phụ đề & nhạc nền."""
    clip_paths = []
    concat_list_path = os.path.join(OUTPUT_DIR, "concat.txt")

    for idx, item in enumerate(scenes_meta):
        dur = item["duration"]
        img_path = item["image"]
        clip_out = os.path.join(OUTPUT_DIR, f"clip_{idx:02d}.mp4")
        frames_count = max(30, int(dur * 30))

        # Xen kẽ Zoom In và Zoom Out để tạo nhịp điện ảnh
        if idx % 2 == 0:
            zp = f"zoompan=z='min(zoom+0.0012,1.12)':d={frames_count}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps=30"
        else:
            zp = f"zoompan=z='if(lte(zoom,1.0),1.12,max(1.0,zoom-0.0012))':d={frames_count}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps=30"

        subprocess.run([
            "ffmpeg", "-y",
            "-loop", "1", "-t", f"{dur:.3f}", "-i", img_path,
            "-i", item["audio"],
            "-t", f"{dur:.3f}",
            "-vf", f"scale=1200:2133,{zp},format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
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
            "-filter_complex", f"[0:v]ass='{ass_escaped}'[v];[0:a]volume=1.15[a0];[1:a]volume=0.14[a1];[a0][a1]amix=inputs=2:duration=first[a]",
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            final_path,
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", merged_raw,
            "-t", str(TARGET_MAX_SECONDS),
            "-vf", f"ass='{ass_escaped}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "copy", "-movflags", "+faststart",
            final_path,
        ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(youtube, video_path, script_data):
    title = str(script_data.get("title") or "Chuyện Lịch Sử Việt Nam Hào Hùng #shorts")[:95]
    desc = str(script_data.get("description") or "Kể chuyện lịch sử Việt Nam #shorts #lichsuvietnam").strip()[:4900]
    tags = [str(t).strip()[:30] for t in (script_data.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": title,
            "description": desc,
            "tags": tags,
            "categoryId": "27",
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
    print(f"ĐĂNG THÀNH CÔNG! Link: https://youtube.com/shorts/{response['id']}")
    return response["id"]


def main():
    youtube = get_youtube_service()

    print("1. Đang chọn câu chuyện lịch sử Việt Nam mới...")
    topic = pick_fresh_history_topic()
    print(f"-> Chủ đề: {topic}")

    print("2. Đang gọi Gemini viết kịch bản kể chuyện kịch tính...")
    script_data = generate_history_story_script(topic)

    scenes_meta = []
    total_duration = 0.0
    total_scenes = len(script_data["scenes"])

    print(f"3. Đang tạo giọng đọc & ảnh 3D toàn màn hình cho {total_scenes} cảnh...")
    for idx, scene in enumerate(script_data["scenes"]):
        audio_path = os.path.join(OUTPUT_DIR, f"voice_{idx:02d}.mp3")
        asyncio.run(synthesize_tts(scene["narration"], audio_path))
        dur = get_audio_duration(audio_path) + 0.18

        raw_art = os.path.join(OUTPUT_DIR, f"raw_art_{idx:02d}.png")
        fit_art = os.path.join(OUTPUT_DIR, f"scene_art_{idx:02d}.png")
        fetch_fullscreen_3d_art(idx, scene.get("visual_prompt", ""), raw_art)
        fit_9_16_image(raw_art, fit_art)

        scenes_meta.append({
            "narration": scene["narration"],
            "audio": audio_path,
            "duration": dur,
            "image": fit_art,
        })
        total_duration += dur

    print(f"-> Tổng thời lượng dự kiến: {total_duration:.1f} giây")
    ass_path = os.path.join(OUTPUT_DIR, "subtitles.ass")
    build_ass_subtitles(scenes_meta, ass_path)

    final_path = os.path.join(OUTPUT_DIR, "final_analysis.mp4")
    print("4. Đang render video kể chuyện 9:16 bằng FFmpeg...")
    render_final_video(scenes_meta, ass_path, final_path)

    print("5. Đang đăng lên kênh YouTube Shorts...")
    vid_id = upload_to_youtube(youtube, final_path, script_data)
    save_posted_topic(vid_id, topic, script_data.get("title", ""))


if __name__ == "__main__":
    main()
