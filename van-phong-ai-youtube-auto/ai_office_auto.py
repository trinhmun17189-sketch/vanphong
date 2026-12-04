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
import xml.etree.ElementTree as ET
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ================== CẤU HÌNH VIDEO PHÂN TÍCH PRO 1-3 PHÚT ==================
TARGET_MAX_SECONDS = 175       # Tối đa < 3 phút (chuẩn YouTube Shorts 3 phút)
VIDEO_WIDTH = 1080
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
# ===========================================================================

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
        f'Bạn là đạo diễn & biên kịch kênh YouTube phân tích chuyên sâu triệu view (phong cách Vox / Kurzgesagt).\n'
        f'Chủ đề: "{topic}"\n\n'
        "Hãy viết kịch bản phân tích thông minh, sắc bén, thời lượng 1 phút 30 giây đến 2 phút 30 giây (260 đến 360 từ tiếng Việt).\n"
        "Trả về ĐÚNG 1 JSON hợp lệ (không thêm markdown) theo cấu trúc:\n"
        "{\n"
        '  "title": "Tiêu đề tiếng Việt gây tò mò mạnh, dưới 68 ký tự, kết thúc bằng #shorts",\n'
        '  "description": "Mô tả 2-3 dòng giá trị kèm hashtag #shorts #phantich #kienthuc",\n'
        '  "tags": ["shorts", "phân tích", "tâm lý học", "kiến thức", "tư duy"],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "narration": "Lời thoại cảnh này (22-36 từ). Cảnh 1 PHẢI là câu Hook 3 giây đầu cực sốc hoặc nghịch lý.",\n'
        '      "keyword": "TIÊU ĐỀ NGẮN (3-5 từ viết hoa)",\n'
        '      "highlight_stat": "1 con số hoặc cụm từ đối lập cực ngắn (vd: 500K -> 299K hoặc 73% BỊ ĐÁNH LỪA)",\n'
        '      "bullet_1": "Ý chính ngắn gọn 1 (dưới 7 từ)",\n'
        '      "bullet_2": "Ý chính ngắn gọn 2 (dưới 7 từ)",\n'
        '      "visual_prompt": "Detailed dark editorial 3D illustration prompt in English matching this scene, moody cyan and amber lighting, minimalist vector-3D style, no text, no watermark",\n'
        '      "pose": "Chọn 1 trong: explain, point_up, think, shock, chart, celebrate"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Yêu cầu tạo 9 đến 11 cảnh trong mảng scenes."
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


