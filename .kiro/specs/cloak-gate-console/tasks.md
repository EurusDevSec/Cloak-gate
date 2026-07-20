# Implementation Plan: Cloak Gate Console

## Overview

Kế hoạch này chuyển thiết kế Cloak Gate Console thành các bước code tăng dần, không xâm lấn middleware hiện có trong `app/`. Backend (Console_Backend) là các module + router FastAPI Python 3.11 nhúng vào `app/`; frontend (Console) là ứng dụng React + TypeScript (Vite) + AWS Cloudscape.

Nguyên tắc thực thi:
- Mỗi bước xây trên bước trước và kết thúc bằng việc nối (wiring) vào hệ thống — không để code mồ côi.
- Backend tái dùng dữ liệu thật của các thành phần Cloak_Gate (`CacheResult.similarity`, `CompressResult.ratio`, `ProviderKeyState.available_score()`, metric `tokens_saved`); không sinh số liệu giả.
- Property test dùng **Hypothesis** (`@settings(max_examples=100)`), mỗi test gắn comment **Feature: cloak-gate-console, Property {N}: {text}**. Mỗi property (1–36) hiện thực bằng ĐÚNG MỘT property test.
- Sub-task gắn `*` là test tùy chọn (unit / property / integration) và có thể bỏ qua cho MVP.

## Tasks

- [x] 1. Thiết lập module Console_Backend và các data model lõi
  - Tạo package `app/console/` (hoặc tương đương) với `__init__.py` và các module con: `models.py`, `trace.py`, `settings.py`, `comparison.py`, `stress.py`, `quality.py`, `savings.py`, `api.py`.
  - Định nghĩa các dataclass theo phần Data Models của design: `StageRecord`, `TraceSummary`, `DecisionTrace`, `RequestOverrides`, `ProviderKeyEntry`, `ProviderProfile`, `MaskedKeyView`, `ProviderProfileView`, `ModeMetrics`, `ComparisonResult`, `StressModeSummary`, `StressTestReport`, `SavingsBySource`, `SavingsSummary`.
  - Thêm phụ thuộc dev `hypothesis` và (nếu chưa có) `cryptography` cho Secret_Store vào `requirements-dev.txt` / `requirements.txt`.
  - _Requirements: 1.2, 1.3, 1.5, 1.6, 1.7, 1.9, 1.10, 5.2, 7.3, 8.1, 8.3, 9.2, 13.1, 15.1_

- [x] 2. Hiện thực Secret_Redactor (che bí mật trong trace/log)
  - [x] 2.1 Viết class `SecretRedactor` với `redact(payload, known_secrets)`
    - Hai chiến lược: so khớp danh sách secret đã biết từ SecretManager và regex mẫu key phổ biến (`sk-...`, `AIza...`).
    - Không bao giờ ném lỗi hay từ chối payload; loại trừ stack trace/cấu hình nội bộ khỏi trace.
    - _Requirements: 3.1, 3.2, 3.3, 3.5, 9.4, 15.3_
  - [ ]* 2.2 Viết property test cho Secret_Redactor loại bỏ mọi giá trị key
    - **Property 9: Redaction loại bỏ mọi giá trị Provider_Key khỏi đầu ra**
    - **Validates: Requirements 3.1, 3.2, 3.3, 9.4, 15.3**
  - [ ]* 2.3 Viết property test cho Secret_Redactor không bao giờ từ chối trace
    - **Property 10: Redaction không bao giờ từ chối trace**
    - **Validates: Requirements 3.4**

- [x] 3. Hiện thực Trace_Store (lưu trữ + retention + cách ly tenant)
  - [x] 3.1 Viết class `TraceStore` với `put(trace, retention_s)` và `get(request_id, tenant_id)`
    - Redis (tái dùng instance cache) + fallback in-memory; khóa mang tiền tố tenant.
    - Retention mặc định 86400s (`trace_retention_s`); trace quá hạn bị loại khỏi truy vấn (so `now - created_at >= retention_s`) nhưng KHÔNG xóa vật lý.
    - _Requirements: 2.2, 2.4, 2.5_
  - [ ]* 3.2 Viết property test round-trip lưu/đọc trong tenant và trong hạn retention
    - **Property 5: Store/Get Decision_Trace là round-trip trong cùng Tenant và trong hạn retention**
    - **Validates: Requirements 2.2**
  - [ ]* 3.3 Viết property test cách ly tenant khi truy vấn trace
    - **Property 7: Cách ly Tenant khi truy vấn trace**
    - **Validates: Requirements 2.5**

