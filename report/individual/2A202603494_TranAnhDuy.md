# Báo cáo Day 24 · Track 3 · Trần Anh Duy · 2A202603494

Fork: <https://github.com/duyanhtran2005/K5-L3A-Track3-Day24-TranAnhDuy-2A202603494-MCP-A2A-AI-Gateway>

## 0. Dự đoán trước thí nghiệm

Commit dự đoán `a6a221e` lúc 21:40:22 ngày 10/12/2026 (UTC+7). Lần chạy thí nghiệm đầu tiên hoàn tất lúc 21:42:52 cùng ngày.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Server không tiêm 503. Đơn vắng mặt có response `found=false` và không cần retry. |
| `fault=0.05` | 18 | 0 | Với khoảng 340 request và tối đa 3 lần gọi, kỳ vọng khoảng 340 × (0.05 + 0.05²) lượt retry. Xác suất một request trượt cả 3 lần là 0.05³. |
| `fault=0.2` | 82 | 3 | Với cùng số request, kỳ vọng khoảng 340 × (0.2 + 0.2²) lượt retry. Xác suất một request trượt cả 3 lần là 0.2³. Nếu hết lượt, CLI dừng điều tra case đó. |

Các dự đoán tính theo xác suất lỗi độc lập trên từng lần gọi. Số fallback làm tròn từ số request dự kiến hết lượt. Hai request hết lượt trong cùng một case không tạo hai fallback.

Ở `fault=0`, cả retry và fallback đều bằng 0 như dự đoán. Ở `fault=0.05`, số retry là 25, cao hơn dự đoán 7 lượt, còn fallback vẫn bằng 0. Ở `fault=0.2`, số retry là 90, cao hơn dự đoán 8 lượt, và 4 case fallback, nhiều hơn dự đoán 1 case. Dự đoán dùng kỳ vọng từ xác suất tiêm 503. Mỗi lần chạy lấy một mẫu ngẫu nhiên và CLI dừng gọi các tool còn lại của case khi một request hết lượt thử.

## 1. Thí nghiệm độ bền

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `e140fb1567fc` | 342 | 342 | 0 | 0 | 0 |
| `fault=0.05` | `e140fb1567fc` | 342 | 367 | 25 | 0 | 0 |
| `fault=0.2` | `e140fb1567fc` | 334 | 424 | 90 | 4 | 4 |

- Ở `fault=0`, không có retry hay fallback. Ở `fault=0.05`, gateway đã dùng 25 lượt retry và cả 100 case đều kết thúc mà không cần fallback do lỗi tool. Ở `fault=0.2`, gateway retry 90 lượt và 4 trong 100 case cần fallback vì có request hết cả 3 lần gọi.
- Chênh lệch `server_calls - requests` lần lượt là 0 ở `fault=0`, 25 ở `fault=0.05` và 90 ở `fault=0.2`. Chênh lệch bằng số retry vì cả ba lần có 0 cache hit. Ở `fault=0.2`, workflow gửi 334 request, ít hơn 8 so với 342 ở `fault=0`, do CLI kết thúc case sớm khi một tool hết lượt.
- Ở `fault=0.2`, các tool hết lượt là `get_payments` ở `L3A_MOCK_005`, `get_order` ở `L3A_MOCK_022`, `get_shipment` ở `L3A_MOCK_032` và `get_refunds` ở `L3A_MOCK_067`. Cả bốn case chuyển sang `insufficient_evidence` với confidence 0.2 và đề xuất hoàn 0 BRL. Lần `final` ở mức lỗi 0 có 0 fallback do lỗi tool.

## 2. Naive so với resilient (`day24 simulate`)

| Kịch bản | Naive | Lượt gọi | Resilient | Lượt gọi | Retry | Dedup | LLM |
|---|---|---:|---|---:|---:|---:|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Trong `server_503_twice`, bản naive dừng ở lượt gọi đầu tiên vì gặp 503. ResilientGateway nhận diện 503 là lỗi tạm thời và thử lại 2 lần với backoff. Ở kịch bản `duplicate_calls`, cache theo `case_id`, tên tool và đối số giảm số lượt gọi từ 5 xuống 2. Các dòng LLM trong bảng đo simulator offline. Workflow điều tra chạy bằng luật.

