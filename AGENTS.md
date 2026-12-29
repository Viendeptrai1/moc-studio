# Workspace Guide — Mộc (MusicApp) & Phòng Thu Mini

Workspace **Mộc (MusicApp)** có 2 phần tách biệt:

1. **App nghe nhạc local Mộc** (`src/`, `src-tauri/`, `package.json`): ứng dụng Tauri/Rust + Vite đọc thư viện `file_mp3/` khi mở app, khi kéo-thả/thêm file, hoặc khi bấm nút Làm mới (`⌘R`).
2. **Phòng thu mini Audio Producer** (`scripts/producer/`, `.producer-venv/`, `.producer-tmp/`): bộ công cụ Python độc lập để tải, phân tích, cắt single-edit, tạo seamless loop, đổi BPM, tách stem Demucs (MPS) và master nhạc.

## Quy tắc bắt buộc cho tác vụ âm nhạc

- Khi người dùng yêu cầu bất kỳ tác vụ nào liên quan đến nhạc / audio (tải nhạc, soi BPM/LUFS/key, cắt bài, loop, speed-up, tách stem, master), **kích hoạt ngay skill `audio-producer`** tại `.agents/skills/audio-producer/SKILL.md`.
- Dùng CLI `./scripts/producer/producer <command> ...` (chạy trên `.producer-venv`, không đụng vào code Tauri/Rust của app Mộc).
- Mọi file nhạc xuất ra lưu vào `file_mp3/Downloads/` (hoặc thư mục con trong `file_mp3/`), không để file `.mp3` rác ở `~/Downloads`, và lưu file tạm/stem vào `.producer-tmp/`.
- Không xóa/ghi đè bản trước khi chưa hỏi; không dùng all-pass/Haas giả lập stereo lên cả file mono; không tự tổng hợp FX DJ bằng toán học; luôn kiểm chứng chỉ số đầu ra trước khi bàn giao.