- [x] 4. Hiện thực Trace_Recorder và nối hook vào pipeline
  - [x] 4.1 Viết class `TraceRecorder` (`start`, `record_stage`, `finalize`)
    - Lắp ráp `DecisionTrace` từ đối tượng kết quả thật từng stage; chỉ nhận `key_id` (không nhận giá trị key).
    - `finalize` chạy Secret_Redactor rồi lưu vào Trace_Store; bọc lỗi lưu trữ (fail-safe) để không gián đoạn request chính.
    - Áp quy tắc hit: `similarity >= threshold` → `"hit"` (kể cả 0.0/0.0); `ratio == 0.0` khi nén thất bại/0 token.
    - _Requirements: 1.1, 1.4, 1.8, 1.11, 2.6, 3.1_
  - [x] 4.2 Gắn Trace_Recorder vào `CloakGatePipeline` dạng hook/observer tùy chọn
    - Inject qua constructor; khi không bật, pipeline chạy y như cũ (không đổi hành vi mặc định).
    - Phát `record_stage` sau mỗi stage (collapser, cache, RAG, context, compressor, router) với số liệu thật; gọi `finalize` sau khi hoàn tất request, không chặn luồng chính.
    - Đính `x-request-id` (đã có middleware) và ghi summary (`provider_calls`, `estimated_cost_usd`, `latency_ms`).
    - _Requirements: 1.1, 1.2, 1.3, 1.5, 1.6, 1.7, 1.9, 1.10, 1.11, 1.12, 2.1, 15.5_
  - [ ]* 4.3 Viết property test Decision_Trace tồn tại và mang đúng Request_Id
    - **Property 1: Decision_Trace luôn tồn tại và mang đúng Request_Id**
    - **Validates: Requirements 1.1, 2.1**
  - [ ]* 4.4 Viết property test bất biến cấu trúc và miền giá trị Decision_Trace
    - **Property 2: Bất biến cấu trúc và miền giá trị của Decision_Trace**
    - **Validates: Requirements 1.2, 1.3, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10**
  - [ ]* 4.5 Viết property test mọi stage skipped đều có lý do
    - **Property 3: Mọi stage bị bỏ qua đều có lý do cụ thể**
    - **Validates: Requirements 1.12**
  - [ ]* 4.6 Viết property test quyết định Cache_Hit theo ngưỡng cosine
    - **Property 4: Quyết định Cache_Hit theo ngưỡng cosine**
    - **Validates: Requirements 1.4**
  - [ ]* 4.7 Viết property test lỗi ghi trace không gián đoạn request chính
    - **Property 8: Lỗi ghi trace không gián đoạn request chính**
    - **Validates: Requirements 2.6**
  - [ ]* 4.8 Viết property test không xâm lấn hành vi pipeline mặc định
    - **Property 36: Không xâm lấn hành vi pipeline mặc định**
    - **Validates: Requirements 15.5**

- [x] 5. Hiện thực Trace_API (`GET /v1/trace/{request_id}`)
  - [x] 5.1 Viết endpoint trace trả `DecisionTrace` JSON, yêu cầu Virtual_Key
    - 200 khi hợp lệ (đã che bí mật); 404 qua `Error_Mapper` (`not_found_error`) khi không tồn tại/quá hạn hoặc thuộc tenant khác.
    - _Requirements: 2.2, 2.3, 2.4, 2.5, 11.1_
  - [ ]* 5.2 Viết property test trace không tồn tại/quá hạn trả 404
    - **Property 6: Trace không tồn tại hoặc quá hạn trả về 404**
    - **Validates: Requirements 2.3, 2.4**

