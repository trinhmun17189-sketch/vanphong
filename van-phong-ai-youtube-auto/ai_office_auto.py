import os
import re
import html
import json
import time
import random
import asyncio
import datetime
import subprocess
import urllib.parse
import feedparser
import requests
import edge_tts
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# =====================================================================
# VĂN PHÒNG AI 5 NHÂN VIÊN - YOUTUBE SHORTS AUTOMATION (GIAO DIỆN 60GIAY)
# =====================================================================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()

HISTORY_FILE = "posted_topics.json"
OUT_DIR = "output"
os.makedirs(OUT_DIR, exist_ok=True)

FULL_W, FULL_H = 1080, 1920
TOP_W, TOP_H = 1080, 1180
FPS = 30
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

RSS_FEEDS = [
    "https://vnexpress.net/rss/tin-moi-nhat.rss",
    "https://vnexpress.net/rss/so-hoa.rss",
    "https://vnexpress.net/rss/khoa-hoc.rss",
    "https://tuoitre.vn/rss/tin-moi-nhat.rss",
]

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
]

_RESOLVED_MODELS_CACHE: list[str] | None = None
BLOCKED_MODEL_KEYWORDS = ("image", "imagen", "veo", "audio", "tts", "embedding", "live", "aqa")


def _resolve_available_models(client: genai.Client) -> list[str]:
    global _RESOLVED_MODELS_CACHE
    if _RESOLVED_MODELS_CACHE is not None:
        return _RESOLVED_MODELS_CACHE

    found: list[str] = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            low = name.lower()
            methods = (
                getattr(m, "supported_actions", None)
                or getattr(m, "supported_generation_methods", None)
                or []
            )
            if not name or "gemini" not in low or any(k in low for k in BLOCKED_MODEL_KEYWORDS):
                continue
            if methods and "generateContent" not in methods and "generate_content" not in methods:
                continue
            if name not in found:
                found.append(name)
    except Exception as e:
        print(f" -> Không liệt kê được danh sách model ({e}), dùng danh sách dự phòng.")

    ordered: list[str] = []
    for pref in PREFERRED_MODELS:
        if pref in found and pref not in ordered:
            ordered.append(pref)
    for name in found:
        if "flash" in name.lower() and name not in ordered:
            ordered.append(name)
    for name in found:
        if name not in ordered:
            ordered.append(name)

    _RESOLVED_MODELS_CACHE = ordered if ordered else PREFERRED_MODELS
    return _RESOLVED_MODELS_CACHE


def _is_retryable_model_error(err_str: str) -> bool:
    low = err_str.lower()
    retry_tokens = ("404", "not_found", "not found", "not supported", "503", "unavailable", "high demand", "429", "resource_exhausted", "quota")
    return any(tok in low for tok in retry_tokens)


def _generate_with_fallback(client: genai.Client, prompt: str, config: types.GenerateContentConfig):
    candidates = _resolve_available_models(client)
    last_err = None
    for model_name in candidates:
        for attempt in range(2):
            try:
                res = client.models.generate_content(model=model_name, contents=prompt, config=config)
                return res, model_name
            except Exception as e:
                last_err = e
                err_str = str(e)
                if not _is_retryable_model_error(err_str):
                    raise
                if ("503" in err_str or "UNAVAILABLE" in err_str) and attempt == 0:
                    time.sleep(2)
                    continue
                print(f" -> Model {model_name} gặp lỗi/quá tải, thử model tiếp theo...")
                break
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


# ---------------------------------------------------------------------
# GIAO DIỆN 60GIAY (PILLOW)
# ---------------------------------------------------------------------
def get_vn_fonts():
    bold_font = os.path.join(OUT_DIR, "vn_font_bold.ttf")
    reg_font = os.path.join(OUT_DIR, "vn_font_reg.ttf")
    sources = [
        (bold_font, "[https://raw.githubusercontent.com/google/fonts/main/ofl/bevietnampro/BeVietnamPro-ExtraBold.ttf](https://raw.githubusercontent.com/google/fonts/main/ofl/bevietnampro/BeVietnamPro-ExtraBold.ttf)"),
        (reg_font, "[https://raw.githubusercontent.com/google/fonts/main/ofl/bevietnampro/BeVietnamPro-SemiBold.ttf](https://raw.githubusercontent.com/google/fonts/main/ofl/bevietnampro/BeVietnamPro-SemiBold.ttf)"),
    ]
    for target, u in sources:
        if not (os.path.exists(target) and os.path.getsize(target) > 20000):
            try:
                r = requests.get(u, headers={"User-Agent": UA}, timeout=20)
                if r.status_code == 200 and len(r.content) > 20000:
                    with open(target, "wb") as f:
                        f.write(r.content)
            except Exception:
                pass
    b_out = bold_font if os.path.exists(bold_font) else None
    r_out = reg_font if os.path.exists(reg_font) else b_out
    return b_out, r_out