def fetch_scene_artwork(visual_prompt, out_path):
    """Tạo ảnh minh họa chất lượng cao cho từng cảnh (Gemini Image -> Pollinations fallback)."""
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if api_key and visual_prompt:
        for img_model in ["gemini-3.1-flash-image", "gemini-2.5-flash-image"]:
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{img_model}:generateContent?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": visual_prompt}]}],
                        "generationConfig": {"responseModalities": ["IMAGE"]},
                    },
                    timeout=35,
                )
                if r.status_code == 200:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    for p in parts:
                        if "inlineData" in p and p["inlineData"].get("data"):
                            img_bytes = base64.b64decode(p["inlineData"]["data"])
                            with open(out_path, "wb") as f:
                                f.write(img_bytes)
                            return True
            except Exception:
                pass

    # Dự phòng bằng Pollinations (miễn phí, không cần key)
    if visual_prompt:
        try:
            encoded = urllib.parse.quote(visual_prompt[:280])
            url = f"https://image.pollinations.ai/prompt/{encoded}?width=960&height=640&nologo=true&seed={random.randint(1, 99999)}"
            r = requests.get(url, timeout=30)
            if r.status_code == 200 and len(r.content) > 15000:
                with open(out_path, "wb") as f:
                    f.write(r.content)
                return True
        except Exception:
            pass
    return False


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
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def draw_pro_stickman_sprite(pose="explain", mouth_open=False, out_path=None):
    """Vẽ nhân vật Stickman chất lượng cao (khử răng cưa 2x, nền trong suốt, có hào quang và đạo cụ)."""
    W, H = 560, 620
    S = 2  # Supersampling 2x để đường nét cực mịn
    img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    cx, cy = (W * S) // 2, int(H * S * 0.62)
    scale = 1.15 * S
    line_w = int(13 * scale)
    white = (248, 250, 252, 255)
    cyan = (56, 189, 248, 255)
    amber = (251, 191, 36, 255)
    dark_bg = (15, 23, 42, 255)

    head_r = int(58 * scale)
    head_y = cy - int(185 * scale)

    # Hào quang nhẹ sau đầu
    glow = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse([cx - head_r * 1.8, head_y - head_r * 1.8, cx + head_r * 1.8, head_y + head_r * 1.8], fill=(56, 189, 248, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=28))
    img = Image.alpha_composite(img, glow)
    draw = ImageDraw.Draw(img)

    # Đầu + viền dày
    draw.ellipse([cx - head_r, head_y - head_r, cx + head_r, head_y + head_r], fill=dark_bg, outline=white, width=line_w)

    # Mắt & Lông mày biểu cảm
    eye_y = head_y - int(6 * scale)
    eye_dx = int(20 * scale)
    eye_r = int(7 * scale)
    if pose == "shock":
        draw.ellipse([cx - eye_dx - eye_r - 6, eye_y - eye_r - 6, cx - eye_dx + eye_r + 6, eye_y + eye_r + 6], outline=amber, width=6)
        draw.ellipse([cx + eye_dx - eye_r - 6, eye_y - eye_r - 6, cx + eye_dx + eye_r + 6, eye_y + eye_r + 6], outline=amber, width=6)
    elif pose == "think":
        draw.line([(cx - eye_dx - 14, eye_y - 18), (cx - eye_dx + 14, eye_y - 12)], fill=cyan, width=6)
        draw.line([(cx + eye_dx - 14, eye_y - 24), (cx + eye_dx + 14, eye_y - 24)], fill=cyan, width=6)
        draw.ellipse([cx - eye_dx - eye_r, eye_y - eye_r, cx - eye_dx + eye_r, eye_y + eye_r], fill=white)
        draw.ellipse([cx + eye_dx - eye_r, eye_y - eye_r, cx + eye_dx + eye_r, eye_y + eye_r], fill=white)
    else:
        draw.ellipse([cx - eye_dx - eye_r, eye_y - eye_r, cx - eye_dx + eye_r, eye_y + eye_r], fill=white)
        draw.ellipse([cx + eye_dx - eye_r, eye_y - eye_r, cx + eye_dx + eye_r, eye_y + eye_r], fill=white)

    # Miệng
    mouth_y = head_y + int(22 * scale)
    if mouth_open:
        draw.rounded_rectangle([cx - int(16 * scale), mouth_y - int(8 * scale), cx + int(16 * scale), mouth_y + int(14 * scale)], radius=12, fill=cyan)
    else:
        draw.arc([cx - int(18 * scale), mouth_y - int(8 * scale), cx + int(18 * scale), mouth_y + int(12 * scale)], start=10, end=170, fill=white, width=7)

    # Thân
    neck_y = head_y + head_r
    hip_y = neck_y + int(125 * scale)
    draw.line([(cx, neck_y), (cx, hip_y)], fill=white, width=line_w, joint="curve")

    # Tay + Đạo cụ
    sh_y = neck_y + int(24 * scale)
    if pose == "point_up":
        px, py = cx - int(115 * scale), sh_y - int(115 * scale)
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y - int(35 * scale)), (px, py)], fill=cyan, width=line_w, joint="curve")
        draw.line([(px, py), (px - int(35 * scale), py - int(55 * scale))], fill=amber, width=8)  # Que chỉ sáng
        draw.line([(cx, sh_y), (cx + int(55 * scale), sh_y + int(45 * scale)), (cx + int(35 * scale), sh_y + int(85 * scale))], fill=white, width=line_w, joint="curve")
    elif pose == "think":
        draw.line([(cx, sh_y), (cx - int(55 * scale), sh_y + int(40 * scale)), (cx - int(22 * scale), head_y + int(38 * scale))], fill=white, width=line_w, joint="curve")
        draw.line([(cx, sh_y), (cx + int(55 * scale), sh_y + int(50 * scale)), (cx + int(18 * scale), sh_y + int(85 * scale))], fill=white, width=line_w, joint="curve")
        # Bóng đèn ý tưởng
        bx, by = cx + int(88 * scale), head_y - int(45 * scale)
        draw.ellipse([bx - 22, by - 22, bx + 22, by + 22], fill=amber)
    elif pose == "shock":
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y - int(30 * scale)), (cx - int(65 * scale), head_y)], fill=amber, width=line_w, joint="curve")
        draw.line([(cx, sh_y), (cx + int(75 * scale), sh_y - int(30 * scale)), (cx + int(65 * scale), head_y)], fill=amber, width=line_w, joint="curve")
    elif pose == "celebrate":
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y - int(85 * scale))], fill=cyan, width=line_w)
        draw.line([(cx, sh_y), (cx + int(75 * scale), sh_y - int(85 * scale))], fill=cyan, width=line_w)
    elif pose == "chart":
        draw.line([(cx, sh_y), (cx - int(90 * scale), sh_y - int(65 * scale))], fill=cyan, width=line_w)
        draw.line([(cx, sh_y), (cx + int(70 * scale), sh_y + int(45 * scale))], fill=white, width=line_w)
    else:  # explain
        draw.line([(cx, sh_y), (cx - int(75 * scale), sh_y + int(15 * scale)), (cx - int(105 * scale), sh_y - int(25 * scale))], fill=white, width=line_w, joint="curve")
        draw.line([(cx, sh_y), (cx + int(75 * scale), sh_y + int(25 * scale)), (cx + int(100 * scale), sh_y - int(10 * scale))], fill=cyan, width=line_w, joint="curve")

    # Chân đứng vững
    draw.line([(cx, hip_y), (cx - int(42 * scale), hip_y + int(95 * scale))], fill=white, width=line_w)
    draw.line([(cx, hip_y), (cx + int(42 * scale), hip_y + int(95 * scale))], fill=white, width=line_w)

    img = img.resize((W, H), Image.LANCZOS)
    if out_path:
        img.save(out_path)
    return out_path


