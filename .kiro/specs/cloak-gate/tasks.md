# Implementation Plan: Cloak Gate

## Overview

Kế hoạch triển khai Cloak Gate bằng **Python 3.11 + FastAPI + LiteLLM**, theo đúng thiết kế microservices trong `design.md`. Các task được sắp xếp theo thứ tự pipeline (Auth → Schema → Collapser → Cache → RAG → Context → Compressor → Router → Streaming) và xây dựng tăng dần: mỗi bước dựa trên bước trước và kết thúc bằng việc nối toàn bộ thành pipeline hoàn chỉnh, không để lại mã mồ côi.

Kiểm thử dùng chiến lược kép:
- **Property-based tests (Hypothesis, tối thiểu 100 iterations)** cho 59 correctness property phổ quát. Mỗi property là một sub-task riêng, gắn nhãn số property và requirement clause mà nó kiểm chứng. Mỗi test gắn comment `# Feature: cloak-gate, Property {number}: {property_text}`.
- **Unit / edge-case / integration / smoke tests** cho ví dụ cụ thể, biên, và hạ tầng.

Các sub-task kiểm thử được đánh dấu `*` (tùy chọn, có thể bỏ qua cho MVP). Mock các phụ thuộc ngoài (Provider HTTP, Redis, Qdrant, RabbitMQ) trong property tests.

## Tasks

- [x] 1. Thiết lập cấu trúc dự án, data models lõi và Error_Mapper
  - [x] 1.1 Tạo khung dự án và định nghĩa data models/interfaces lõi
    - Tạo cấu trúc thư mục (`app/`, `app/components/`, `app/models/`, `tests/`), khai báo dependencies (FastAPI, LiteLLM, Hypothesis, redis, qdrant-client, celery), thiết lập pytest + Hypothesis
    - Định nghĩa các dataclass: `VirtualKey`, `Tenant`, `ProviderKeyState`, `FallbackEntry`, `ModelRoute`, `Config`, `CacheEntry`, `Message`, `ConversationContext`, `OpenAIError`
    - _Requirements: 2.1, 3.1, 4.1, 13.1_

  - [x] 1.2 Triển khai Error_Mapper
    - Viết `ErrorMapper.to_openai_error(...)` bao bọc lỗi thành `{"error": {message, type, param, code}}`, khớp HTTP status theo bảng ánh xạ, đính kèm request_id; đảm bảo không lộ Provider_Key/stack trace/config nội bộ
    - _Requirements: 15.1, 15.2, 15.4, 15.5, 15.6_

  - [ ]* 1.3 Viết property test cho cấu trúc lỗi OpenAI
    - **Property 58: Mọi phản hồi lỗi tuân đúng cấu trúc lỗi OpenAI với status khớp và request id**
    - **Validates: Requirements 15.1, 15.2, 15.6**

  - [ ]* 1.4 Viết property test cho ánh xạ lỗi upstream
    - **Property 59: Lỗi upstream được ánh xạ giữ nguyên status và không lộ key**
    - **Validates: Requirements 15.5**

  - [ ]* 1.5 Viết property test cho việc không lộ Provider_Key
    - **Property 7: Provider_Key không bao giờ lộ trong đầu ra**
    - **Validates: Requirements 2.4, 15.4**

- [x] 2. Triển khai Config_Loader và Secret_Manager
  - [x] 2.1 Triển khai Config_Loader và Secret_Manager
    - Viết `ConfigLoader.load(path, env)` nạp Provider/Provider_Key/model mapping/ngưỡng cache/nén/context; lấy Provider_Key từ env/secret file; fail-fast khi thiếu trường/sai định dạng/thiếu key, log tên trường mà không in giá trị bí mật
    - _Requirements: 13.1, 13.2, 13.3, 13.4_

  - [ ]* 2.2 Viết property test cho fail-fast khi cấu hình không hợp lệ
    - **Property 56: Khởi động fail-fast an toàn khi cấu hình không hợp lệ**
    - **Validates: Requirements 13.3, 13.4**

  - [ ]* 2.3 Viết unit test nạp Provider_Key từ env
    - Kiểm tra Provider_Key được nạp từ biến môi trường/tệp bí mật, không nhúng trong mã nguồn (mock env)
    - _Requirements: 13.2_

