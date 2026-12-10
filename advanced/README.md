# Bonus Day 24

Chạy các lệnh PowerShell từ thư mục gốc của repo.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
.\.venv\Scripts\python.exe -m pytest -q tests advanced
```

## MCP Apps

Demo host dùng MCP client in-process để đọc resource `ui://case-review/review.html` từ server `case-review`. Host nhúng resource trong iframe sandbox. Tool duyệt trả kết luận, đề xuất hoàn, trách nhiệm, xung đột, timeline và danh sách agent theo evidence ref. Trong host, nút đánh dấu gọi `flag_case` qua JSON-RPC. Cờ được ghi ở `advanced/mcp_apps/review/flags.jsonl` trong thư mục dữ liệu đã chọn.

Nếu đã có `outputs/` và `traces/trace.jsonl` từ lần `final`, chạy:

```powershell
.\.venv\Scripts\python.exe -m advanced.mcp_apps.host
```

Nếu vừa clone fork, có thể dùng dữ liệu đã đóng gói trong ZIP. Giải nén vào một thư mục riêng rồi đặt trace đúng chỗ:

```powershell
Expand-Archive .\submission\submission.zip .\data\review-demo -Force
New-Item -ItemType Directory -Path .\data\review-demo\traces -Force
Copy-Item .\data\review-demo\trace.jsonl .\data\review-demo\traces\trace.jsonl
.\.venv\Scripts\python.exe -m advanced.mcp_apps.host --root .\data\review-demo
```

Mở [host MCP Apps](http://127.0.0.1:8010/), chọn ba case và thử đánh dấu một case. Để dùng một host MCP có hỗ trợ Apps qua stdio, cấu hình host chạy lệnh sau với thư mục làm việc là gốc repo. Có thể thêm `--root` nếu dùng dữ liệu đã giải nén.

```powershell
.\.venv\Scripts\python.exe -m advanced.mcp_apps.server
```

## AG-UI

Chuẩn bị dữ liệu Olist, bộ case, mock world và `.env` theo README của bài chính. Mở hai terminal. Ở terminal thứ nhất, chạy gateway trên cổng riêng với tỉ lệ tiêm lỗi 5%.

```powershell
.\.venv\Scripts\day24.exe mock-server --port 8020 --fault-rate 0.05 --audit mock-data/agui-audit.jsonl
```

Ở terminal thứ hai, chỉ định endpoint riêng cho tiến trình demo.

```powershell
$env:MCP_ENDPOINT = 'http://127.0.0.1:8020/mcp'
.\.venv\Scripts\python.exe -m advanced.ag_ui.app
```

Mở [demo AG-UI](http://127.0.0.1:8011/), chọn `L3A_MOCK_021` rồi bấm **Điều tra**. Các lần retry hiển thị ngay trong timeline. Vì lỗi được tiêm ngẫu nhiên, có thể cần chạy lại vài lượt để thấy retry. Sau khi có kết quả, bấm **Hoàn bao nhiêu?** để truy vấn kết quả đã lưu trong cùng thread.

AG-UI bọc workflow và phát sự kiện qua SSE. Trace và audit demo ghi riêng vào `traces/agui-trace.jsonl` và `mock-data/agui-audit.jsonl`. Chat dùng kết quả đã lưu trong bộ nhớ của tiến trình demo. Khi khởi động lại server, chạy điều tra trước khi hỏi tiếp.

## Ảnh chạy demo

- [MCP Apps sau khi đánh dấu hồ sơ](mcp_apps/demo.png)
- [AG-UI có retry và câu hỏi tiếp theo](ag_ui/demo.png)