- [x] 6. Hiện thực Mode_Resolver và tích hợp Baseline_Mode vào pipeline
  - [x] 6.1 Viết `RequestOverrides` và `ModeResolver.resolve(headers, body)`
    - `baseline` khi header `X-Cloak-Mode == "baseline"` hoặc `body.cloak_baseline == true`; ngược lại `optimized` với overrides rỗng.
    - `RequestOverrides.baseline()` tắt cả năm tối ưu.
    - _Requirements: 4.5_
  - [x] 6.2 Cho pipeline đọc `RequestOverrides` theo phạm vi request
    - Mỗi stage kiểm cờ tương ứng trước khi chạy; Baseline tắt cache/collapser/compressor/context/RAG và KHÔNG tham vấn/ghi Semantic_Cache.
    - Không mutate `Config` toàn cục; giữ nguyên xác thực Virtual_Key; ghi mỗi stage tối ưu là `skipped` reason `"baseline mode"`.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.6, 15.5_
  - [ ]* 6.3 Viết property test phân giải chế độ theo cờ request
    - **Property 13: Phân giải chế độ theo cờ request**
    - **Validates: Requirements 4.5**
  - [ ]* 6.4 Viết property test Baseline_Mode tắt toàn bộ tối ưu và ghi lý do đồng nhất
    - **Property 11: Baseline_Mode tắt toàn bộ tối ưu và ghi lý do đồng nhất**
    - **Validates: Requirements 4.1, 4.2, 4.4**
  - [ ]* 6.5 Viết property test Baseline_Mode không thay đổi cấu hình toàn cục
    - **Property 12: Baseline_Mode không làm thay đổi cấu hình toàn cục**
    - **Validates: Requirements 4.3**
  - [ ]* 6.6 Viết property test Baseline_Mode giữ nguyên yêu cầu xác thực
    - **Property 14: Baseline_Mode giữ nguyên yêu cầu xác thực**
    - **Validates: Requirements 4.6**

- [x] 7. Hiện thực Quality_Scorer
  - [x] 7.1 Viết class `QualityScorer` với `score_cosine` và `score_llm_judge`
    - Cosine dùng Embedding_Engine cục bộ, ánh xạ [-1,1] → [0,1] bằng `(c+1)/2` rồi kẹp biên; LLM-judge chuẩn hóa về [0,1].
    - Trả `None` khi không tính được (để Console hiển thị "chưa có điểm chất lượng").
    - _Requirements: 6.2, 6.3, 6.4, 6.5_
  - [ ]* 7.2 Viết property test Quality_Score luôn chuẩn hóa trong [0.0, 1.0]
    - **Property 19: Quality_Score luôn chuẩn hóa trong [0.0, 1.0]**
    - **Validates: Requirements 6.2, 6.4**

- [x] 8. Hiện thực Comparison_Engine
  - [x] 8.1 Viết `ComparisonEngine.run(request_body, tenant, iterations, timeout_s)`
    - Chạy request R lần ở Baseline_Mode và R lần ở Optimized_Mode qua pipeline in-process; đọc số liệu từ Decision_Trace thật.
    - Tổng hợp p50/p95 latency, prompt_tokens, cost, provider_calls, success_rate, số 429; tính `delta = optimized - baseline`; đính Quality_Score khi cả hai chế độ thành công; chế độ timeout/lỗi → `failed` + `failure_reason`, bỏ Quality_Score.
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6_
  - [ ]* 8.2 Viết property test Comparison_Run thực thi đúng số lần mỗi chế độ
    - **Property 15: Comparison_Run thực thi đúng số lần mỗi chế độ**
    - **Validates: Requirements 5.1**
  - [ ]* 8.3 Viết property test miền giá trị metric per-mode hợp lệ
    - **Property 16: Miền giá trị metric per-mode hợp lệ**
    - **Validates: Requirements 5.2, 7.3**
  - [ ]* 8.4 Viết property test delta bằng hiệu Optimized trừ Baseline
    - **Property 17: Delta bằng hiệu Optimized trừ Baseline**
    - **Validates: Requirements 5.3**
  - [ ]* 8.5 Viết property test điều kiện đính kèm Quality_Score cho Comparison_Run
    - **Property 18: Điều kiện đính kèm Quality_Score cho Comparison_Run**
    - **Validates: Requirements 5.4, 5.6**

- [x] 9. Hiện thực Stress_Test_Runner
  - [x] 9.1 Viết `StressTestRunner.run(...)` và `cancel(handle)`
    - Xác thực tham số: `N` nguyên dương, `duplicate_ratio` ∈ [0.0,1.0], `concurrency` nguyên dương.
    - Bắn N request Baseline (một key) và N request Optimized (nhiều key + routing/fallback) với giới hạn `concurrency`; phát tiến độ `completed/N`; đọc số liệu từ trace thật; hỗ trợ hủy giữa chừng (dừng phát request mới, báo cáo `completed`).
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6_
  - [ ]* 9.2 Viết property test tham số Stress_Test được xác thực theo miền
    - **Property 21: Tham số Stress_Test được xác thực theo miền**
    - **Validates: Requirements 7.1**
  - [ ]* 9.3 Viết property test Stress_Test phát đúng số request cho mỗi chế độ
    - **Property 22: Stress_Test phát đúng số request cho mỗi chế độ**
    - **Validates: Requirements 7.2**
  - [ ]* 9.4 Viết property test tiến độ Stress_Test bị chặn và đơn điệu
    - **Property 23: Tiến độ Stress_Test bị chặn và đơn điệu**
    - **Validates: Requirements 7.5**
  - [ ]* 9.5 Viết property test hủy Stress_Test dừng phát request mới
    - **Property 24: Hủy Stress_Test dừng phát request mới**
    - **Validates: Requirements 7.6**