- [x] 3. Triển khai Auth_Middleware
  - [x] 3.1 Triển khai Auth_Middleware và Tenant context
    - Viết parser Bearer token xử lý các trường hợp biên (header rỗng/thiếu/sai scheme/token rỗng), phân loại `AuthResult`; gắn Tenant vào request context; `check_rate_limit` cho hạn mức Virtual_Key
    - _Requirements: 2.1, 2.2, 2.3, 2.5, 2.6_

  - [ ]* 3.2 Viết property test cho từ chối xác thực
    - **Property 6: Mọi request không xác thực hợp lệ đều bị 401 và không forward**
    - **Validates: Requirements 2.1, 2.2, 2.3**

  - [ ]* 3.3 Viết property test cho gắn Tenant
    - **Property 8: Request xác thực thành công gắn đúng Tenant**
    - **Validates: Requirements 2.5**

  - [ ]* 3.4 Viết property test cho vượt hạn mức Virtual_Key
    - **Property 9: Vượt hạn mức Virtual_Key trả 429 và không forward**
    - **Validates: Requirements 2.6**

- [x] 4. Triển khai API_Gateway và Schema_Validator
  - [x] 4.1 Triển khai API_Gateway app, endpoints và Schema_Validator
    - Tạo FastAPI app với các route `POST /v1/chat/completions`, `POST /v1/embeddings`, `GET /v1/models`, `GET /metrics`; gắn Auth_Middleware; validate schema OpenAI; kiểm tra model trong ánh xạ cấu hình; nối Error_Mapper
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.6, 1.7, 1.8, 15.3_

  - [ ]* 4.2 Viết property test cho danh sách model khả dụng
    - **Property 1: Danh sách model khả dụng phản ánh đúng trạng thái health**
    - **Validates: Requirements 1.3**

  - [ ]* 4.3 Viết property test cho trường bắt buộc của response
    - **Property 2: Response chat completions luôn đủ trường bắt buộc**
    - **Validates: Requirements 1.4**

  - [ ]* 4.4 Viết property test cho body không phải JSON
    - **Property 3: Body không phân tích được JSON luôn bị từ chối 400**
    - **Validates: Requirements 1.6**

  - [ ]* 4.5 Viết property test cho JSON sai đặc tả
    - **Property 4: JSON sai đặc tả bị từ chối và không forward**
    - **Validates: Requirements 1.7**

  - [ ]* 4.6 Viết property test cho model không hỗ trợ
    - **Property 5: Model không hỗ trợ bị từ chối 404 và không forward**
    - **Validates: Requirements 1.8, 15.3**

  - [ ]* 4.7 Viết unit test cho sự hiện diện endpoint
    - Kiểm tra `POST /v1/chat/completions` và `POST /v1/embeddings` tồn tại và nhận đúng định dạng
    - _Requirements: 1.1, 1.2_

- [~] 5. Checkpoint - Đảm bảo tất cả test qua
  - Ensure all tests pass, ask the user if questions arise.

- [x] 6. Triển khai Request_Collapser
  - [x] 6.1 Triển khai Request_Collapser
    - Viết `compute_hash` (chuẩn hóa body: trim, sắp khóa, loại null), `is_collapsible` (loại temperature>0/n>1/stream), `collapse_or_forward` (subscribe future in-flight, ngưỡng 1000 hash, timeout 60s, phân phối kết quả/lỗi rồi giải phóng key)
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8_

  - [ ]* 6.2 Viết property test cho bất biến khóa băm
    - **Property 20: Khóa băm collapsing bất biến theo chuẩn hóa**
    - **Validates: Requirements 5.1**

  - [ ]* 6.3 Viết property test cho gọi Provider một lần
    - **Property 21: Request trùng hash chỉ gọi Provider một lần**
    - **Validates: Requirements 5.2**

  - [ ]* 6.4 Viết property test cho điều kiện không gộp
    - **Property 22: Điều kiện không gộp request**
    - **Validates: Requirements 5.3, 5.4**

  - [ ]* 6.5 Viết property test cho phân phối kết cục và giải phóng key
    - **Property 23: Mọi subscriber cùng hash nhận cùng kết cục và key được giải phóng**
    - **Validates: Requirements 5.5, 5.6, 5.7**

  - [ ]* 6.6 Viết property test cho ngưỡng tắt gộp
    - **Property 24: Ngưỡng số hash đang chờ tắt gộp**
    - **Validates: Requirements 5.8**

