# Kiến trúc Day 24 · Track 3

## 1. Luồng xử lý

CLI đọc từng case và ghi `case_received`. Coordinator tra đơn theo `referenced_order_ids`, sau đó giao cho agent chuyên trách theo trạng thái đơn và nhóm khiếu nại. Verifier kiểm output nháp. CLI kiểm schema lần cuối, ghi output và phát `case_finalized`.

```text
Input → Coordinator → Agent chuyên trách → Verifier → Output JSON
                         ↕                     ↓
                   ResilientGateway         Trace
                         ↕
                   MCP Evidence Gateway
```

## 2. Quyền gọi tool

| Actor | Đầu vào và trách nhiệm | Tool | Bàn giao |
|---|---|---|---|
| Coordinator | Case, trạng thái đơn và kết quả tra cứu. Chọn nhánh nghiệp vụ và ghép kết luận. | | Output nháp cho verifier |
| Order/item | `case_id` và `order_id`. Kiểm tra đơn có tồn tại, lấy trạng thái và thông tin từng dòng hàng. | `get_order`, `get_order_items` | Order, item, seller, tiền hàng, phí vận chuyển và hạn bàn giao |
| Payment | `case_id` và `order_id`. Lấy capture để so authorization, số tiền và tổng đơn. | `get_payments` | Capture và payment reference |
| Shipment | `case_id` và `order_id`. Lấy mốc giao và bàn giao từ tracking. | `get_shipment` | Shipment, carrier và các mốc thời gian |
| Refund | `case_id` và `order_id`. Kiểm tra lần yêu cầu hoàn gần nhất. | `get_refunds` | Trạng thái, thời hạn, số tiền và refund ID |
| Policy | `case_id` và topic. Lấy quy tắc dùng trong nhánh hiện tại. | `get_policy` | Chính sách theo topic |
| Verifier | Output nháp và kết quả MCP trong cùng case. | | Kết luận đã kiểm hoặc yêu cầu điều tra thêm |

## 3. Bàn giao giữa các agent

Mỗi lượt giao việc mang `case_id`, tên tool và tham số tra cứu. Agent trả `data` cùng `evidence_ref` từ gateway qua trạng thái `Investigation` của case. `task_assigned` ghi actor đích và mã việc. Sau khi nhận kết quả, agent ghi `tool_result_consumed` rồi `handoff` với ref và mã `EVIDENCE_READY` hoặc `MISSING_RECORD`.

Coordinator ưu tiên kiểm tra trạng thái hoàn tiền khi khách hỏi về khoản hoàn đang chờ. Sau đó xét trạng thái hủy hoặc hết hàng, giao nhận và thanh toán. Từ khóa chỉ chọn nhánh tra cứu. Các agent chạy tuần tự và mỗi nhánh đi thẳng tới verifier. Timeout và retry do gateway quản lý.

## 4. Vòng đời evidence

MCP client kiểm schema của envelope. Workflow gửi `case_id` với mỗi request và ghi ref ngay khi nhận kết quả. Verifier đối chiếu ref, ID đơn, item, seller, shipment, payment và đích hoàn tiền với các bản ghi nhận trong case. `found=false` có ref riêng và hỗ trợ kết luận thiếu evidence. Gateway giải phóng cache của từng case khi CLI xử lý xong.

Khi mốc giao của order lệch với shipment, policy agent hỏi `data_sources`. Nếu policy chỉ định tracking là nguồn có thẩm quyền, workflow dùng `shipment.delivered_at` và ghi `PREFER_CARRIER_TRACKING` vào `data_conflicts`. Ngày giao so theo ngày lịch. Hạn bàn giao so cả giờ với `shipping_limit_date` muộn nhất trong các item.

## 5. Xử lý lỗi

| Tình huống | Retry | Kết quả và trace |
|---|---|---|
| Timeout, 5xx, 429 | Tối đa 3 lần gọi gồm lần đầu, backoff có jitter, timeout 60 giây mỗi lần | Hết lượt thì CLI ghi `insufficient_evidence` và `FALLBACK_TOOL_TRANSIENT` |
| Evidence có `found=false` | Không | Trích dẫn ref. Nếu thiếu bản ghi bắt buộc, verifier ghi mã tương ứng, ví dụ `ORDER_NOT_FOUND` |
| Envelope sai contract hoặc tool error vĩnh viễn | Không | Gateway báo lỗi cho CLI. CLI ghi mã fallback theo loại lỗi |
| Xung đột ngày giao | Không | Lấy policy `data_sources`. Nếu chưa xác định được nguồn, lưu `UNRESOLVED` và yêu cầu điều tra thêm |
| Output nháp sai schema hoặc vi phạm điều kiện của verifier | Không | Hạ xuống `insufficient_evidence`, giữ các ref đã nhận và ghi `INVALID_FINDING` |

## 6. Điều kiện xác minh

Verifier kiểm schema và confidence trong khoảng [0, 1]. Mỗi kết luận nghiệp vụ phải có ít nhất một ref từ case đang xử lý. ID của thực thể và đích của dòng hoàn tiền phải có trong evidence. Tổng tiền hoàn dùng BRL và phải bằng tổng các dòng sau khi làm tròn đến cent. Nếu đề xuất hành động, output phải có mã hành động. Nếu trạng thái là `no_action` hoặc `needs_investigation`, tiền hoàn bằng 0. Một case thiếu evidence có confidence 0.2 và được chuyển sang kiểm tra thủ công.

Khi nhiều seller có cùng hạn bàn giao muộn nhất, workflow giữ các ID đó trong phạm vi đơn. Confidence cho kết luận trễ do bàn giao là 0.90 vì tracking chỉ ghi một mốc bàn giao chung.

## 7. Tái lập

Workflow chạy bằng luật trên CPU và xử lý tuần tự từng case qua MCP local. Dùng Python 3.11 trở lên và cài nhóm `.[dev]` theo các khoảng phiên bản trong `pyproject.toml`. Lần kiểm tra trên Windows dùng Python 3.13. Server tiêm lỗi ngẫu nhiên qua `--fault-rate`. CLI không nhận tham số seed cho thí nghiệm này.

Dùng `pytest -q` để kiểm bộ test, `day24 simulate` để kiểm cơ chế độ bền offline và `day24 run --note "dev"` cùng `day24 validate` để kiểm 100 case. Sau khi commit dự đoán, khởi động lại server cho từng mức 0, 0.05 và 0.2. Chạy lại với server mặc định và `--note "final"` trước khi package và verify.
