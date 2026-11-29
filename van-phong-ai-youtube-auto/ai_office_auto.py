import asyncio
import base64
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

# ================= CẤU HÌNH HOẠT HÌNH KỂ CHUYỆN 3 PHÚT =================
STORY_THEMES = [
    "Lão già keo kiệt và bài học nhớ đời ở làng quê",
    "Ông hàng xóm hay soi mói gặp cao thủ trị tật xấu",
    "Chàng trai thích sĩ diện đi ăn cỗ làng và cái kết",
    "Bà chủ tiệm tạp hóa tính toán từng đồng gặp khách lầy",
    "Hai ông bạn thân thi nhau khoe của và màn bẽ mặt",
    "Cậu thanh niên lười biếng thử làm giàu sau một đêm",
]

# Khóa phong cách vẽ giống hệt hoạt hình 2D người hạt đậu làng quê Việt Nam
STYLE_PROMPT = (
    "2D flat cartoon animation style, funny pill-shaped bean characters with thin black stick arms and legs, "
    "simple oval heads with exaggerated comedic facial expressions, Vietnamese rural village background with "
    "red brick gate, rice paddies, green trees, warm sunny daylight, clean cartoon outlines, vertical 9:16 frame, "
    "no text, no words, no letters, no watermark"
)

MAX_VIDEO_SECONDS = 178.0  # Tối đa 3 phút chuẩn YouTube Shorts
VOICE_NAME = "vi-VN-NamMinhNeural"  # Giọng nam tiếng Việt
GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-2.5-flash-lite",
]

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
SCENES_DIR = OUTPUT_DIR / "scenes"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
SCENES_DIR.mkdir(parents=True, exist_ok=True)

POSTED_FILE = BASE_DIR / "posted_topics.json"
SUBTITLE_FILE = OUTPUT_DIR / "subtitles.ass"
FINAL_VIDEO = OUTPUT_DIR / "final_short.mp4"