- [x] 7. Triển khai Embedding_Engine và Semantic_Cache
  - [x] 7.1 Triển khai Embedding_Engine
    - Viết `EmbeddingEngine.embed(text)` dùng FastEmbed cục bộ trên CPU, không gọi mạng ngoài
    - _Requirements: 7.1_

  - [x] 7.2 Triển khai Semantic_Cache
    - Viết `is_cacheable`, `lookup` (nhúng prompt, tìm mục cùng tenant chưa hết TTL, cosine cao nhất, ngưỡng 0.92, fail-open Miss), `store` (TTL, tiền tố key `tenant:{id}:cache:`)
    - _Requirements: 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8_

  - [ ]* 7.3 Viết property test cho lookup cực đại cosine trong tenant
    - **Property 27: Lookup cache chọn mục cực đại cosine trong tenant và còn hạn**
    - **Validates: Requirements 7.2**

  - [ ]* 7.4 Viết property test cho quyết định Hit/Miss theo ngưỡng
    - **Property 28: Quyết định Hit/Miss theo ngưỡng cosine**
    - **Validates: Requirements 7.3, 7.4**

  - [ ]* 7.5 Viết property test cho cách ly cache theo Tenant
    - **Property 29: Cách ly cache theo Tenant**
    - **Validates: Requirements 7.5**

  - [ ]* 7.6 Viết property test cho bỏ qua cache
    - **Property 30: Bỏ qua cache cho request không xác định hoặc streaming**
    - **Validates: Requirements 7.6**

  - [ ]* 7.7 Viết property test cho loại mục hết hạn
    - **Property 31: Mục cache hết hạn bị loại khỏi kết quả**
    - **Validates: Requirements 7.7**

  - [ ]* 7.8 Viết property test cho fail-open khi lỗi hạ tầng cache
    - **Property 32: Lỗi hạ tầng cache dẫn tới Miss không gián đoạn (fail-open)**
    - **Validates: Requirements 7.8**

  - [ ]* 7.9 Viết unit test cho embedding không gọi mạng
    - Mock lớp mạng, xác nhận `embed` không phát sinh network call
    - _Requirements: 7.1_

- [~] 8. Checkpoint - Đảm bảo tất cả test qua
  - Ensure all tests pass, ask the user if questions arise.

- [x] 9. Triển khai RAG_Plugin, Vector_DB và Re_Ranker
  - [x] 9.1 Triển khai RAG_Plugin ingest và tích hợp Vector_DB (Qdrant)
    - Viết `ingest`: validate định dạng (PDF/DOCX/TXT/MD) và kích thước (<=50MB), chunk 512 token overlap 64, embed cục bộ, lưu Qdrant theo tenant; hủy toàn bộ ingest nếu embed lỗi (nguyên tử)
    - _Requirements: 10.1, 10.6, 10.7_

  - [x] 9.2 Triển khai RAG_Plugin retrieve và Re_Ranker
    - Viết `retrieve`: truy xuất <=20 ứng viên trong phạm vi tenant, Re_Ranker (bge-reranker-base qua ONNX) chọn top-k (default 3), chèn vào context; Qdrant lỗi -> lỗi OpenAI, không chèn đoạn nào
    - _Requirements: 10.2, 10.3, 10.4, 10.5_

  - [ ]* 9.3 Viết property test cho chunk hóa tài liệu
    - **Property 42: Chunk hóa tài liệu tuân đúng kích thước và overlap trong tenant**
    - **Validates: Requirements 10.1**

  - [ ]* 9.4 Viết property test cho giới hạn truy xuất
    - **Property 43: Truy xuất RAG giới hạn 20 ứng viên trong tenant**
    - **Validates: Requirements 10.2**

  - [ ]* 9.5 Viết property test cho Re_Ranker top-k
    - **Property 44: Re-ranker chọn tối đa top-k đoạn điểm cao nhất**
    - **Validates: Requirements 10.3, 10.4**

  - [ ]* 9.6 Viết property test cho lỗi Qdrant
    - **Property 45: Lỗi Qdrant không chèn đoạn nào**
    - **Validates: Requirements 10.5**

  - [ ]* 9.7 Viết property test cho tài liệu không hợp lệ
    - **Property 46: Tài liệu không hợp lệ bị từ chối và không lưu vector**
    - **Validates: Requirements 10.6**

  - [ ]* 9.8 Viết property test cho tính nguyên tử của ingest
    - **Property 47: Ingest có tính nguyên tử khi embed lỗi**
    - **Validates: Requirements 10.7**

