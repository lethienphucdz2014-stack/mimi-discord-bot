# Bot Discord Mimi — Chat AI Lãng Mạn Không Giới Hạn (24/7)

Bot Discord AI nhập vai **Mimi** (ngọt ngào, dịu dàng, hay ngượng ngùng đáng yêu, tự động đồng bộ lệnh `/` tức thì vào server, nhớ lịch sử trò chuyện riêng cho từng người).

---

## 1. Chọn tốc độ & bộ não AI

- **Muốn miễn phí 100% mãi mãi ngay trên máy (không cần API key):**
  - Để `AI_PROVIDER=ollama` trong `.env` (đã cài sẵn `gemma3:4b`). Trả lời khoảng ~15–22s trên CPU, không bao giờ hết lượt.
- **Muốn trả lời siêu nhanh (1–2 giây) mà vẫn miễn phí + tự chuyển về Ollama nếu hết hạn mức:**
  - Dùng **Groq API miễn phí** (lấy key `gsk_...` tại https://console.groq.com/keys) hoặc **Google AI Studio** (lấy key `AIza...` tại https://aistudio.google.com/apikey).
  - Đặt `AI_PROVIDER=auto` trong `.env`. Bot sẽ ưu tiên Cloud nhanh 1–2s và tự động rớt về Ollama Local nếu mất mạng hoặc chạm giới hạn.

---

## 2. Danh sách lệnh (hiện tức thì khi gõ `/` hoặc `!`)

- `/help` — Hiện bảng tất cả lệnh của Mimi bằng thẻ màu hồng 🌸
- `/status` — Kiểm tra nhanh bot & AI đang Online hay Offline (trả lời tức thì)
- `/tamnghi` — Cho Mimi tạm nghỉ chat (lệnh `/status` vẫn trả lời bình thường)
- `/kenhchat` — Bật/tắt chế độ tự trả lời mọi tin nhắn trong kênh (không cần @tag)
- `/xungho` — Chọn nhanh kiểu xưng hô (`cậu - mình`, `anh - em`, `tớ - cậu`, `em - anh`)
- `/tamtrang` — Đổi tâm trạng (`Ngọt ngào & tinh tế`, `Hơi dỗi đáng yêu`, `Nhẹ nhàng & sâu lắng`, `Ân cần & quan tâm`)
- `/thathinh` — Nhờ Mimi gửi một câu thả thính nhẹ nhàng
- `/reset` — Xóa ký ức kênh hiện tại để bắt đầu lại
- `/trangthai` — Xem cấu hình AI, thời gian online và số tin nhắn đã nhớ

---

## 3. Cho bot hoạt động 24/7

### Cách A: Chạy ngầm 24/7 trên máy Windows của bạn (0đ)
- **Tự bật cùng Windows & chạy ngầm không hiện cửa sổ đen:** Double-click `setup_24_7_windows.bat`.
  *(Muốn tắt thì chạy `remove_24_7_windows.bat`.)*
- **Hoặc chạy cửa sổ tự khởi động lại khi rớt mạng:** Double-click `run_forever.bat`.

### Cách B: Tắt máy tính mà bot vẫn online 24/7 (Cloud)
- Dự án đã có sẵn `Dockerfile`, `render.yaml` và cổng `/health` để deploy miễn phí lên **Render / Koyeb / Railway / Fly.io** hoặc VPS (**Oracle Cloud Always Free**).
- Khi chạy trên Cloud miễn phí (RAM nhỏ), hãy đặt `AI_PROVIDER=openai_compatible` (với **Groq** miễn phí) hoặc `AI_PROVIDER=gemini` (với key `AIza...`), và dùng **UptimeRobot** ping đường dẫn `/health` 5 phút/lần để cloud free không bị ngủ.