def build_center_logo(font_bold_path, size=206):
    logo_cands = ["logo.png", "logo.jpg", "logo.jpeg", "avatar.png", "avatar.jpg"]
    chosen = next((c for c in logo_cands if os.path.exists(c) and os.path.getsize(c) > 3000), None)

    canvas = Image.new("RGBA", (size + 44, size + 44), (0, 0, 0, 0))
    cx = cy = (size + 44) // 2
    rad = size // 2

    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx - rad - 10, cy - rad - 10, cx + rad + 10, cy + rad + 10], fill=(239, 68, 68, 175))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=10))
    canvas = Image.alpha_composite(canvas, glow)

    if chosen:
        with Image.open(chosen) as raw:
            im = ImageOps.fit(raw.convert("RGBA"), (size, size), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
        im.putalpha(mask)
        ring = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse([cx - rad - 4, cy - rad - 4, cx + rad + 4, cy + rad + 4], fill=(255, 255, 255, 235))
        canvas = Image.alpha_composite(canvas, ring)
        canvas.paste(im, (cx - rad, cy - rad), im)
        return canvas

    badge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    bd.ellipse([0, 0, size - 1, size - 1], fill=(136, 14, 32, 255), outline=(255, 255, 255, 245), width=6)
    f_top = ImageFont.truetype(font_bold_path, 33) if font_bold_path else ImageFont.load_default()
    f_bot = ImageFont.truetype(font_bold_path, 52) if font_bold_path else ImageFont.load_default()
    b1 = bd.textbbox((0, 0), "TIN TỨC", font=f_top)
    bd.text(((size - (b1[2] - b1[0])) // 2, 46), "TIN TỨC", font=f_top, fill=(255, 255, 255, 255))
    b2 = bd.textbbox((0, 0), "24H", font=f_bot)
    bd.text(((size - (b2[2] - b2[0])) // 2, 86), "24H", font=f_bot, fill=(255, 224, 102, 255))
    canvas.paste(badge, (cx - rad, cy - rad), badge)
    return canvas


def create_master_template(source_label: str, font_bold_path):
    tpl = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tpl)

    for y in range(0, 340):
        a = int(140 * (1.0 - y / 340.0))
        draw.line([(0, y), (FULL_W, y)], fill=(8, 4, 6, a))

    for y in range(750, FULL_H):
        if y < 1060:
            t = (y - 750) / 310.0
            smooth = t * t * (3 - 2 * t)
            alpha = int(252 * smooth)
            r, g, b = 104, 12, 24
        else:
            t = (y - 1060) / float(FULL_H - 1060)
            alpha = 255
            r = int(104 * (1.0 - 0.78 * t))
            g = int(12 * (1.0 - 0.82 * t))
            b = int(24 * (1.0 - 0.78 * t))
        draw.line([(0, y), (FULL_W, y)], fill=(r, g, b, alpha))

    globe = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(globe)
    gx, gy = 340, 1520
    for rad, w, al in [(360, 4, 34), (310, 2, 28), (255, 8, 22), (195, 2, 30), (135, 3, 24)]:
        gd.ellipse([gx - rad, gy - rad, gx + rad, gy + rad], outline=(255, 130, 145, al), width=w)
    gd.ellipse([gx - 170, gy - 310, gx + 170, gy + 310], outline=(255, 150, 160, 24), width=2)
    gd.ellipse([gx - 310, gy - 140, gx + 310, gy + 140], outline=(255, 150, 160, 24), width=2)
    globe = globe.filter(ImageFilter.GaussianBlur(radius=1.2))
    tpl = Image.alpha_composite(tpl, globe)
    draw = ImageDraw.Draw(tpl)

    f_src = ImageFont.truetype(font_bold_path, 27) if font_bold_path else ImageFont.load_default()
    src_lines = f"THEO: {source_label}\nẢNH: MINH HỌA"
    draw.multiline_text((44, 182), src_lines, font=f_src, fill=(0, 0, 0, 190), spacing=6)
    draw.multiline_text((42, 180), src_lines, font=f_src, fill=(255, 255, 255, 235), spacing=6)

    logo_img = build_center_logo(font_bold_path, size=206)
    tpl.paste(logo_img, ((FULL_W - logo_img.width) // 2, 985 - logo_img.height // 2), logo_img)

    date_txt = f"NGÀY ĐĂNG: {datetime.datetime.now().strftime('%d/%m/%Y')}"
    f_date = ImageFont.truetype(font_bold_path, 28) if font_bold_path else ImageFont.load_default()
    db = draw.textbbox((0, 0), date_txt, font=f_date)
    bx, by, bh, bw, skew = 44, 1118, 48, (db[2] - db[0]) + 46, 14
    draw.polygon(
        [(bx + skew, by), (bx + bw + skew, by), (bx + bw, by + bh), (bx, by + bh)],
        fill=(185, 58, 72, 230),
        outline=(255, 180, 190, 120),
    )
    draw.text((bx + 24, by + 9), date_txt, font=f_date, fill=(255, 255, 255, 255))
    return tpl


def wrap_text_px(draw, text, font, max_w, max_lines=3):
    words = text.split()
    lines, cur = [], ""
    for w in words:
        cand = f"{cur} {w}".strip()
        bbox = draw.textbbox((0, 0), cand, font=font)
        if bbox[2] - bbox[0] <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines - 1:
                break
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def render_scene_overlay(master_tpl, headline: str, narration: str, font_bold, font_reg, out_png: str):
    img = master_tpl.copy()
    draw = ImageDraw.Draw(img)
    f_head = ImageFont.truetype(font_bold, 50) if font_bold else ImageFont.load_default()
    f_sub = ImageFont.truetype(font_reg, 38) if font_reg else ImageFont.load_default()

    LEFT_X, MAX_W = 44, 875
    head_lines = wrap_text_px(draw, headline.upper(), f_head, max_w=MAX_W, max_lines=3)
    hy = 1182
    for line in head_lines:
        draw.text((LEFT_X + 2, hy + 3), line, font=f_head, fill=(0, 0, 0, 210))
        draw.text((LEFT_X, hy), line, font=f_head, fill=(255, 255, 255, 255))
        hy += 64

    if narration:
        sub_lines = wrap_text_px(draw, narration, f_sub, max_w=MAX_W - 44, max_lines=3)
        box_y1 = max(1400, hy + 24)
        box_y2 = box_y1 + 32 + len(sub_lines) * 50
        max_line_w = max((draw.textbbox((0, 0), ln, font=f_sub)[2] - draw.textbbox((0, 0), ln, font=f_sub)[0]) for ln in sub_lines)
        box_x2 = min(LEFT_X + MAX_W, max(LEFT_X + 420, LEFT_X + max_line_w + 48))

        draw.rounded_rectangle(
            [LEFT_X, box_y1, box_x2, box_y2],
            radius=18,
            fill=(22, 6, 10, 180),
            outline=(255, 160, 170, 60),
            width=2,
        )
        sy = box_y1 + 15
        for ln in sub_lines:
            draw.text((LEFT_X + 24, sy + 2), ln, font=f_sub, fill=(0, 0, 0, 190))
            draw.text((LEFT_X + 22, sy), ln, font=f_sub, fill=(255, 255, 255, 250))
            sy += 50

    img.save(out_png, "PNG")


# ---------------------------------------------------------------------
# NHÂN VIÊN 1: NGHIÊN CỨU (RESEARCHER)
# ---------------------------------------------------------------------
def agent_researcher() -> list[dict]:
    print("[1/5] Nhân viên Nghiên cứu: Đang quét tin tức & xu hướng...")
    items = []
    for url in RSS_FEEDS:
        feed = feedparser.parse(url)
        source_name = "TUỔI TRẺ" if "tuoitre.vn" in url else "VNEXPRESS"
        for entry in feed.entries[:8]:
            title = getattr(entry, "title", "").strip()
            raw_sum = getattr(entry, "summary", "").strip()
            link = getattr(entry, "link", "").strip()
            m_img = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', raw_sum)
            rss_img = html.unescape(m_img.group(1)) if m_img else ""
            clean_sum = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))).strip()
            if title:
                items.append({
                    "title": title,
                    "summary": clean_sum[:400],
                    "link": link,
                    "rss_img": rss_img,
                    "source": source_name,
                })
    random.shuffle(items)
    print(f" -> Đã thu thập {len(items)} chủ đề tiềm năng.")
    return items[:20]


def scrape_article_images(article_url: str, rss_img: str) -> list[str]:
    imgs = []
    bad_kw = ("logo", "icon", "avatar", "banner", "ads", "sprite", "100x", "180x", "default", "noimage")
    if article_url:
        try:
            r = requests.get(article_url, headers={"User-Agent": UA}, timeout=15)
            if r.status_code == 200:
                m_og = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.I)
                if m_og:
                    u = html.unescape(m_og.group(1))
                    if not any(b in u.lower() for b in bad_kw):
                        imgs.append(u)
                for u in re.findall(r'(?:data-src|src)=["\'](https://[^"\']+?\.(?:jpg|jpeg|png|webp)(?:\?[^"\']*)?)["\']', r.text, re.I):
                    u = html.unescape(u)
                    if not any(b in u.lower() for b in bad_kw) and u not in imgs:
                        imgs.append(u)
        except Exception:
            pass
    if rss_img and rss_img not in imgs:
        imgs.append(rss_img)
    return imgs[:8]


# ---------------------------------------------------------------------
# NHÂN VIÊN 2: TRƯỞNG PHÒNG (EDITOR-IN-CHIEF / PLANNER)
# ---------------------------------------------------------------------
def load_history() -> list[str]:
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history: list[str]):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-200:], f, ensure_ascii=False, indent=2)