- [x] 10. Triển khai Context_Worker và Message_Broker
  - [x] 10.1 Triển khai Context_Worker và enqueue tóm tắt bất đồng bộ
    - Viết `needs_summarization` (ngưỡng [500..32000]), `split_history` (giữ K [1..50] tin gần nhất), `enqueue_summary` (RabbitMQ/Celery, <=100ms, không block); timeout summary 10s
    - _Requirements: 9.1, 9.2, 9.5_

  - [x] 10.2 Triển khai dựng prompt và tái sử dụng summary
    - Viết `build_prompt` theo thứ tự [summary]+[k_recent]+[new_query]; fallback cắt lịch sử <= ngưỡng token khi summary lỗi/chưa xong; cache summary theo session_id
    - _Requirements: 9.3, 9.4, 9.6_

  - [ ]* 10.3 Viết property test cho tách lịch sử giữ K tin gần nhất
    - **Property 38: Cắt lịch sử giữ đúng K tin gần nhất**
    - **Validates: Requirements 9.1**

  - [ ]* 10.4 Viết property test cho thứ tự ba phần của prompt
    - **Property 39: Prompt dựng đúng thứ tự ba phần**
    - **Validates: Requirements 9.3**

  - [ ]* 10.5 Viết property test cho fallback context cắt bớt
    - **Property 40: Fallback context cắt bớt không vượt ngưỡng token**
    - **Validates: Requirements 9.4**

  - [ ]* 10.6 Viết property test cho tái sử dụng tóm tắt
    - **Property 41: Tóm tắt được tái sử dụng cho tới lần vượt ngưỡng kế tiếp**
    - **Validates: Requirements 9.6**

  - [ ]* 10.7 Viết unit test cho enqueue không block main thread
    - Xác nhận thao tác enqueue hoàn tất <=100ms và không chặn luồng chính
    - _Requirements: 9.2_

- [~] 11. Checkpoint - Đảm bảo tất cả test qua
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Triển khai Prompt_Compressor
  - [x] 12.1 Triển khai nén heuristic
    - Viết `compress_heuristic`: thu gọn khoảng trắng liên tiếp thành 1, trim đầu/cuối, chuẩn hóa JSON/Markdown; GIỮ NGUYÊN nội dung trong code block và chuỗi trong dấu ngoặc kép
    - _Requirements: 8.1, 8.2_

  - [x] 12.2 Triển khai nén sâu và cơ chế fail-safe
    - Viết `compress(deep, has_gpu, timeout_s=5)`: LLMLingua khi deep+GPU (>=50% token gốc); lỗi/timeout/vượt ngưỡng an toàn -> trả prompt gốc; ghi metrics token trước/sau/tỷ lệ
    - _Requirements: 8.3, 8.4, 8.5, 8.6, 8.7_

  - [ ]* 12.3 Viết property test cho nén heuristic loại khoảng trắng thừa
    - **Property 33: Nén heuristic loại bỏ khoảng trắng thừa ngoài vùng bảo vệ**
    - **Validates: Requirements 8.1**

  - [ ]* 12.4 Viết property test cho bảo toàn vùng được bảo vệ
    - **Property 34: Nén bảo toàn nguyên vẹn vùng được bảo vệ**
    - **Validates: Requirements 8.2**

  - [ ]* 12.5 Viết property test cho ngưỡng an toàn tỷ lệ token khi nén sâu
    - **Property 35: Nén sâu giữ ngưỡng an toàn tỷ lệ token**
    - **Validates: Requirements 8.3**

  - [ ]* 12.6 Viết property test cho fail-safe trả prompt gốc
    - **Property 36: Nén fail-safe trả prompt gốc khi lỗi hoặc vượt ngưỡng an toàn**
    - **Validates: Requirements 8.5, 8.6**

  - [ ]* 12.7 Viết property test cho ghi nhận metric token
    - **Property 37: Nén ghi nhận metric token trước/sau/tỷ lệ**
    - **Validates: Requirements 8.4**