def build_stage_backdrop(scene_idx, total_scenes, scene, artwork_path, out_path):
    """Dựng phông nền 1080x1920 chuẩn Safe Zone Shorts: Ảnh AI sắc nét ở giữa + Thẻ thông số + Chừa trống vùng chữ & UI YouTube."""
    img = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (9, 13, 24))
    draw = ImageDraw.Draw(img)

    # Lưới kỹ thuật tinh tế làm nền
    for gx in range(0, VIDEO_WIDTH, 72):
        draw.line([(gx, 0), (gx, VIDEO_HEIGHT)], fill=(18, 26, 44), width=2)
    for gy in range(0, VIDEO_HEIGHT, 72):
        draw.line([(0, gy), (VIDEO_WIDTH, gy)], fill=(18, 26, 44), width=2)

    font_badge = load_font(28)
    font_title = load_font(56)
    font_stat = load_font(44)
    font_bullet = load_font(34)

    # SAFE ZONE TOP: bắt đầu từ y = 190 (né hoàn toàn thanh trạng thái & nút Back của Shorts)
    progress_w = int((VIDEO_WIDTH - 120) * ((scene_idx + 1) / max(1, total_scenes)))
    draw.rounded_rectangle([60, 190, VIDEO_WIDTH - 60, 204], radius=7, fill=(30, 41, 59))
    draw.rounded_rectangle([60, 190, 60 + progress_w, 204], radius=7, fill=(56, 189, 248))

    # Nhãn phần + Tiêu đề ngắn
    draw.rounded_rectangle([60, 228, 270, 278], radius=22, fill=(14, 116, 144))
    draw.text((165, 253), f"PHẦN {scene_idx + 1}/{total_scenes}", font=font_badge, fill=(224, 242, 254), anchor="mm")

    keyword = str(scene.get("keyword", "PHÂN TÍCH")).upper()
    wrapped_kw = textwrap.wrap(keyword, width=20)
    y_kw = 335
    for line in wrapped_kw[:2]:
        draw.text((VIDEO_WIDTH // 2, y_kw), line, font=font_title, fill=(248, 250, 252), anchor="mm")
        y_kw += 68

    # Khung hình ảnh minh họa trung tâm (y = 440 -> 1040)
    box_l, box_t, box_r, box_b = 60, 445, VIDEO_WIDTH - 60, 1025
    box_w, box_h = box_r - box_l, box_b - box_t

    if artwork_path and os.path.exists(artwork_path):
        art = Image.open(artwork_path).convert("RGB")
        # Crop lấp đầy khung 960x580
        ratio = max(box_w / art.width, box_h / art.height)
        art = art.resize((int(art.width * ratio), int(art.height * ratio)), Image.LANCZOS)
        left = (art.width - box_w) // 2
        top = (art.height - box_h) // 2
        art = art.crop((left, top, left + box_w, top + box_h))

        # Bo góc khung ảnh
        mask = Image.new("L", (box_w, box_h), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, box_w, box_h], radius=32, fill=255)
        img.paste(art, (box_l, box_t), mask)
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([box_l, box_t, box_r, box_b], radius=32, outline=(56, 189, 248), width=4)
    else:
        # Fallback Infographic giàu nội dung (không bao giờ để khung trống)
        draw.rounded_rectangle([box_l, box_t, box_r, box_b], radius=32, fill=(20, 30, 50), outline=(56, 189, 248), width=4)
        b1 = str(scene.get("bullet_1", "")).strip()
        b2 = str(scene.get("bullet_2", "")).strip()
        if b1:
            draw.rounded_rectangle([100, 500, VIDEO_WIDTH - 100, 620], radius=20, fill=(30, 41, 59))
            draw.text((135, 560), f"•  {b1}", font=font_bullet, fill=(226, 232, 240), anchor="lm")
        if b2:
            draw.rounded_rectangle([100, 650, VIDEO_WIDTH - 100, 770], radius=20, fill=(30, 41, 59))
            draw.text((135, 710), f"•  {b2}", font=font_bullet, fill=(226, 232, 240), anchor="lm")
        bars = [60, 105, 145, 195]
        bx = 270
        for i, bh in enumerate(bars):
            c = (56, 189, 248) if i == 3 else (71, 85, 105)
            draw.rounded_rectangle([bx, 980 - bh, bx + 95, 980], radius=10, fill=c)
            bx += 140

    # Thanh Highlight Stat nổi bật ngay dưới khung ảnh (y = 1045 -> 1125)
    stat = str(scene.get("highlight_stat", "")).replace("→", "->").replace("←", "<-").strip()
    if stat:
        draw.rounded_rectangle([110, 1045, VIDEO_WIDTH - 110, 1120], radius=24, fill=(30, 58, 138), outline=(251, 191, 36), width=3)
        draw.text((VIDEO_WIDTH // 2, 1082), stat[:32], font=font_stat, fill=(251, 191, 36), anchor="mm")

    img.save(out_path)
    return out_path


def build_ass_subtitles(scenes_meta, ass_path):
    """Phụ đề nằm gọn trong Safe Zone YouTube Shorts (MarginV = 470 -> y ≈ 1400, né hoàn toàn tên kênh & nút bên phải)."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {VIDEO_WIDTH}\n"
        f"PlayResY: {VIDEO_HEIGHT}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,DejaVu Sans,52,&H00FFFFFF,&H0000FFFF,&H00090D18,&HC0090D18,-1,0,0,0,100,100,0,0,1,5,2,2,70,170,480,1\n\n"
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
        chunks = [" ".join(words[i:i + 6]) for i in range(0, len(words), 6)] or [item["narration"]]
        chunk_dur = dur / len(chunks)
        for idx, ch in enumerate(chunks):
            # Xen kẽ màu vàng/trắng để tạo nhịp thị giác
            color_tag = "{\\c&H0024BFFD&}" if idx % 2 == 1 else "{\\c&H00FFFFFF&}"
            lines.append(f"Dialogue: 0,{fmt_ts(cur)},{fmt_ts(cur + chunk_dur)},Default,,0,0,0,,{color_tag}{ch}\n")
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
    """Render từng cảnh với chuyển động zoom nhẹ (Ken Burns), Stickman nhún 30fps mượt và ghép phụ đề Safe Zone."""
    clip_paths = []
    concat_list_path = os.path.join(OUTPUT_DIR, "concat.txt")

    for idx, item in enumerate(scenes_meta):
        dur = item["duration"]
        bg_img = item["backdrop"]
        sp_closed, sp_open = item["sprites"]
        clip_out = os.path.join(OUTPUT_DIR, f"clip_{idx:02d}.mp4")

        # Tạo chuỗi sprite miệng đóng/mở mỗi 0.16s
        seq_file = os.path.join(OUTPUT_DIR, f"seq_{idx:02d}.txt")
        steps = max(2, int(math.ceil(dur / 0.16)))
        with open(seq_file, "w", encoding="utf-8") as sf:
            for s in range(steps):
                sf.write(f"file '{os.path.abspath(sp_closed if s % 2 == 0 else sp_open)}'\n")
                sf.write("duration 0.16\n")
            sf.write(f"file '{os.path.abspath(sp_closed)}'\n")

        frames_count = max(30, int(dur * 30))
        # Zoom mượt 1.0 -> 1.06 trên nền + Stickman nhún theo sóng sin ở góc phải/trung tâm vùng dưới
        filter_c = (
            f"[0:v]scale=1160:2062,zoompan=z='min(zoom+0.0005,1.06)':d={frames_count}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps=30[bg];"
            f"[1:v]fps=30,format=rgba[sp];"
            f"[bg][sp]overlay=x='(W-w)/2-70':y='1060+10*sin(t*5)':shortest=1,format=yuv420p[v]"
        )

        subprocess.run([
            "ffmpeg", "-y",
            "-loop", "1", "-t", f"{dur:.3f}", "-i", bg_img,
            "-f", "concat", "-safe", "0", "-i", seq_file,
            "-i", item["audio"],
            "-t", f"{dur:.3f}",
            "-filter_complex", filter_c,
            "-map", "[v]", "-map", "2:a",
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
            "-filter_complex", f"[0:v]ass='{ass_escaped}'[v];[0:a]volume=1.15[a0];[1:a]volume=0.10[a1];[a0][a1]amix=inputs=2:duration=first[a]",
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
    title = str(script_data.get("title") or "Phân Tích Thú Vị Mỗi Ngày #shorts")[:95]
    desc = str(script_data.get("description") or "Video phân tích tự động #shorts #phantich").strip()[:4900]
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
            print(f"Đang đăng YouTube: {int(status.progress() * 100)}%")
    print(f"ĐĂNG THÀNH CÔNG! Link: https://youtube.com/watch?v={response['id']}")
    return response["id"]


def main():
    youtube = get_youtube_service()

    print("1. Đang chọn chủ đề phân tích mới...")
    topic = pick_fresh_topic()
    print(f"-> Chủ đề: {topic}")

    print("2. Đang gọi Gemini biên kịch phân cảnh Pro 1-3 phút...")
    script_data = generate_analysis_script(topic)

    scenes_meta = []
    total_duration = 0.0
    total_scenes = len(script_data["scenes"])

    print(f"3. Đang tạo giọng đọc, ảnh minh họa AI & Stickman Pro cho {total_scenes} cảnh...")
    for idx, scene in enumerate(script_data["scenes"]):
        audio_path = os.path.join(OUTPUT_DIR, f"voice_{idx:02d}.mp3")
        asyncio.run(synthesize_tts(scene["narration"], audio_path))
        dur = get_audio_duration(audio_path) + 0.25

        art_path = os.path.join(OUTPUT_DIR, f"art_{idx:02d}.png")
        has_art = fetch_scene_artwork(scene.get("visual_prompt", ""), art_path)

        backdrop_path = os.path.join(OUTPUT_DIR, f"backdrop_{idx:02d}.png")
        build_stage_backdrop(idx, total_scenes, scene, art_path if has_art else None, backdrop_path)

        pose = scene.get("pose", "explain")
        sp_closed = draw_pro_stickman_sprite(pose=pose, mouth_open=False, out_path=os.path.join(OUTPUT_DIR, f"sp_{idx:02d}_0.png"))
        sp_open = draw_pro_stickman_sprite(pose=pose, mouth_open=True, out_path=os.path.join(OUTPUT_DIR, f"sp_{idx:02d}_1.png"))

        scenes_meta.append({
            "narration": scene["narration"],
            "audio": audio_path,
            "duration": dur,
            "backdrop": backdrop_path,
            "sprites": (sp_closed, sp_open),
        })
        total_duration += dur

    print(f"-> Tổng thời lượng dự kiến: {total_duration:.1f} giây")
    ass_path = os.path.join(OUTPUT_DIR, "subtitles.ass")
    build_ass_subtitles(scenes_meta, ass_path)

    final_path = os.path.join(OUTPUT_DIR, "final_analysis.mp4")
    print("4. Đang render video Pro bằng FFmpeg...")
    render_final_video(scenes_meta, ass_path, final_path)

    print("5. Đang đăng lên kênh YouTube...")
    vid_id = upload_to_youtube(youtube, final_path, script_data)
    save_posted_topic(vid_id, topic, script_data.get("title", ""))


if __name__ == "__main__":
    main()