def agent_manager(client: genai.Client, candidates: list[dict], history: list[str]) -> dict:
    print("[2/5] Nhân viên Trưởng phòng: Đang lọc trùng & duyệt đề tài...")
    slim_candidates = [{"idx": i, "title": c["title"], "summary": c["summary"]} for i, c in enumerate(candidates)]
    prompt = f"""
Bạn là Trưởng phòng nội dung kênh YouTube Shorts.
Dưới đây là danh sách tin tức mới:
{json.dumps(slim_candidates, ensure_ascii=False)}

Danh sách các chủ đề ĐÃ LÀM (tuyệt đối không chọn trùng ý):
{json.dumps(history[-50:], ensure_ascii=False)}

Hãy chọn 1 chủ đề hấp dẫn nhất cho người xem Việt Nam.
Trả về JSON đúng cấu trúc:
{{
  "selected_idx": 0,
  "topic_key": "từ khóa ngắn gọn đại diện chủ đề",
  "selected_title": "Tiêu đề gốc đã chọn",
  "angle": "Góc khai thác cuốn hút trong 45-55 giây"
}}
"""
    res, used_model = _generate_with_fallback(
        client=client,
        prompt=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.5),
    )
    plan = _parse_json_response(res.text)
    idx = int(plan.get("selected_idx", 0))
    chosen = candidates[idx] if 0 <= idx < len(candidates) else candidates[0]
    plan["link"] = chosen.get("link", "")
    plan["rss_img"] = chosen.get("rss_img", "")
    plan["source"] = chosen.get("source", "VNEXPRESS")
    print(f" -> Trưởng phòng duyệt ({used_model}): {plan['selected_title']}")
    return plan