- [x] 10. Hiện thực Settings_Service và Secret_Store
  - [x] 10.1 Viết class `SecretStore` (`encrypt_and_put`, `decrypt_in_memory`)
    - Mã hóa at rest (Fernet/AES-GCM); giải mã chỉ trong bộ nhớ server; cấu trúc lưu sẵn sàng cô lập theo tenant về sau; không nhúng key trong mã nguồn.
    - _Requirements: 9.1, 9.5, 9.6, 9.7_
  - [ ]* 10.2 Viết property test round-trip mã hóa Provider_Key at rest
    - **Property 28: Round-trip mã hóa Provider_Key at rest**
    - **Validates: Requirements 9.1**
  - [x] 10.3 Viết class `SettingsService` (`save_profile`, `get_profile_masked`)
    - Kiểm trường bắt buộc; thiếu → từ chối, không ghi key nào. `base_url` sai định dạng vẫn lưu. Ghi cấu hình + key mã hóa vào Secret_Store rồi reload Router (không restart). Trả profile dạng che `••••abcd`; không truyền key đầy đủ về client; không log key đầy đủ.
    - _Requirements: 8.1, 8.3, 8.4, 8.5, 8.6, 8.7, 9.2, 9.3, 9.4_
  - [ ]* 10.4 Viết property test round-trip lưu/đọc Provider_Profile (không gồm giá trị key)
    - **Property 25: Round-trip lưu/đọc Provider_Profile (không gồm giá trị key)**
    - **Validates: Requirements 8.1, 8.3**
  - [ ]* 10.5 Viết property test thiếu trường bắt buộc thì từ chối và không ghi key
    - **Property 26: Thiếu trường bắt buộc thì từ chối và không ghi key**
    - **Validates: Requirements 8.5**
  - [ ]* 10.6 Viết property test base_url sai định dạng vẫn được lưu khi đủ trường
    - **Property 27: base_url sai định dạng vẫn được lưu khi đủ trường**
    - **Validates: Requirements 8.6**
  - [ ]* 10.7 Viết property test hiển thị key luôn được che
    - **Property 29: Hiển thị key luôn được che**
    - **Validates: Requirements 9.2**
  - [ ]* 10.8 Viết unit/integration test provider cụ thể và reload Router
    - Gemini/DeepSeek/Qwen/GLM với `base_url` tương ứng (R8.2); ghi cấu hình + reload Router dùng ngay không restart (R8.4, R8.7); cho phép giá trị key đầy đủ trong lúc nhập trước khi submit (R9.3).
    - _Requirements: 8.2, 8.4, 8.7, 9.3_

- [x] 11. Hiện thực Applicability_Evaluator
  - [x] 11.1 Viết `ApplicabilityEvaluator.cache_applicable(temperature)`
    - CHỈ dựa trên `temperature`: `> 0` → không áp dụng (Semantic_Cache, Request_Collapser) kèm reason "kết quả không xác định"; `== 0` → áp dụng, bất kể nguồn không xác định khác.
    - _Requirements: 14.1, 14.2_
  - [ ]* 11.2 Viết property test khả năng áp dụng chỉ phụ thuộc temperature
    - **Property 33: Khả năng áp dụng chỉ phụ thuộc temperature**
    - **Validates: Requirements 14.1, 14.2**