- [ ] 13. Triển khai Router (rate-limit-aware + fallback)
  - [x] 13.1 Triển khai theo dõi trạng thái rate limit
    - Viết `on_response_headers` (cập nhật remaining_requests/tokens <=1s), `on_request_sent` (giảm 1, không âm), `on_rate_limited` (cooldown + remaining=0); khởi tạo trạng thái bằng hạn mức cấu hình
    - _Requirements: 3.1, 3.2, 3.3, 3.6, 3.7_

  - [x] 13.2 Triển khai chọn Provider_Key
    - Viết `select_key`: loại key cooldown/remaining==0, chọn hạn mức khả dụng cao nhất, tie-break `registration_order` nhỏ nhất, trả None (kích hoạt fallback) khi không còn ứng viên
    - _Requirements: 3.4, 3.5_

  - [-] 13.3 Triển khai Fallback_Executor
    - Viết `execute_with_fallback`: thử tuần tự theo thứ tự khai báo, retry với 429/5xx/timeout(30s)/lỗi mạng, dừng khi 2xx, giới hạn max_retries [1..10] default 3, cạn danh sách -> 502, không có fallback -> lỗi gốc không retry
    - _Requirements: 4.2, 4.3, 4.4, 4.5, 4.6, 4.7_

  - [ ]* 13.4 Viết property test cho khởi tạo hạn mức
    - **Property 10: Trạng thái hạn mức khởi tạo bằng cấu hình**
    - **Validates: Requirements 3.1**

  - [ ]* 13.5 Viết property test cho cập nhật hạn mức từ header
    - **Property 11: Cập nhật hạn mức khớp giá trị header**
    - **Validates: Requirements 3.2**

  - [ ]* 13.6 Viết property test cho giảm hạn mức không âm
    - **Property 12: Giảm hạn mức khi gửi request không âm**
    - **Validates: Requirements 3.3**

  - [ ]* 13.7 Viết property test cho chọn key theo hạn mức + tie-break
    - **Property 13: Chọn Provider_Key theo hạn mức cao nhất với tie-break xác định**
    - **Validates: Requirements 3.4**

  - [ ]* 13.8 Viết property test cho kích hoạt fallback khi cạn ứng viên
    - **Property 14: Không còn ứng viên khả dụng thì kích hoạt fallback**
    - **Validates: Requirements 3.5**

  - [ ]* 13.9 Viết property test cho cooldown khi lỗi 429
    - **Property 15: Lỗi 429 đưa key vào cooldown và đặt hạn mức về 0**
    - **Validates: Requirements 3.6, 3.7**

  - [ ]* 13.10 Viết property test cho fallback thử tuần tự
    - **Property 16: Fallback thử tuần tự đúng thứ tự tới khi thành công hoặc cạn**
    - **Validates: Requirements 4.2, 4.3, 4.4**

  - [ ]* 13.11 Viết property test cho cạn fallback trả 502
    - **Property 17: Cạn fallback trả 502**
    - **Validates: Requirements 4.5**

  - [ ]* 13.12 Viết property test cho giới hạn số lần thử
    - **Property 18: Số lần thử fallback không vượt giới hạn cấu hình**
    - **Validates: Requirements 4.6**

  - [ ]* 13.13 Viết property test cho không có fallback trả lỗi gốc
    - **Property 19: Không có fallback thì trả lỗi gốc mà không thử lại**
    - **Validates: Requirements 4.7**