## 3. Phân tích 3 case

### 3.1 Thiếu evidence · `L3A_MOCK_007`

Khách nói đã trả tiền và chưa nhận được phản hồi. Order agent gọi `get_order` với ID trong case và nhận `found=false`. Verifier ghi `ORDER_NOT_FOUND`. Kết luận là `insufficient_evidence`, confidence 0.2 và hoàn 0 BRL.

Ref của `get_order` trong lần `final` là `ev_MOCK_WLGiXDQEXcRLvWEgziFJxosAU01BAO03`.

### 3.2 Xung đột ngày giao · `L3A_MOCK_021`

Khách báo giao trễ 22 ngày. Order agent tra `get_order` và thấy ngày giao là 08/01/2018. Shipment agent dùng `get_shipment` và thấy tracking ghi 09/01/2018. Policy agent dùng `get_policy(data_sources)` để chọn ngày theo tracking, trễ 22 ngày so với lịch hẹn 18/12/2017.

`get_order_items` cho hạn bàn giao 04/12/2017 lúc 03:31:44. Tracking ghi bàn giao ngày 29/11/2017 lúc 18:59:01, nên kết luận là `late_delivery_logistics`, confidence 0.98. Theo `get_policy(late_delivery)`, hoàn phí vận chuyển 14.10 BRL.

Evidence từ lần `final` theo thứ tự ghi trong trace.

- `get_order` → `ev_MOCK_bklpyshjuEIAFZnqO0VqQrkwGXAuhZzU`
- `get_shipment` → `ev_MOCK_DzeWPdwR7v5csOwvxTrIxH2-f21M6Xcn`
- `get_policy(data_sources)` → `ev_MOCK_LvB6jLVM_UG2xTQydI28Rw7Z1Cuztv-G`
- `get_policy(late_delivery)` → `ev_MOCK_di9SZBSuy875ojQRP8o1qzWTYTg3bj1G`
- `get_order_items` → `ev_MOCK_BkTNv9PJ5NxpI41TUIxdlZPoH7B4Fxpz`

### 3.3 Đơn có hai seller cùng hạn bàn giao · `L3A_MOCK_022`

Khách báo trễ 11 ngày. Order agent dùng `get_order`, shipment agent dùng `get_shipment` và policy agent gọi `data_sources`. Tracking ghi giao ngày 18/05/2017, tức trễ 6 ngày so với lịch hẹn 12/05/2017. `get_order_items` cho thấy hai seller cùng hạn bàn giao 26/04/2017 lúc 21:01:54. Tracking ghi một mốc bàn giao chung là 04/05/2017 lúc 11:36:47.

Ở lần chạy `dev` đầu, workflow trả `insufficient_evidence` khi gặp hai seller. Sau khi sửa, việc bàn giao muộn đủ để phân loại `late_delivery_seller`. Hai seller có cùng hạn được ghi trong kết quả với confidence 0.90. Tracking cấp đơn chưa cho biết seller nào giao item muộn. Nếu có mốc bàn giao theo item, có thể khoanh lại bên chịu trách nhiệm. Theo `get_policy(late_delivery)`, tổng phí hoàn là 19.21 + 13.44 = 32.65 BRL.

Evidence từ lần `final` theo thứ tự ghi trong trace.

- `get_order` → `ev_MOCK_0IRQttsmMdkec3vPidUYBvbRDnQ2dP_l`
- `get_shipment` → `ev_MOCK_S5bA1Pu-4Ij--04OBZH35trEy2WCthil`
- `get_policy(data_sources)` → `ev_MOCK_7aQ5PXHUrLgxxbf0Lge3NVUJqlfbljAa`
- `get_policy(late_delivery)` → `ev_MOCK_mEOdiUN-1MX6zfuT-0D5MtsIKNXF6OM5`
- `get_order_items` → `ev_MOCK_rdx7Syzblo3rS6kSFwDCyNR1NlzBmcVP`