def load_posted_topics() -> list[str]:
    if not POSTED_FILE.exists():
        return []
    try:
        data = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_posted_topic(topic_id: str) -> None:
    posted = load_posted_topics()
    if topic_id not in posted:
        posted.append(topic_id)
    POSTED_FILE.write_text(
        json.dumps(posted, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def get_fallback_story(theme: str) -> dict:
    """Kịch bản dự phòng 12 cảnh (~2.5 - 3 phút) nếu Gemini API gặp sự cố."""
    return {
        "title": f"{theme[:55]} #shorts",
        "description": f"Câu chuyện hoạt hình hài hước: {theme}.\n#shorts #hoathinh #kechuyen #xuhuong2026",
        "tags": ["shorts", "hoathinh", "kechuyen", "haihuoc", "xuhuong2026", "viral"],
        "scenes": [
            {
                "text": "Ở cuối xóm nhỏ có một lão già nổi tiếng keo kiệt nhất vùng, đến hạt muối rơi xuống đất lão cũng nhặt lên cất.",
                "image_prompt": "grumpy old man pill character wearing green cap standing proudly in front of brick village gate",
            },
            {
                "text": "Mỗi lần có người đi ngang qua nhà, lão lại nheo mắt nhìn chằm chằm xem họ có dẫm lên ngọn cỏ nào không.",
                "image_prompt": "woman pill character walking past brick gate looking annoyed while grumpy old man glares at her",
            },
            {
                "text": "Hôm ấy trời nắng chang chang, có anh thanh niên đi giao hàng ghé xin lão một ca nước lã uống cho đỡ khát.",
                "image_prompt": "young delivery man pill character sweating under bright sun asking grumpy old man for water at gate",
            },
            {
                "text": "Lão già xua tay ngay lập tức, bảo nước giếng nhà lão phải bơm tốn điện nên muốn uống thì trả hai nghìn đồng.",
                "image_prompt": "grumpy old man pill character waving hand angrily holding up two fingers, delivery man shocked",
            },
            {
                "text": "Anh giao hàng nghe xong chỉ cười trừ rồi lặng lẽ quay đi, nhưng trong bụng đã nghĩ ra một kế hoạch cực hay.",
                "image_prompt": "delivery man pill character walking away with a clever smirk on rural village dirt road",
            },
            {
                "text": "Chiều hôm sau, cả xóm bỗng xôn xao vì thấy anh giao hàng dựng một cái bàn nhỏ ngay trước cổng nhà lão già.",
                "image_prompt": "crowds of funny pill villagers gathering around a small table in front of the old man brick gate",
            },
            {
                "text": "Trên bàn đặt một bình trà đá mát lạnh miễn phí, ai đi qua cũng được rót uống thoải mái không tốn một xu.",
                "image_prompt": "pill villagers happily drinking iced tea from a big jug on a table under a green tree",
            },
            {
                "text": "Lão già đứng trong sân ngó ra thấy bà con khen nức nở, mặt lão đỏ bừng lên vì vừa tức vừa tiếc.",
                "image_prompt": "old man pill character peeking over brick wall with red angry jealous face",
            },
            {
                "text": "Thấy trời quá nóng mà trà lại miễn phí, lão liền lén cầm cái ca to nhất nhà chạy ra định múc đầy mang về.",
                "image_prompt": "old man pill character sneaking out with a giant bucket smiling greedily toward the tea table",
            },
            {
                "text": "Nào ngờ vừa thò tay vào, anh giao hàng liền cười tươi bảo trà này miễn phí cho người biết chia sẻ, còn ai keo kiệt thì tính gấp mười.",
                "image_prompt": "delivery man pill character smiling and pointing at a funny sign while old man freezes in shock",
            },
            {
                "text": "Cả xóm nghe xong cười ồ lên, lão già ngại quá chỉ biết ôm cái ca trống rỗng chạy thẳng một mạch vào nhà đóng chặt cổng.",
                "image_prompt": "pill villagers laughing loudly while embarrassed old man runs back into his brick gate",
            },
            {
                "text": "Từ hôm đó trở đi, lão già bỏ hẳn tính keo kiệt và còn tự đặt một bình nước mát trước cửa cho bà con đi đường. Bạn thấy cái kết này có hả dạ không?",
                "image_prompt": "old man pill character smiling warmly offering water to happy villagers at the brick gate at sunset",
            },
        ],
    }


def generate_story_script() -> dict:
    """Dùng Gemini viết kịch bản hoạt hình kể chuyện 12 cảnh (~3 phút)."""
    theme = random.choice(STORY_THEMES)
    print(f"[1/5] Đang viết kịch bản hoạt hình 3 phút chủ đề: {theme}", flush=True)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=30000),
            )
            prompt = f"""
Bạn là biên kịch kênh YouTube Shorts hoạt hình kể chuyện hài đời sống Việt Nam (phong cách giống kênh @vinnobrain).
Hãy viết 1 câu chuyện hoàn chỉnh, có mở đầu thu hút, tình huống cao trào, cú twist hài hước và bài học ở cuối về chủ đề: "{theme}".

Yêu cầu bắt buộc:
- Trả về ĐÚNG 1 đối tượng JSON (không bọc markdown ```json).
- Gồm các trường:
  - "title": Tiêu đề YouTube Shorts tiếng Việt thật tò mò, dưới 65 ký tự, có kèm #shorts.
  - "description": Mô tả ngắn 2 dòng tiếng Việt kèm hashtag (#shorts #hoathinh #kechuyen #xuhuong2026).
  - "tags": Mảng 6 từ khóa tiếng Việt.
  - "scenes": Mảng gồm ĐÚNG 12 cảnh nối tiếp nhau. Tổng lời thoại của 12 cảnh khoảng 380 đến 440 từ tiếng Việt (để khi đọc hết khoảng 2 phút 30 giây đến 2 phút 55 giây).
  - Mỗi phần tử trong "scenes" gồm:
    - "text": Lời kể tiếng Việt tự nhiên, hài hước, khoảng 30-38 từ, không dùng emoji hay ký tự đặc biệt.
    - "image_prompt": Mô tả ngắn bằng tiếng Anh (15-25 từ) hành động và biểu cảm của các nhân vật hạt đậu (pill characters) trong cảnh đó ở làng quê Việt Nam.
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
                    if data.get("title") and isinstance(data.get("scenes"), list) and len(data["scenes"]) >= 8:
                        print(f"-> Đã viết xong kịch bản ({len(data['scenes'])} cảnh) bằng {model_name}", flush=True)
                        return data
                except Exception as exc:
                    print(f"-> Model '{model_name}' lỗi ({exc}), thử model tiếp...", flush=True)
        except Exception as exc:
            print(f"-> Gemini gặp sự cố ({exc}), dùng kịch bản dự phòng.", flush=True)

    print("-> Sử dụng kịch bản 12 cảnh dự phòng.", flush=True)
    return get_fallback_story(theme)


def _draw_procedural_cartoon_scene(dest: Path, idx: int) -> None:
    """
    Lớp dự phòng 3: Tự vẽ bối cảnh làng quê Việt Nam + 2 nhân vật hoạt hình hạt đậu
    bằng FFmpeg để luôn tạo được hình 1080x1920 sắc nét kể cả khi web vẽ AI bị chặn.
    """
    # Đổi biểu cảm/vị trí nhân vật nhẹ theo từng cảnh để khung hình sinh động
    char1_x = 290 + ((idx * 17) % 60)
    char2_x = 520 - ((idx * 13) % 50)
    sky_color = "0x87CEEB" if idx % 3 != 0 else "0x98D8F0"

    vf = (
        # Nền trời + ruộng lúa xanh + sân gạch đỏ
        f"drawbox=x=0:y=0:w=1080:h=980:color={sky_color}:t=fill,"
        "drawbox=x=0:y=980:w=1080:h=340:color=0x5D9C49:t=fill,"
        "drawbox=x=0:y=1320:w=1080:h=600:color=0xB85D43:t=fill,"
        # Bụi cây làng quê
        "drawbox=x=60:y=680:w=220:h=300:color=0x3E7B27:t=fill,"
        "drawbox=x=800:y=650:w=240:h=330:color=0x3E7B27:t=fill,"
        # Hai trụ cổng gạch đỏ ở hai bên giống ảnh mẫu
        "drawbox=x=40:y=780:w=120:h=620:color=0x9E3B24:t=fill,"
        "drawbox=x=920:y=780:w=120:h=620:color=0x9E3B24:t=fill,"
        "drawbox=x=25:y=730:w=150:h=55:color=0x7A2815:t=fill,"
        "drawbox=x=905:y=730:w=150:h=55:color=0x7A2815:t=fill,"
        # Nhân vật 1 (người hạt đậu áo vàng)
        f"drawbox=x={char1_x}:y=930:w=135:h=260:color=0xF6C945:t=fill,"
        f"drawbox=x={char1_x+15}:y=830:w=105:h=115:color=0xFFE0BD:t=fill,"
        f"drawbox=x={char1_x+15}:y=815:w=105:h=35:color=0x2B2B2B:t=fill,"
        f"drawbox=x={char1_x+35}:y=875:w=16:h=16:color=0x111111:t=fill,"
        f"drawbox=x={char1_x+75}:y=875:w=16:h=16:color=0x111111:t=fill,"
        f"drawbox=x={char1_x+45}:y=910:w=36:h=10:color=0x111111:t=fill,"
        f"drawbox=x={char1_x+40}:y=1190:w=12:h=150:color=0x222222:t=fill,"
        f"drawbox=x={char1_x+82}:y=1190:w=12:h=150:color=0x222222:t=fill,"
        # Nhân vật 2 (lão già hạt đậu mũ xanh lá)
        f"drawbox=x={char2_x}:y=900:w=150:h=290:color=0x7A6855:t=fill,"
        f"drawbox=x={char2_x+20}:y=795:w=110:h=120:color=0xF5CFA0:t=fill,"
        f"drawbox=x={char2_x+15}:y=765:w=120:h=42:color=0x3B7A3E:t=fill,"
        f"drawbox=x={char2_x+42}:y=845:w=18:h=16:color=0x111111:t=fill,"
        f"drawbox=x={char2_x+85}:y=845:w=18:h=16:color=0x111111:t=fill,"
        f"drawbox=x={char2_x+52}:y=882:w=42:h=10:color=0x111111:t=fill,"
        f"drawbox=x={char2_x+45}:y=1190:w=12:h=165:color=0x222222:t=fill,"
        f"drawbox=x={char2_x+92}:y=1190:w=12:h=165:color=0x222222:t=fill"
    )

    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", "color=c=0x87CEEB:s=1080x1920:d=1",
        "-vf", vf,
        "-frames:v", "1",
        str(dest),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def _try_gemini_imagen(scene_prompt: str, dest: Path) -> bool:
    """Lớp dự phòng 2: Dùng Gemini Imagen API vẽ ảnh nếu Pollinations bị chặn."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return False
    try:
        client = genai.Client(api_key=api_key)
        res = client.models.generate_images(
            model="imagen-3.0-generate-002",
            prompt=f"{STYLE_PROMPT}, {scene_prompt}",
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio="9:16",
                output_mime_type="image/jpeg",
            ),
        )
        if res.generated_images:
            dest.write_bytes(res.generated_images[0].image.image_bytes)
            return True
    except Exception:
        return False
    return False


