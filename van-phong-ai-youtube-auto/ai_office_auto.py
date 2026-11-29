def sanitize_title(raw_title, fallback_title="Video Xu Huong 5 Phut"):
    cleaned = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(raw_title or ""))
    cleaned = cleaned.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = re.sub(r"\s+", " ", str(fallback_title or "Video Xu Huong 5 Phut")).strip()
    return cleaned[:95]


def generate_metadata_with_gemini(original_title):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    safe_orig = sanitize_title(original_title, "Video Xu Huong")
    fallback = {
        "title": sanitize_title(f"{safe_orig[:75]} | Ban Cat 5 Phut"),
        "description": f"Tong hop dien bien hap dan nhat trong 5 phut tu video: {safe_orig}\n\n#trending #xuhuong #videohay",
        "tags": ["trending", "xu huong", "video hot", "giai tri"],
        "intro_hook": "Chao mung cac ban quay tro lai! Day la nhung dien bien hap dan va kich tinh nhat trong 5 phut cua video dang gay bao hom nay. Cung xem ngay nhe!",
    }
    if not api_key:
        return fallback

    prompt = (
        f'Dựa trên tiêu đề video YouTube đang xu hướng: "{safe_orig}". '
        "Hãy trả về đúng 1 JSON hợp lệ (không thêm markdown) gồm 4 trường:\n"
        '{"title": "Tiêu đề tiếng Việt hấp dẫn, dưới 90 ký tự, không dùng ký tự < >", '
        '"description": "Mô tả tiếng Việt ngắn gọn 3 dòng kèm hashtag", '
        '"tags": ["tag1", "tag2", "tag3", "tag4", "tag5"], '
        '"intro_hook": "Lời dẫn mở đầu tiếng Việt tự nhiên khoảng 25-35 từ để đọc bằng AI ở đầu video"}'
    )

    for model_name in ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=30,
            )
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            text = text.replace("```json", "").replace("```", "").strip()
            data = json.loads(text)
            raw_t = data.get("title") or fallback["title"]
            raw_d = str(data.get("description") or fallback["description"]).strip() or fallback["description"]
            raw_tags = data.get("tags") if isinstance(data.get("tags"), list) else fallback["tags"]
            clean_tags = [str(t).strip()[:30] for t in raw_tags if str(t).strip()][:15]
            hook = str(data.get("intro_hook") or fallback["intro_hook"]).strip() or fallback["intro_hook"]
            return {
                "title": sanitize_title(raw_t, fallback["title"]),
                "description": raw_d[:4900],
                "tags": clean_tags or fallback["tags"],
                "intro_hook": hook,
            }
        except Exception as e:
            print(f"Cảnh báo model {model_name} lỗi: {e}")

    print("Dùng metadata mặc định an toàn.")
    return fallback


def upload_to_youtube(youtube, video_path, meta):
    safe_title = sanitize_title(meta.get("title"), "Video Xu Huong 5 Phut")
    safe_desc = str(meta.get("description") or "Video tong hop hap dan.").strip()[:4900]
    safe_tags = [str(t).strip()[:30] for t in (meta.get("tags") or []) if str(t).strip()][:15]

    body = {
        "snippet": {
            "title": safe_title,
            "description": safe_desc,
            "tags": safe_tags,
            "categoryId": "24",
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
    print(f"ĐĂNG THÀNH CÔNG! Link: https://youtu.be/{response['id']}")
    return response["id"]
