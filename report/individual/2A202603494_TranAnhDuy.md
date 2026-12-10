# Báo cáo Day 24 · Track 3 · Trần Anh Duy · 2A202603494

Fork: <https://github.com/duyanhtran2005/K5-L3A-Track3-Day24-TranAnhDuy-2A202603494-MCP-A2A-AI-Gateway>

## 0. Dự đoán trước thí nghiệm

Commit dự đoán: <điền mã commit sau khi commit mục này>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Server không tiêm 503. Đơn vắng mặt có response `found=false` và không cần retry. |
| `fault=0.05` | 18 | 0 | Với khoảng 340 request và tối đa 3 lần gọi, kỳ vọng khoảng 340 × (0.05 + 0.05²) lượt retry. Xác suất một request trượt cả 3 lần là 0.05³. |
| `fault=0.2` | 82 | 3 | Với cùng số request, kỳ vọng khoảng 340 × (0.2 + 0.2²) lượt retry. Xác suất một request trượt cả 3 lần là 0.2³. Nếu hết lượt, CLI dừng điều tra case đó. |

Các dự đoán tính theo xác suất lỗi độc lập trên từng lần gọi. Số fallback làm tròn từ số request dự kiến hết lượt. Hai request hết lượt trong cùng một case không tạo hai fallback.

Đối chiếu với số đo: <điền chênh lệch retry và fallback cho từng điều kiện sau khi chạy>

## 1. Thí nghiệm độ bền

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | <điền từ results/runs.csv> | — | — | — | — | — |
| `fault=0.05` | <điền từ results/runs.csv> | — | — | — | — | — |
| `fault=0.2` | <điền từ results/runs.csv> | — | — | — | — | — |

- So sánh số lượt retry và số case fallback ở 3 mức lỗi. <điền số đo và mức lỗi bắt đầu có fallback>
- Tính `server_calls - requests` ở từng mức rồi đối chiếu với `retries` và `cache_hits`. <điền từ CSV>
- Ở `fault=0.2`, case hết lượt gọi nguồn sẽ xuống `insufficient_evidence` với confidence 0.2 và hoàn 0 BRL. <điền case_id theo dòng Fallback cases hoặc ghi 0 nếu lần chạy không có fallback>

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

Ref của `get_order` trong lần chạy cuối: <điền từ tool_result_consumed và đối chiếu output>

### 3.2 Xung đột ngày giao · `L3A_MOCK_021`

Khách báo giao trễ 22 ngày. Order agent tra `get_order` và thấy ngày giao là 08/01/2018. Shipment agent dùng `get_shipment` và thấy tracking ghi 09/01/2018. Policy agent dùng `get_policy(data_sources)` để chọn ngày theo tracking, trễ 22 ngày so với lịch hẹn 18/12/2017.

`get_order_items` cho hạn bàn giao 04/12/2017 lúc 03:31:44. Tracking ghi bàn giao ngày 29/11/2017 lúc 18:59:01, nên kết luận là `late_delivery_logistics`, confidence 0.98. Theo `get_policy(late_delivery)`, hoàn phí vận chuyển 14.10 BRL.

Refs của order, shipment, hai policy và item trong lần chạy cuối: <điền tên tool, topic theo thứ tự lần gọi và ref từ trace>

### 3.3 Đơn có hai seller cùng hạn bàn giao · `L3A_MOCK_022`

Khách báo trễ 11 ngày. Order agent dùng `get_order`, shipment agent dùng `get_shipment` và policy agent gọi `data_sources`. Tracking ghi giao ngày 18/05/2017, tức trễ 6 ngày so với lịch hẹn 12/05/2017. `get_order_items` cho thấy hai seller cùng hạn bàn giao 26/04/2017 lúc 21:01:54. Tracking ghi một mốc bàn giao chung là 04/05/2017 lúc 11:36:47.

Ở lần chạy dev đầu, workflow trả `insufficient_evidence` khi gặp hai seller. Sau khi sửa, việc bàn giao muộn đủ để phân loại `late_delivery_seller`. Hai seller có cùng hạn được ghi trong kết quả với confidence 0.90. Tracking cấp đơn chưa cho biết seller nào giao item muộn. Nếu có mốc bàn giao theo item, có thể khoanh lại bên chịu trách nhiệm. Theo `get_policy(late_delivery)`, tổng phí hoàn là 19.21 + 13.44 = 32.65 BRL.

Refs của order, shipment, hai policy và item trong lần chạy cuối: <điền tên tool, topic theo thứ tự lần gọi và ref từ trace>

## 4. Giới hạn

| Phần mô phỏng | Hệ quả |
|---|---|
| Olist có thêm tình huống refund, thanh toán trùng và xung đột nguồn | Độ chính xác trên bộ case này chưa cho biết workflow xử lý được các dạng lỗi hoàn tiền khác. |
| Khiếu nại sinh từ mẫu câu tiếng Anh | Luật định tuyến có thể bỏ sót một diễn đạt khác hoặc nhiều vấn đề trong cùng tin nhắn. |
| Gateway local với 503 được tiêm theo `--fault-rate` | Số retry đo ảnh hưởng của lỗi ngẫu nhiên trên mỗi lần gọi. Đợt mất kết nối kéo dài có thể làm nhiều case liên tiếp hết lượt. |
| Scorer so với đáp án có sẵn | Số case đúng theo scorer không đo được khách có chấp nhận phương án xử lý hay không. |

## 5. Ghi nhận hỗ trợ

Codex đọc hướng dẫn, hỗ trợ viết workflow, chạy test và kiểm thử dev, soạn kiến trúc và bản nháp báo cáo. Quy tắc nghiệp vụ lấy từ `docs/GUIDE.md` và các phản hồi `get_policy` của MCP Evidence Gateway. Tham chiếu thêm `docs/mock-server.md`, `docs/resilience.md`, `RULES.md` và `SUBMISSION.md`.

Trao đổi với người khác: <điền người và nội dung nếu có, hoặc xác nhận không có>

## 6. Bonus

Chưa thực hiện phần bonus.