## 4. Giới hạn

| Phần mô phỏng | Hệ quả |
|---|---|
| Olist có thêm tình huống refund, thanh toán trùng và xung đột nguồn | Độ chính xác trên bộ case này chưa cho biết workflow xử lý được các dạng lỗi hoàn tiền khác. |
| Khiếu nại sinh từ mẫu câu tiếng Anh | Luật định tuyến có thể bỏ sót một diễn đạt khác hoặc nhiều vấn đề trong cùng tin nhắn. |
| Gateway local với 503 được tiêm theo `--fault-rate` | Số retry đo ảnh hưởng của lỗi ngẫu nhiên trên mỗi lần gọi. Đợt mất kết nối kéo dài có thể làm nhiều case liên tiếp hết lượt. |
| Scorer so với đáp án có sẵn | Số case đúng theo scorer không đo được khách có chấp nhận phương án xử lý hay không. |

## 5. Ghi nhận hỗ trợ

Codex đọc hướng dẫn, hỗ trợ viết workflow, chạy test và kiểm thử dev, soạn kiến trúc và đối chiếu số đo, evidence trong báo cáo. Quy tắc nghiệp vụ lấy từ `docs/GUIDE.md` và các phản hồi `get_policy` của MCP Evidence Gateway. Tham chiếu thêm `docs/mock-server.md`, `docs/resilience.md`, `RULES.md` và `SUBMISSION.md`.

Codex cũng hỗ trợ triển khai hai demo bonus, chạy test và chụp ảnh trong trình duyệt. Không có người khác hỗ trợ.

## 6. Bonus

Lệnh chạy và test của hai demo có trong [hướng dẫn bonus](../../advanced/README.md).

### 6.1 MCP Apps

Server `case-review` đọc output và trace của lần `final`. Host local hiển thị kết luận, số tiền hoàn, các mốc điều tra và agent gắn với từng ref. Mình mở ba hồ sơ `L3A_MOCK_007`, `L3A_MOCK_022` và `L3A_MOCK_021` trong trình duyệt. Với hồ sơ `021`, mình đánh dấu `SOURCE_CONFLICT` để xem lại hai nguồn ngày giao.

Test dùng MCP client in-process để kiểm metadata của tool, MIME của resource, ref thiếu liên kết, ID sai định dạng và cờ trùng. Gọi `flag_case` hai lần với cùng case và lý do chỉ ghi một dòng. Cờ demo lưu riêng ở `advanced/mcp_apps/review/flags.jsonl`.

![MCP Apps hiển thị giao trễ, hoàn 14.10 BRL và xác nhận đã đánh dấu hồ sơ 021](../../advanced/mcp_apps/demo.png)

### 6.2 AG-UI

Demo chạy `solve_case` qua MCP và phát timeline theo SSE. Sau khi điều tra xong, chat lấy kết quả trong cùng `threadId`. Với mock server chạy `--fault-rate 0.05`, lượt được chụp đã thử lại `get_order_items` một lần sau 567 ms và kết thúc ở trạng thái hoàn tất. Câu hỏi “Hoàn bao nhiêu?” nhận câu trả lời 14.10 BRL cho `L3A_MOCK_021`.

Test kiểm thứ tự sự kiện của run, tool, step và tin nhắn. Phát lại snapshot và các JSON Patch cho ra `status="done"` và đúng case. Test hỏi tiếp xác nhận chat dùng output đã lưu, còn test solver lỗi xác nhận stream kết thúc bằng `RUN_ERROR`. Demo ghi trace và audit vào file riêng.

![AG-UI hiển thị một retry, timeline điều tra và câu trả lời hoàn 14.10 BRL](../../advanced/ag_ui/demo.png)

Lệnh `python -m pytest -q tests advanced` cho kết quả 68 test pass, gồm 65 test của bài chính và 3 test bonus.