- [~] 14. Checkpoint - Đảm bảo tất cả test qua
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. Triển khai Streaming_Handler
  - [x] 15.1 Triển khai Streaming_Handler (SSE)
    - Trả `Content-Type: text/event-stream`, chuyển tiếp chunk đúng thứ tự không thay đổi/gộp, gửi `data: [DONE]` khi kết thúc bình thường; xử lý timeout chunk đầu 30s, gián đoạn 60s, client disconnect hủy upstream <=5s (chunk lỗi, không gửi [DONE])
    - _Requirements: 1.5, 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_

  - [ ]* 15.2 Viết property test cho định dạng SSE
    - **Property 25: Streaming trả SSE đúng định dạng**
    - **Validates: Requirements 1.5, 6.1**

  - [ ]* 15.3 Viết property test cho chuyển tiếp chunk bảo toàn thứ tự
    - **Property 26: Streaming chuyển tiếp chunk bảo toàn thứ tự và nội dung**
    - **Validates: Requirements 6.2, 6.3**

  - [ ]* 15.4 Viết edge-case test cho timeout và gián đoạn luồng
    - Timeout chunk đầu 30s (R6.4), gián đoạn giữa chunk 60s (R6.5), client disconnect hủy upstream <=5s (R6.6)
    - _Requirements: 6.4, 6.5, 6.6_

- [x] 16. Triển khai Observability_Service
  - [x] 16.1 Triển khai Observability_Service metrics
    - Viết `inc_cache`, `inc_provider_429`, `add_tokens_saved`, `observe_latency`, `render_prometheus` (exposition format <=1000ms); lỗi metric lẻ không chặn request (fail-open)
    - _Requirements: 7.9, 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 11.7_

  - [ ]* 16.2 Viết property test cho đếm cache hit/miss
    - **Property 48: Đếm cache hit/miss chính xác**
    - **Validates: Requirements 7.9, 11.2, 11.3**

  - [ ]* 16.3 Viết property test cho đếm lỗi 429 theo Provider
    - **Property 49: Đếm lỗi 429 theo Provider chính xác**
    - **Validates: Requirements 11.4**

  - [ ]* 16.4 Viết property test cho tokens_saved đơn điệu không giảm
    - **Property 50: tokens_saved đơn điệu không giảm và không âm**
    - **Validates: Requirements 11.5**

  - [ ]* 16.5 Viết property test cho ghi nhận latency
    - **Property 51: Ghi nhận latency cho mỗi request tới Provider**
    - **Validates: Requirements 11.6**

  - [ ]* 16.6 Viết property test cho fail-open khi lỗi metric
    - **Property 52: Lỗi cập nhật metric không gián đoạn request (fail-open)**
    - **Validates: Requirements 11.7**

  - [x] 16.7 Tạo tệp cấu hình Grafana Dashboard
    - Tạo file JSON dashboard hiển thị các metric ở tiêu chí 11.2–11.6
    - _Requirements: 11.8_

- [x] 17. Triển khai Alerting_Service
  - [x] 17.1 Triển khai Alerting_Service
    - Viết `evaluate` (alert khi error_rate>=ngưỡng trên >=20 request trong cửa sổ, tôn trọng cooldown), `send` (webhook <=10s, đủ trường, retry 3 lần cách 30s, log hết retry)
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5_

  - [ ]* 17.2 Viết property test cho quyết định cảnh báo
    - **Property 53: Quyết định cảnh báo theo ngưỡng và điều kiện tối thiểu**
    - **Validates: Requirements 12.1, 12.5**

  - [ ]* 17.3 Viết property test cho nội dung cảnh báo
    - **Property 54: Nội dung cảnh báo đủ trường bắt buộc**
    - **Validates: Requirements 12.2**

  - [ ]* 17.4 Viết property test cho giới hạn số lần thử gửi webhook
    - **Property 55: Số lần thử gửi webhook không vượt giới hạn cấu hình**
    - **Validates: Requirements 12.3**