def download_scene_image(scene_prompt: str, dest: Path, seed: int, idx: int) -> None:
    """Vẽ ảnh hoạt hình 9:16 với 3 lớp dự phòng để không bao giờ bị lỗi dừng giữa chừng."""
    full_prompt = f"{STYLE_PROMPT}, {scene_prompt}"
    encoded = urllib.parse.quote(full_prompt)
    urls = [
        f"https://image.pollinations.ai/prompt/{encoded}?width=720&height=1280&seed={seed}&nologo=true",
        f"https://pollinations.ai/p/{encoded}?width=720&height=1280&seed={seed}&nologo=true",
    ]
    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                img_bytes = resp.read()
            if len(img_bytes) > 15_000 and img_bytes[:4] != b"<htm" and img_bytes[:5] != b"<!DOC":
                dest.write_bytes(img_bytes)
                return
        except Exception:
            time.sleep(1)

    if _try_gemini_imagen(scene_prompt, dest):
        print(f"   -> Cảnh {idx}: Đã vẽ bằng Gemini Imagen.", flush=True)
        return

    print(f"   -> Cảnh {idx}: Dịch vụ ảnh online tạm bận, dùng cảnh hoạt hình dựng sẵn.", flush=True)
    _draw_procedural_cartoon_scene(dest, idx)


