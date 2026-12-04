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
        for img_model in ["gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-2.5-flash-image"]:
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


def _radial_sphere(size, base_rgb, highlight_rgb, shadow_rgb, light_offset=(-0.28, -0.28)):
    """Tạo khối cầu 3D có ánh sáng, vùng tối, rim light và độ mịn cao."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()
    r = size / 2.0
    lx = r + light_offset[0] * r
    ly = r + light_offset[1] * r
    max_d = math.hypot(r * 1.4, r * 1.4)

    for y in range(size):
        for x in range(size):
            dx = x - r
            dy = y - r
            dist_center = math.hypot(dx, dy)
            if dist_center <= r - 1:
                dl = math.hypot(x - lx, y - ly) / max_d
                t = min(1.0, max(0.0, dl * 1.25))
                if t < 0.35:
                    k = t / 0.35
                    c = [int(highlight_rgb[i] * (1 - k) + base_rgb[i] * k) for i in range(3)]
                else:
                    k = (t - 0.35) / 0.65
                    c = [int(base_rgb[i] * (1 - k) + shadow_rgb[i] * k) for i in range(3)]

                edge_ratio = dist_center / r
                if edge_ratio > 0.86:
                    rim = (edge_ratio - 0.86) / 0.14
                    c[0] = min(255, int(c[0] + 45 * rim))
                    c[1] = min(255, int(c[1] + 90 * rim))
                    c[2] = min(255, int(c[2] + 130 * rim))

                alpha = 255
                if dist_center > r - 2.2:
                    alpha = int(255 * max(0.0, (r - dist_center) / 1.2))
                px[x, y] = (c[0], c[1], c[2], alpha)
    return img


def draw_pro_stickman_sprite(pose="explain", mouth_open=False, out_path=None):
    """Vẽ nhân vật 3D phong cách Pixar/Robot có đổ bóng khối cầu và ánh sáng phản chiếu."""
    W, H = 460, 360
    S = 2
    img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    cx = (W * S) // 2
    cy = int(H * S * 0.42)

    # Hào quang 3D phía sau
    glow = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx - 240, cy - 210, cx + 240, cy + 230], fill=(14, 165, 233, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=42))
    img = Image.alpha_composite(img, glow)

    # Vẽ tay phía sau thân để nối khớp mượt mà
    draw = ImageDraw.Draw(img)
    hand = _radial_sphere(78, (226, 232, 240), (255, 255, 255), (100, 116, 139))
    joint = _radial_sphere(42, (59, 130, 246), (147, 197, 253), (29, 78, 216))

    if pose == "point_up":
        draw.line([(cx - 110, cy + 145), (cx - 190, cy + 55), (cx - 175, cy - 45)], fill=(37, 99, 235, 255), width=34)
        img.paste(joint, (cx - 211, cy + 34), joint)
    elif pose == "shock":
        draw.line([(cx - 110, cy + 145), (cx - 195, cy + 40), (cx - 175, cy - 35)], fill=(37, 99, 235, 255), width=34)
        draw.line([(cx + 110, cy + 145), (cx + 195, cy + 40), (cx + 175, cy - 35)], fill=(37, 99, 235, 255), width=34)
        img.paste(joint, (cx - 216, cy + 19), joint)
        img.paste(joint, (cx + 174, cy + 19), joint)
    elif pose == "celebrate":
        draw.line([(cx - 110, cy + 145), (cx - 185, cy - 40)], fill=(37, 99, 235, 255), width=34)
        draw.line([(cx + 110, cy + 145), (cx + 185, cy - 40)], fill=(37, 99, 235, 255), width=34)
    else:
        draw.line([(cx - 110, cy + 145), (cx - 175, cy + 110)], fill=(37, 99, 235, 255), width=32)
        draw.line([(cx + 110, cy + 145), (cx + 175, cy + 110)], fill=(37, 99, 235, 255), width=32)

    # Thân 3D
    torso = _radial_sphere(320, (37, 99, 235), (96, 165, 250), (15, 23, 42), (-0.25, -0.3))
    torso = torso.resize((320, 270), Image.LANCZOS)
    img.paste(torso, (cx - 160, cy + 85), torso)

    draw = ImageDraw.Draw(img)
    draw.arc([cx - 88, cy + 75, cx + 88, cy + 150], start=10, end=170, fill=(56, 189, 248, 255), width=11)

    # Bóng đổ dưới cằm
    chin_shadow = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(chin_shadow)
    cd.ellipse([cx - 100, cy + 68, cx + 100, cy + 135], fill=(5, 10, 20, 145))
    chin_shadow = chin_shadow.filter(ImageFilter.GaussianBlur(radius=15))
    img = Image.alpha_composite(img, chin_shadow)

    # Đầu 3D
    head_sz = 256
    head = _radial_sphere(head_sz, (226, 232, 240), (255, 255, 255), (100, 116, 139), (-0.32, -0.32))
    img.paste(head, (cx - head_sz // 2, cy - head_sz // 2 - 20), head)

    # Tai nghe 3D
    ear_l = _radial_sphere(66, (56, 189, 248), (186, 230, 253), (12, 74, 110))
    ear_r = _radial_sphere(66, (56, 189, 248), (186, 230, 253), (12, 74, 110))
    img.paste(ear_l, (cx - head_sz // 2 - 22, cy - 52), ear_l)
    img.paste(ear_r, (cx + head_sz // 2 - 44, cy - 52), ear_r)

    # Mặt kính đen bóng 3D
    draw = ImageDraw.Draw(img)
    vx1, vy1, vx2, vy2 = cx - 94, cy - 78, cx + 94, cy + 46
    draw.rounded_rectangle([vx1, vy1, vx2, vy2], radius=50, fill=(10, 15, 28, 255), outline=(56, 189, 248, 220), width=5)
    draw.arc([vx1 + 14, vy1 + 8, vx2 - 14, vy1 + 48], start=195, end=345, fill=(255, 255, 255, 75), width=5)

    # Đôi mắt 3D có ánh sáng phản chiếu
    eye_y = cy - 24
    for ex in [cx - 38, cx + 38]:
        ew, eh = (22, 28) if pose != "shock" else (26, 32)
        eye_col = (251, 191, 36, 255) if pose == "shock" else (56, 189, 248, 255)
        draw.ellipse([ex - ew, eye_y - eh, ex + ew, eye_y + eh], fill=eye_col)
        draw.ellipse([ex - 9, eye_y - 14, ex + 4, eye_y - 2], fill=(255, 255, 255, 245))
        draw.ellipse([ex + 5, eye_y + 7, ex + 12, eye_y + 14], fill=(255, 255, 255, 190))

    # Miệng LED
    my = cy + 18
    if mouth_open:
        draw.rounded_rectangle([cx - 22, my - 9, cx + 22, my + 13], radius=11, fill=(56, 189, 248, 255))
        draw.rounded_rectangle([cx - 12, my - 4, cx + 12, my + 7], radius=5, fill=(224, 242, 254, 255))
    else:
        draw.arc([cx - 22, my - 9, cx + 22, my + 11], start=15, end=165, fill=(56, 189, 248, 255), width=6)

    # Bàn tay 3D & đạo cụ nổi phía trước
    if pose == "point_up":
        img.paste(hand, (cx - 214, cy - 88), hand)
        draw.line([(cx - 175, cy - 85), (cx - 175, cy - 165)], fill=(251, 191, 36, 255), width=11)
        img.paste(hand, (cx + 120, cy + 125), hand)
    elif pose == "think":
        img.paste(hand, (cx - 95, cy + 25), hand)
        bulb = _radial_sphere(62, (251, 191, 36), (254, 243, 199), (180, 83, 9))
        img.paste(bulb, (cx + 150, cy - 120), bulb)
        img.paste(hand, (cx + 120, cy + 125), hand)
    elif pose in ("shock", "celebrate"):
        img.paste(hand, (cx - 214, cy - 75), hand)
        img.paste(hand, (cx + 136, cy - 75), hand)
    else:
        img.paste(hand, (cx - 205, cy + 95), hand)
        img.paste(hand, (cx + 127, cy + 95), hand)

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
        "Style: Default,DejaVu Sans,52,&H00FFFFFF,&H0000FFFF,&H00090D18,&HC0090D18,-1,0,0,0,100,100,0,0,1,5,2,2,70,170,425,1\n\n"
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
            f"[bg][sp]overlay=x='(W-w)/2-55':y='1030+10*sin(t*5)':shortest=1,format=yuv420p[v]"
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