- [x] 12. Hiện thực Savings_Aggregator và view-model logic
  - [x] 12.1 Viết `SavingsAggregator` tổng hợp tiết kiệm từ trace trong cửa sổ thời gian
    - Cộng dồn token/chi phí tiết kiệm; phân tách theo nguồn (cache hit / nén prompt) khớp metric Observability; kỹ thuật không tạo tiết kiệm → 0 kèm `not_applicable_reason`; đính `source_request_ids` truy vết về trace thật; empty/error state khi thiếu dữ liệu thật.
    - _Requirements: 13.1, 13.2, 13.4, 13.5, 13.6, 14.4, 14.5_
  - [ ]* 12.2 Viết property test tổng hợp tiết kiệm bằng cộng dồn trace trong cửa sổ
    - **Property 31: Tổng hợp tiết kiệm bằng cộng dồn trace trong cửa sổ**
    - **Validates: Requirements 13.1, 13.2**
  - [ ]* 12.3 Viết property test kỹ thuật không tạo tiết kiệm hiển thị 0 kèm lý do
    - **Property 32: Kỹ thuật không tạo tiết kiệm hiển thị 0 kèm lý do**
    - **Validates: Requirements 13.4, 14.4**
  - [ ]* 12.4 Viết property test mỗi giá trị lợi ích truy vết được về trace nguồn
    - **Property 34: Mỗi giá trị lợi ích truy vết được về trace nguồn**
    - **Validates: Requirements 14.5**
  - [x] 12.5 Viết view-model builder cho hiển thị tiết kiệm+chất lượng và trực quan hóa trace
    - Mọi view-model tiết kiệm luôn kèm chỉ báo chất lượng (số hoặc "chưa có điểm chất lượng"), không ẩn số tiết kiệm.
    - View-model trace hiển thị stage theo đúng thứ tự pipeline, số liệu bằng đúng giá trị lưu trong trace, không thêm số liệu không có nguồn.
    - _Requirements: 6.1, 6.5, 6.6, 11.1, 11.4, 11.5, 12.5, 13.3_
  - [ ]* 12.6 Viết property test tiết kiệm luôn đi kèm chỉ báo chất lượng
    - **Property 20: Tiết kiệm luôn đi kèm chỉ báo chất lượng**
    - **Validates: Requirements 6.1, 6.5, 6.6, 12.5, 13.3**
  - [ ]* 12.7 Viết property test hiển thị số liệu trace trung thực
    - **Property 30: Hiển thị số liệu trace trung thực**
    - **Validates: Requirements 11.1, 11.4, 11.5**

- [x] 13. Nối Console_Backend router vào ứng dụng FastAPI
  - [x] 13.1 Đăng ký các router Console_Backend qua `create_app(...)`
    - Comparison_API (Playground/Comparison_Run), StressTest_API (kèm hủy + tiến độ), Settings_API (Provider/Key), Savings endpoint; mọi phản hồi lỗi đi qua `Error_Mapper` (định dạng lỗi OpenAI, che key); không đổi hành vi các route `/v1/*` hiện có.
    - _Requirements: 5.1, 7.5, 7.6, 8.1, 10.5, 13.1, 15.1, 15.4, 15.5_
  - [ ]* 13.2 Viết property test mọi phản hồi lỗi của Console_Backend dùng định dạng lỗi OpenAI
    - **Property 35: Mọi phản hồi lỗi của Console_Backend dùng định dạng lỗi OpenAI**
    - **Validates: Requirements 15.4, 10.5**
  - [ ]* 13.3 Viết integration test round-trip end-to-end
    - Gửi `POST /v1/chat/completions` (mock LiteLLM), đọc `x-request-id`, `GET /v1/trace/{id}`, xác nhận số liệu bắt nguồn từ `CacheResult`/`CompressResult`/`ProviderKeyState`/Observability thật; Comparison_Run và Stress_Test in-process.
    - _Requirements: 1.11, 5.5, 7.4, 13.5, 15.2_

- [x] 14. Checkpoint - Đảm bảo toàn bộ backend test pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. Thiết lập Console frontend (React + TypeScript (Vite) + Cloudscape)
  - [x] 15.1 Scaffold ứng dụng Console và tích hợp docker compose
    - Khởi tạo React + TypeScript bằng Vite + AWS Cloudscape Design System; thêm service Console vào `docker-compose.yml` để `docker compose up` chạy cùng ngăn xếp và kết nối Console_Backend.
    - _Requirements: 10.1, 10.4_
  - [x] 15.2 Viết lớp API client gọi Console_Backend
    - Client gọi trace/comparison/stress/settings/savings; chỉ hiển thị dữ liệu từ backend, trạng thái loading khi chờ, không sinh dữ liệu giả; lỗi backend không lộ giá trị key.
    - _Requirements: 10.3, 10.5, 10.6_