# ---------------------------------------------------------------------
# NHÂN VIÊN 3: BIÊN KỊCH (SCRIPTWRITER)
# ---------------------------------------------------------------------
def agent_scriptwriter(client: genai.Client, plan: dict) -> dict:
    print("[3/5] Nhân viên Biên kịch: Đang viết lời thoại & chia cảnh...")
    prompt = f"""
Bạn là Biên kịch YouTube Shorts tin tức triệu view (phong cách kênh 60giay).
Chủ đề: {plan['selected_title']}
Góc khai thác: {plan['angle']}

Hãy viết kịch bản video dọc 45-55 giây, chia thành 5 phân cảnh (mỗi cảnh 1-2 câu tiếng Việt có dấu tự nhiên, súc tích).
Trả về JSON đúng cấu trúc:
{{
  "headline": "TIÊU ĐỀ TIN TỨC IN HOA SÚC TÍCH 7-12 TỪ HIỂN THỊ TRÊN VIDEO",
  "youtube_title": "Tiêu đề YouTube Shorts giật tít dưới 75 ký tự #Shorts",
  "youtube_description": "Mô tả ngắn gọn 2-3 dòng kèm #shorts #tintuc #tintuc24h #tinnong",
  "tags": ["tin tuc", "tin tuc 24h", "thoi su", "shorts", "xu huong"],
  "scenes": [
    {{
      "narration": "Lời đọc tiếng Việt tự nhiên cho cảnh này",
      "pexels_query": "2-3 English keywords for stock vertical video search"
    }}
  ]
}}
"""
    res, used_model = _generate_with_fallback(
        client=client,
        prompt=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.7),
    )
    script = _parse_json_response(res.text)
    print(f" -> Đã viết xong {len(script['scenes'])} phân cảnh (dùng {used_model}).")
    return script