async def _edge_tts_once(text: str, voice: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text, voice, rate="+6%")
    await communicate.save(str(out_path))


def _google_tts_fallback(text: str, out_path: Path) -> None:
    """Giọng đọc tiếng Việt dự phòng qua Google TTS (không cần cài thêm thư viện)."""
    words = text.split()
    chunks = []
    cur = ""
    for w in words:
        if len(cur) + len(w) + 1 <= 160:
            cur = f"{cur} {w}".strip()
        else:
            if cur:
                chunks.append(cur)
            cur = w
    if cur:
        chunks.append(cur)

    audio_data = bytearray()
    for chunk in chunks:
        q = urllib.parse.quote(chunk)
        url = f"https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=vi&q={q}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            audio_data.extend(resp.read())
        time.sleep(0.3)

    if len(audio_data) < 1000:
        raise RuntimeError("Google TTS dự phòng không trả về âm thanh.")
    out_path.write_bytes(bytes(audio_data))


def create_scene_voice(text: str, out_path: Path) -> None:
    """Thử Edge-TTS trước, nếu bị chặn thì tự động chuyển sang Google TTS dự phòng."""
    clean_text = " ".join(text.strip().split())
    for voice in (VOICE_NAME, "vi-VN-HoaiMyNeural"):
        try:
            asyncio.run(_edge_tts_once(clean_text, voice, out_path))
            if out_path.exists() and out_path.stat().st_size > 1000:
                return
        except Exception as exc:
            print(f"   (Edge-TTS {voice} lỗi: {exc}, thử phương án khác...)", flush=True)
            time.sleep(1.5)

    print("   -> Chuyển sang giọng đọc Google tiếng Việt dự phòng...", flush=True)
    _google_tts_fallback(clean_text, out_path)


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


def format_ass_time(seconds: float) -> str:
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hrs}:{mins:02d}:{secs:05.2f}"


def split_subtitle_chunks(text: str, max_words: int = 7) -> list[str]:
    """Chia lời thoại thành từng dòng ngắn 6-7 từ để hiện phụ đề to rõ giữa màn hình."""
    words = text.strip().split()
    if not words:
        return []
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)]


def build_scenes_and_subtitles(story: dict) -> tuple[list[dict], float]:
    """Tạo giọng đọc + vẽ ảnh từng cảnh + xuất file phụ đề chữ trắng viền đen."""
    print("[2/5] Đang tạo giọng đọc & vẽ ảnh hoạt hình từng cảnh...", flush=True)
    for old_file in SCENES_DIR.glob("*"):
        old_file.unlink()

    scenes_data = []
    ass_lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,DejaVu Sans,64,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,420,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    current_time = 0.0
    base_seed = random.randint(1000, 99999)

    for idx, scene in enumerate(story["scenes"], start=1):
        text = scene["text"].strip()
        img_prompt = scene.get("image_prompt", "funny pill characters talking in Vietnamese village")

        audio_path = SCENES_DIR / f"scene_{idx:02d}.mp3"
        img_path = SCENES_DIR / f"scene_{idx:02d}.jpg"

        print(f"-> Cảnh {idx}/{len(story['scenes'])}: Đang tạo giọng & vẽ hình...", flush=True)
        create_scene_voice(text, audio_path)
        dur = get_media_duration(audio_path)

        if current_time + dur > MAX_VIDEO_SECONDS:
            print(f"-> Đã đạt giới hạn {MAX_VIDEO_SECONDS:.0f}s, dừng thêm cảnh.", flush=True)
            break

        download_scene_image(img_prompt, img_path, seed=base_seed + idx, idx=idx)

        chunks = split_subtitle_chunks(text, max_words=7)
        total_words = max(len(text.split()), 1)
        sub_cursor = current_time
        for chunk in chunks:
            chunk_dur = dur * (len(chunk.split()) / total_words)
            start_str = format_ass_time(sub_cursor)
            end_str = format_ass_time(sub_cursor + chunk_dur)
            safe_chunk = chunk.replace("\n", " ").replace("{", "").replace("}", "")
            ass_lines.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{safe_chunk}")
            sub_cursor += chunk_dur

        scenes_data.append({
            "idx": idx,
            "img": img_path,
            "audio": audio_path,
            "duration": dur,
        })
        current_time += dur
        time.sleep(0.5)

    SUBTITLE_FILE.write_text("\n".join(ass_lines) + "\n", encoding="utf-8")
    print(f"-> Hoàn tất {len(scenes_data)} cảnh, tổng thời lượng: {current_time:.1f}s", flush=True)
    return scenes_data, current_time