- [x] 16. Hiện thực các trang Console và nối vào backend
  - [x] 16.1 Viết Trace page
    - Chọn Request_Id → `GET /v1/trace/{id}`; vẽ stage theo thứ tự xử lý; phân biệt trực quan applied vs skipped; hiển thị reason kể cả khi trace mâu thuẫn; số liệu bằng đúng giá trị trace.
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5, 14.3_
  - [x] 16.2 Viết Playground page
    - Gửi prompt → Comparison_Run; hiển thị hai câu trả lời cạnh nhau; hiển thị Decision_Trace + delta metrics + Quality_Score; một chế độ lỗi vẫn hiển thị chế độ còn lại; token tiết kiệm kèm chỉ báo chất lượng.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5_
  - [x] 16.3 Viết Stress_Test page
    - Cấu hình N/`duplicate_ratio`/`concurrency`; hiển thị tiến độ `completed/N` theo thời gian; hỗ trợ hủy; hiển thị kết quả hai chế độ (success_rate, số 429, thời gian, token tiết kiệm, cost, Quality_Score).
    - _Requirements: 7.5, 7.6_
  - [x] 16.4 Viết Savings_Dashboard page
    - Tổng token/chi phí tiết kiệm theo khoảng thời gian; phân tách theo nguồn; Quality_Score tổng hợp; 0 kèm lý do khi không áp dụng; dẫn dắt giá trị bằng routing+fallback cho workload sáng tạo; empty/error state khi thiếu dữ liệu thật; bổ trợ (không lặp) Grafana.
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.6, 14.3, 14.4, 14.5, 10.6_
  - [x] 16.5 Viết Settings page
    - Quản lý Provider_Profile và key; nhập mới hiển thị đầy đủ khi gõ, sau lưu chỉ hiển thị che `••••abcd`; lỗi không lộ giá trị key.
    - _Requirements: 8.1, 9.2, 9.3, 10.5_
  - [ ]* 16.6 Viết snapshot/component test cho Console
    - Loading khi chờ backend + không render dữ liệu tự sinh (R10.3); lỗi không lộ key (R10.5); phân biệt applied/skipped (R11.2); hai câu trả lời cạnh nhau (R12.2).
    - _Requirements: 10.2, 10.3, 10.5, 11.2, 12.2_
  - [ ]* 16.7 Viết smoke test `docker compose up`
    - Console khởi động và kết nối Console_Backend; sự hiện diện các route trang; ngăn xếp React + TypeScript (Vite) + Cloudscape.
    - _Requirements: 10.1, 10.2, 10.4_

- [x] 17. Checkpoint cuối - Đảm bảo toàn bộ test pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Sub-task gắn `*` là tùy chọn (unit/property/integration test) và có thể bỏ qua cho MVP nhanh; task lõi không bao giờ gắn `*`.
- Mỗi task tham chiếu requirement cụ thể để truy vết.
- Property test (Hypothesis, ≥100 vòng) ánh xạ 1–1 với 36 Correctness Properties trong design; đặt gần code hiện thực để bắt lỗi sớm.
- Các ràng buộc nguyên tắc/nguồn gốc/hạ tầng (R1.11, R5.5, R6.3, R7.4, R9.5–9.7, R10.1, R10.4, R10.6, R13.5, R14.3, R15.1, R15.2) được kiểm bằng smoke/review/integration test, không phải property test.
- Backend nhúng trong `app/`, không viết lại middleware; frontend chỉ hiển thị dữ liệu backend.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "3.1", "6.1", "7.1", "11.1", "10.1", "15.1"] },
    { "id": 2, "tasks": ["2.2", "2.3", "3.2", "3.3", "6.3", "7.2", "11.2", "10.2", "4.1", "10.3", "15.2"] },
    { "id": 3, "tasks": ["4.2", "5.1", "10.4", "10.5", "10.6", "10.7", "10.8"] },
    { "id": 4, "tasks": ["6.2", "4.3", "4.4", "4.5", "4.6", "4.7", "4.8", "5.2", "12.1"] },
    { "id": 5, "tasks": ["6.4", "6.5", "6.6", "8.1", "9.1", "12.2", "12.3", "12.4", "12.5"] },
    { "id": 6, "tasks": ["8.2", "8.3", "8.4", "8.5", "9.2", "9.3", "9.4", "9.5", "12.6", "12.7", "13.1"] },
    { "id": 7, "tasks": ["13.2", "13.3", "16.1", "16.2", "16.3", "16.4", "16.5"] },
    { "id": 8, "tasks": ["16.6", "16.7"] }
  ]
}
```