# ---------------------------------------------------------------------
# NHÂN VIÊN 4: BIÊN TẬP (TTS + MEDIA + GIAO DIỆN 60GIAY + FFMPEG)
# ---------------------------------------------------------------------
async def generate_tts(text: str, out_mp3: str):
    communicate = edge_tts.Communicate(text, voice="vi-VN-HoaiMyNeural", rate="+10%", pitch="+2Hz")
    await communicate.save(out_mp3)


def get_audio_duration(path: str) -> float:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path]
    return float(subprocess.check_output(cmd).decode().strip())


def download_pexels_video(query: str, out_mp4: str) -> bool:
    if not PEXELS_API_KEY:
        return False
    try:
        headers = {"Authorization": PEXELS_API_KEY}
        url = f"[https://api.pexels.com/videos/search?query=](https://api.pexels.com/videos/search?query=){urllib.parse.quote(query)}&orientation=portrait&per_page=5"
        r = requests.get(url, headers=headers, timeout=20)
        if r.status_code != 200:
            print(f"   [!] Pexels trả mã {r.status_code} cho từ khóa '{query}'")
            return False
        videos = r.json().get("videos", [])
        if not videos:
            return False
        vid = random.choice(videos)
        files = sorted(vid.get("video_files", []), key=lambda x: x.get("width", 0))
        chosen = next((f for f in files if f.get("width", 0) >= 720), files[-1] if files else None)
        if not chosen:
            return False
        vdata = requests.get(chosen["link"], timeout=40).content
        if len(vdata) < 100_000:
            return False
        with open(out_mp4, "wb") as f:
            f.write(vdata)
        return True
    except Exception as e:
        print(f"   [!] Lỗi tải Pexels ({e})")
        return False