- [x] 18. Triển khai Health_Service và đóng gói Docker
  - [x] 18.1 Triển khai Health_Service và endpoint /health
    - Viết `GET /health` trả trong <=2s trạng thái "sẵn sàng"/"không sẵn sàng" kèm danh sách phụ thuộc lỗi (API_Gateway, Redis, Vector_DB, message broker)
    - _Requirements: 13.5, 14.6_

  - [ ]* 18.2 Viết property test cho trạng thái /health
    - **Property 57: Trạng thái /health phản ánh đúng phụ thuộc**
    - **Validates: Requirements 13.5, 14.6**

  - [x] 18.3 Tạo docker-compose.yml và Dockerfile
    - Khai báo 4 dịch vụ (API_Gateway, Redis, Vector_DB, message broker) với tên/image, volume bền vững cho Redis và Qdrant, healthcheck + depends_on, restart policy tối đa 3 lần
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5_

  - [ ]* 18.4 Viết integration/smoke test cho đóng gói Docker
    - `docker compose up` gateway sẵn sàng <=120s (R14.2), volume bền vững sau restart (R14.3), `/health` không sẵn sàng khi phụ thuộc lỗi (R14.6), smoke test docker-compose khai báo đủ dịch vụ/healthcheck/restart (R14.1, R14.4, R14.5)
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.6_

- [ ] 19. Tích hợp và nối pipeline
  - [~] 19.1 Nối toàn bộ pipeline request
    - Kết nối API_Gateway → Auth → Schema_Validator → Request_Collapser → Semantic_Cache → RAG_Plugin → Context_Worker → Prompt_Compressor → Router → Streaming_Handler theo thứ tự thiết kế; nối Observability và Alerting; mỗi bước bỏ qua khi không đủ điều kiện và chuyển tiếp nguyên vẹn
    - _Requirements: 1.4, 1.5, 2.5, 3.4, 4.2, 5.2, 6.1, 7.3, 8.1, 9.3, 10.4_

  - [ ]* 19.2 Viết integration test cho pipeline end-to-end
    - Kiểm thử luồng đầy đủ với Provider/Redis/Qdrant/RabbitMQ mock: cache hit path, cache miss + fallback path, streaming path, RAG path
    - _Requirements: 1.4, 5.2, 7.3, 10.4_

- [~] 20. Checkpoint cuối - Đảm bảo tất cả test qua
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Các task đánh dấu `*` là tùy chọn và có thể bỏ qua cho MVP nhanh. Đây là các sub-task kiểm thử (property/unit/integration/smoke) — không phải core implementation.
- Mỗi task tham chiếu cụ thể requirement clause để truy vết.
- Mỗi property test là một sub-task riêng, gắn số property và requirement mà nó kiểm chứng, chạy tối thiểu 100 iterations với Hypothesis và gắn comment `# Feature: cloak-gate, Property {number}: {property_text}`.
- Property test được đặt gần task triển khai tương ứng để bắt lỗi sớm.
- Các checkpoint đảm bảo kiểm chứng tăng dần trước khi sang nhóm thành phần kế tiếp.
- Mock các phụ thuộc ngoài (Provider HTTP, Redis, Qdrant, RabbitMQ) trong property tests để giữ chi phí thấp; dùng integration test cho hạ tầng thực.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "2.1", "3.1", "7.1", "16.1"] },
    { "id": 2, "tasks": ["1.3", "1.4", "1.5", "2.2", "2.3", "3.2", "3.3", "3.4", "4.1", "6.1", "7.2", "9.1", "10.1", "12.1", "13.1", "15.1", "16.2", "16.3", "16.4", "16.5", "16.6", "16.7", "17.1", "18.1", "18.3"] },
    { "id": 3, "tasks": ["4.2", "4.3", "4.4", "4.5", "4.6", "4.7", "6.2", "6.3", "6.4", "6.5", "6.6", "7.3", "7.4", "7.5", "7.6", "7.7", "7.8", "7.9", "9.2", "10.2", "12.2", "13.2", "15.2", "15.3", "15.4", "17.2", "17.3", "17.4", "18.2", "18.4"] },
    { "id": 4, "tasks": ["9.3", "9.4", "9.5", "9.6", "9.7", "9.8", "10.3", "10.4", "10.5", "10.6", "10.7", "12.3", "12.4", "12.5", "12.6", "12.7", "13.3"] },
    { "id": 5, "tasks": ["13.4", "13.5", "13.6", "13.7", "13.8", "13.9", "13.10", "13.11", "13.12", "13.13", "19.1"] },
    { "id": 6, "tasks": ["19.2"] }
  ]
}
```