def render_final_video(scenes_data: list[dict]) -> None:
    """Dựng từng cảnh có hiệu ứng zoom mượt, ghép lại và đóng phụ đề."""
    print("[3/5] Đang tạo chuyển động zoom cho từng cảnh...", flush=True)
    clip_paths = []

    for item in scenes_data:
        clip_path = SCENES_DIR / f"clip_{item['idx']:02d}.mp4"
        dur = item["duration"]
        frames = max(int(dur * 25), 25)

        if item["idx"] % 2 == 1:
            zoom_expr = "min(zoom+0.0006,1.12)"
        else:
            zoom_expr = "if(eq(on,1),1.10,max(zoom-0.0005,1.0))"

        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,"
            f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=25,"
            f"format=yuv420p"
        )

        cmd = [
            "ffmpeg", "-y",
            "-loop", "1",
            "-i", str(item["img"]),
            "-i", str(item["audio"]),
            "-vf", vf,
            "-t", f"{dur:.3f}",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            str(clip_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not clip_path.exists():
            raise RuntimeError(f"Lỗi dựng cảnh {item['idx']}:\n{res.stderr}")
        clip_paths.append(clip_path)

    print("[4/5] Đang ghép toàn bộ cảnh & đóng phụ đề chữ trắng viền đen...", flush=True)
    concat_file = SCENES_DIR / "concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in clip_paths) + "\n",
        encoding="utf-8",
    )

    merged_raw = OUTPUT_DIR / "merged_no_sub.mp4"
    cmd_concat = [
        "ffmpeg", "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_file),
        "-c", "copy",
        str(merged_raw),
    ]
    res_c = subprocess.run(cmd_concat, capture_output=True, text=True, check=False)
    if res_c.returncode != 0 or not merged_raw.exists():
        raise RuntimeError(f"Lỗi ghép cảnh:\n{res_c.stderr}")

    if FINAL_VIDEO.exists():
        FINAL_VIDEO.unlink()

    sub_escaped = str(SUBTITLE_FILE.resolve()).replace("\\", "/").replace(":", "\\:")
    cmd_sub = [
        "ffmpeg", "-y",
        "-i", str(merged_raw),
        "-vf", f"ass='{sub_escaped}'",
        "-c:v", "libx264",
        "-preset", "fast",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        str(FINAL_VIDEO),
    ]
    res_s = subprocess.run(cmd_sub, capture_output=True, text=True, check=False)
    if res_s.returncode != 0 or not FINAL_VIDEO.exists():
        raise RuntimeError(f"Lỗi đóng phụ đề:\n{res_s.stderr}")

    print(f"-> Đã xuất video hoàn chỉnh: {FINAL_VIDEO}", flush=True)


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


def upload_to_youtube(story: dict) -> str:
    print("[5/5] Đang đăng video hoạt hình lên YouTube Shorts...", flush=True)
    youtube = get_youtube_service()

    body = {
        "snippet": {
            "title": story["title"][:100],
            "description": story["description"],
            "tags": story.get("tags", ["shorts", "hoathinh", "kechuyen"]),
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
    story = generate_story_script()
    scenes_data, _ = build_scenes_and_subtitles(story)
    render_final_video(scenes_data)
    upload_to_youtube(story)
    save_posted_topic(story["title"])
    print("HOÀN TẤT TOÀN BỘ QUY TRÌNH!", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[LỖI] {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