def build_fallback_image_clip(query: str, article_imgs: list[str], idx: int, dur: float, out_mp4: str) -> bool:
    """Dự phòng khi không có Pexels: lấy ảnh thật từ bài báo gốc hoặc ảnh AI Pollinations rồi tạo chuyển động zoom."""
    img_path = os.path.join(OUT_DIR, f"fallback_img_{idx}.jpg")
    got_img = False

    # 1. Ưu tiên ảnh thật từ bài báo gốc
    if article_imgs:
        u = article_imgs[idx % len(article_imgs)]
        try:
            r = requests.get(u, headers={"User-Agent": UA, "Referer": "[https://vnexpress.net/](https://vnexpress.net/)"}, timeout=15)
            if r.status_code == 200 and len(r.content) > 15000:
                with open(img_path, "wb") as f:
                    f.write(r.content)
                with Image.open(img_path) as im:
                    if im.size[0] >= 350 and im.size[1] >= 220:
                        im.convert("RGB").save(img_path, "JPEG", quality=92)
                        got_img = True
        except Exception:
            pass

    # 2. Nếu bài báo không có ảnh thì gọi ảnh AI Pollinations
    if not got_img:
        p_en = urllib.parse.quote(f"{query}, realistic news photography in Vietnam, sharp focus, no text", safe="")
        ai_url = f"[https://image.pollinations.ai/prompt/](https://image.pollinations.ai/prompt/){p_en}?width=1024&height=1024&seed={random.randint(100,9999)}&nologo=true"
        try:
            r = requests.get(ai_url, headers={"User-Agent": UA}, timeout=35)
            if r.status_code == 200 and len(r.content) > 20000:
                with open(img_path, "wb") as f:
                    f.write(r.content)
                got_img = True
        except Exception:
            pass

    if not got_img:
        return False

    frames = max(30, int(dur * FPS) + 5)
    zp = f"zoompan=z='1+0.10*on/{frames}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={TOP_W}x{TOP_H}:fps={FPS}"
    cmd = [
        "ffmpeg", "-y", "-i", img_path,
        "-vf", f"scale=1280:1400:force_original_aspect_ratio=increase,crop=1280:1400,{zp},setsar=1,format=yuv420p",
        "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", out_mp4,
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return res.returncode == 0 and os.path.exists(out_mp4)


def make_color_clip(duration: float, out_mp4: str):
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"color=c=0x2a060c:s={TOP_W}x{TOP_H}:d={duration:.2f}:r={FPS}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", out_mp4,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def agent_editor(script: dict, plan: dict) -> str:
    print("[4/5] Nhân viên Biên tập: Đang thu âm TTS, tải cảnh & dựng giao diện 60giay...")
    font_bold, font_reg = get_vn_fonts()
    master_tpl = create_master_template(plan.get("source", "VNEXPRESS"), font_bold)
    headline = script.get("headline") or plan["selected_title"]
    article_imgs = scrape_article_images(plan.get("link", ""), plan.get("rss_img", ""))

    scene_clips = []
    for idx, sc in enumerate(script["scenes"]):
        mp3_path = os.path.join(OUT_DIR, f"voice_{idx}.mp3")
        raw_mp4 = os.path.join(OUT_DIR, f"raw_{idx}.mp4")
        ov_png = os.path.join(OUT_DIR, f"ov_{idx}.png")
        norm_mp4 = os.path.join(OUT_DIR, f"scene_{idx}.mp4")

        asyncio.run(generate_tts(sc["narration"], mp3_path))
        dur = get_audio_duration(mp3_path) + 0.25

        # Vẽ lớp giao diện 60giay (logo tròn + ngày đăng + tiêu đề + phụ đề cảnh này)
        render_scene_overlay(master_tpl, headline, sc["narration"], font_bold, font_reg, ov_png)

        # Lấy video Pexels -> nếu lỗi tự lấy ảnh báo gốc / ảnh AI
        ok = download_pexels_video(sc["pexels_query"], raw_mp4)
        if not ok:
            ok = build_fallback_image_clip(sc["pexels_query"], article_imgs, idx, dur, raw_mp4)
        if not ok:
            make_color_clip(dur, raw_mp4)

        # Ghép video nửa trên + đặt trên nền 1080x1920 + đè khung giao diện + kích âm lượng giọng đọc
        fc = (
            f"[0:v]scale={TOP_W}:{TOP_H}:force_original_aspect_ratio=increase,"
            f"crop={TOP_W}:{TOP_H},fps={FPS},setsar=1,pad={FULL_W}:{FULL_H}:0:0:color=#140205[bg];"
            f"[bg][1:v]overlay=0:0:format=auto,format=yuv420p[vout];"
            f"[2:a]loudnorm=I=-12:TP=-1.0:LRA=6,volume=1.35,alimiter=limit=0.95[aout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", raw_mp4,
            "-i", ov_png,
            "-i", mp3_path,
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{dur:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-pix_fmt", "yuv420p", norm_mp4,
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        scene_clips.append(norm_mp4)

    concat_txt = os.path.join(OUT_DIR, "concat.txt")
    with open(concat_txt, "w", encoding="utf-8") as f:
        for clip in scene_clips:
            f.write(f"file '{os.path.abspath(clip)}'\n")

    final_mp4 = os.path.join(OUT_DIR, "final_short.mp4")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", final_mp4],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f" -> Đã xuất video hoàn chỉnh giao diện 60giay: {final_mp4}")
    return final_mp4


# ---------------------------------------------------------------------
# NHÂN VIÊN 5: CẮM KÊNH (YOUTUBE DATA API PUBLISHER)
# ---------------------------------------------------------------------
def agent_publisher(video_path: str, script: dict):
    print("[5/5] Nhân viên Cắm kênh: Đang tải video lên YouTube...")

    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        print(" -> Chưa cấu hình YouTube OAuth Secrets.")
        print(" -> Video đã lưu ở output/final_short.mp4")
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
            "categoryId": "22",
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

    print(f" -> ĐĂNG THÀNH CÔNG! Video ID: {response.get('id')}")
    print(f" -> Link video: [https://www.youtube.com/watch?v=](https://www.youtube.com/watch?v=){response.get('id')}")


def main():
    if not GEMINI_API_KEY:
        raise RuntimeError("Thiếu GEMINI_API_KEY!")
    client = genai.Client(api_key=GEMINI_API_KEY)
    history = load_history()

    candidates = agent_researcher()
    plan = agent_manager(client, candidates, history)
    script = agent_scriptwriter(client, plan)
    video_path = agent_editor(script, plan)
    agent_publisher(video_path, script)

    history.append(plan["topic_key"])
    save_history(history)
    print("=== HOÀN TẤT CA LÀM VIỆC CỦA VĂN PHÒNG AI ===")


if __name__ == "__main__":
    main()
