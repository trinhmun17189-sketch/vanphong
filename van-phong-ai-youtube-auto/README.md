# Văn Phòng AI 5 Nhân Viên - Tự Động Hóa YouTube (Chạy trên GitHub Actions 24/7)

Hệ thống tự động chạy trên máy chủ đám mây của GitHub (không cần bật máy tính cá nhân), gồm 5 nhân viên AI tự chuyển việc cho nhau:
1. **Nghiên cứu (`agent_researcher`):** Quét tin tức & chủ đề mới qua RSS.
2. **Trưởng phòng (`agent_manager`):** Lọc trùng qua `posted_topics.json` và chốt góc khai thác.
3. **Biên kịch (`agent_scriptwriter`):** Viết lời thoại tiếng Việt + từ khóa tìm video minh họa.
4. **Biên tập (`agent_editor`):** Tạo giọng đọc `edge-tts` + tải video dọc Pexels + ghép thành `output/final_short.mp4` bằng FFmpeg.
5. **Cắm kênh (`agent_publisher`):** Tự động tải video lên YouTube qua YouTube Data API v3.

## Cách cài đặt trong 3 bước

### Bước 1: Tạo kho (Repository) trên GitHub
- Tạo 1 repo mới trên GitHub (chọn **Private** để bảo mật) và tải toàn bộ các file trong thư mục này lên.

### Bước 2: Lấy các khóa API miễn phí
1. **GEMINI_API_KEY**: Lấy miễn phí tại Google AI Studio (`aistudio.google.com`).
2. **PEXELS_API_KEY**: Đăng ký miễn phí tại `pexels.com/api` để lấy kho video dọc HD không bản quyền.
3. **YouTube OAuth Token** (để tự động đăng lên kênh của bạn):
   - Vào Google Cloud Console -> Tạo Project -> Bật **YouTube Data API v3**.
   - Vào **Credentials** -> Create Credentials -> **OAuth client ID** (chọn loại **Desktop app**) -> Tải file JSON về đổi tên thành `client_secret.json`.
   - Chạy `python get_youtube_token.py` trên máy tính của bạn 1 lần duy nhất, đăng nhập tài khoản Google chứa kênh YouTube để lấy 3 mã: `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`.

### Bước 3: Dán khóa vào GitHub Secrets và bật chạy
- Trên repo GitHub của bạn, vào **Settings -> Secrets and variables -> Actions -> New repository secret**, thêm đủ 5 biến:
  - `GEMINI_API_KEY`
  - `PEXELS_API_KEY`
  - `YT_CLIENT_ID`
  - `YT_CLIENT_SECRET`
  - `YT_REFRESH_TOKEN`
- Vào tab **Actions** trên GitHub -> chọn **Van Phong AI YouTube Auto** -> bấm **Run workflow** để chạy thử ngay lập tức! Từ hôm sau hệ thống tự chạy mỗi ngày lúc 07:00 sáng giờ Việt Nam.
