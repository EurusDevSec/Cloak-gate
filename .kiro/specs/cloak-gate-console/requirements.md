# Requirements Document

## Introduction

**Cloak Gate Console** là một tính năng đồng hành (companion feature) của middleware **Cloak Gate** (xem `.kiro/specs/cloak-gate/`). Cloak Gate là middleware tương thích chuẩn OpenAI (Python 3.11 + FastAPI + LiteLLM) đứng giữa ứng dụng và các Provider LLM, cung cấp định tuyến nhận biết rate-limit, fallback động giữa các key, gộp request, semantic cache, nén prompt, quản trị ngữ cảnh, RAG, observability và alerting.

Vấn đề cần giải quyết: hiện tại Cloak Gate hoạt động như một "hộp đen" (blackbox). Người dùng (một lập trình viên đơn lẻ, ưu tiên self-hosted, có thể mở rộng public/SaaS về sau) không nhìn thấy và không đo được từng kỹ thuật tối ưu đang làm việc như thế nào, cũng như không chứng minh được giá trị của Cloak Gate so với việc cắm thẳng một API key LLM (vốn dễ dính rate limit / 429 / cạn token). Hai use case thực tế thúc đẩy tính năng này: (1) một web app chăm sóc fanpage sinh nội dung hàng loạt qua Gemini, và (2) một nền tảng học lập trình sinh nhiều bài tập cá nhân hóa qua Gemini. Cả hai đều gặp 429 / cạn token khi sinh nội dung số lượng lớn.

Cloak Gate Console biến hộp đen thành **hộp kính (glassbox)** bằng cách:
- Phơi bày một **Decision_Trace** có cấu trúc cho từng request: giai đoạn nào của pipeline đã chạy, giai đoạn nào bị bỏ qua, kèm lý do và số liệu thực.
- Cung cấp **Baseline_Mode** (bỏ qua mọi tối ưu) để so sánh A/B công bằng.
- Cung cấp **Comparison_Engine** và **Stress_Test** để đo và trình bày delta về độ trễ, token, chi phí, tỷ lệ thành công, số lỗi 429, kèm **Quality_Score** về chất lượng câu trả lời.
- Cung cấp **Console** (React + TypeScript + AWS Cloudscape) để trực quan hóa trace, chạy Playground so sánh, chạy demo tải, xem dashboard tiết kiệm/chất lượng, và quản lý provider/key.

Nguyên tắc thiết kế cốt lõi của tính năng này:
- **Trung thực về giá trị (honest value):** với các use case sinh nội dung sáng tạo (`temperature` > 0), semantic cache và request collapsing bị bỏ qua theo thiết kế (cloak-gate R7.6, R5.3). Do đó giá trị chính cho các use case này là **định tuyến nhận biết rate-limit + fallback** giữa nhiều free key, KHÔNG phải cache. Console phải dẫn dắt câu chuyện bằng routing + fallback và phải trình bày trung thực khi một kỹ thuật KHÔNG áp dụng (lợi ích bằng 0).
- **Tiết kiệm luôn đi kèm chất lượng:** nén/tóm tắt là thao tác mất mát (lossy). Mọi con số tiết kiệm token phải hiển thị cùng một chỉ báo chất lượng/độ trung thực (fidelity).
- **Dữ liệu thật, không bịa:** mọi trực quan hóa phải phát lại (replay) dữ liệu trace thực theo từng request, không dùng số liệu giả lập.
- **Bí mật là bí mật:** Provider_Key nhập qua UI phải được mã hóa khi lưu (at rest), không bao giờ trả về đầy đủ cho trình duyệt (che dạng `••••abcd`), và không bao giờ ghi log. Nguyên tắc này giữ nguyên tinh thần của cloak-gate R2.4 và R13.2, và được thiết kế để không cản trở việc siết bảo mật multi-tenant/SaaS về sau.

## Glossary

Các thuật ngữ dưới đây tái sử dụng từ spec `cloak-gate` và bổ sung thuật ngữ mới cho Console.

**Thuật ngữ tái sử dụng từ cloak-gate:**
- **Cloak_Gate**: Middleware lõi đã hiện thực trong `app/` (Router, Semantic_Cache, Prompt_Compressor, Request_Collapser, Context_Worker, RAG_Plugin, Observability_Service, Alerting_Service, Error_Mapper, Auth_Middleware, Config_Loader).
- **API_Gateway**: Thành phần FastAPI nhận request tương thích OpenAI.
- **Provider**: Nhà cung cấp LLM bên ngoài (Gemini, DeepSeek, Qwen, GLM/Zhipu, Groq, OpenAI...).
- **Provider_Key**: Khóa API gọi Provider, lưu phía server, KHÔNG lộ ra client.
- **Virtual_Key**: Khóa xác thực do Cloak_Gate cấp cho client.
- **Tenant**: Đơn vị cô lập dữ liệu, ánh xạ tới Virtual_Key.
- **Router**: Thành phần chọn Provider_Key theo rate-limit và thực thi fallback.
- **Semantic_Cache**, **Request_Collapser**, **Prompt_Compressor**, **Context_Worker**, **RAG_Plugin**: các thành phần tối ưu trong pipeline.
- **Observability_Service**: Thành phần thu thập/phơi bày metrics Prometheus.
- **Cache_Hit** / **Cache_Miss**: kết quả tra cứu Semantic_Cache.
- **Cosine_Similarity**: độ tương đồng cosine giữa hai vector, trong khoảng [-1, 1].

**Thuật ngữ mới của Cloak Gate Console:**
- **Console**: Ứng dụng web frontend (React + TypeScript + AWS Cloudscape Design System) để trực quan hóa và điều khiển tính năng.
- **Console_Backend**: Các endpoint FastAPI bổ sung trong `app/` phục vụ Console (trace, baseline, comparison, stress-test, settings).
- **Decision_Trace**: Bản ghi có cấu trúc cho một request, mô tả từng giai đoạn pipeline đã chạy hay bị bỏ qua kèm lý do và số liệu thực.
- **Request_Id**: Định danh duy nhất của một request, dùng để truy vấn Decision_Trace tương ứng (khớp cloak-gate R15.6).
- **Trace_Store**: Kho lưu trữ Decision_Trace có chính sách lưu giữ (retention).
- **Baseline_Mode**: Chế độ xử lý gửi thẳng request tới Provider với mọi tối ưu bị TẮT (không cache/nén/gộp/context/RAG), chọn theo từng request.
- **Optimized_Mode**: Chế độ xử lý mặc định của Cloak_Gate với các tối ưu được bật theo cấu hình.
- **Comparison_Run**: Một lần chạy cùng một request/workload qua cả Baseline_Mode và Optimized_Mode để so sánh.
- **Comparison_Engine**: Thành phần điều phối Comparison_Run và tính các delta metric.
- **Quality_Score**: Điểm đo chất lượng câu trả lời của Optimized_Mode so với Baseline_Mode (ví dụ điểm LLM-judge hoặc Cosine_Similarity giữa hai câu trả lời), giá trị chuẩn hóa trong khoảng [0.0, 1.0].
- **Quality_Scorer**: Thành phần tính Quality_Score.
- **Stress_Test**: Bài kiểm thử tải bắn N request (cấu hình được) ở Baseline_Mode (một key) so với Cloak_Gate (nhiều key, routing + fallback).
- **Stress_Test_Runner**: Thành phần thực thi Stress_Test và tổng hợp kết quả.
- **Settings_Service**: Thành phần backend quản lý Provider và Provider_Key nhập qua Console.
- **Secret_Store**: Kho lưu Provider_Key đã mã hóa at rest.
- **Provider_Profile**: Bản khai báo một Provider trong Settings gồm loại, `base_url`, danh sách key, hạn mức mỗi key và thứ tự fallback.
- **Savings_Dashboard**: Trang trong Console hiển thị tổng hợp tiết kiệm token/chi phí kèm chỉ báo chất lượng.
- **Playground**: Trang trong Console cho phép gửi một prompt và chạy Baseline_Mode vs Optimized_Mode song song.

## Requirements

### Requirement 1: Thu thập Decision Trace theo từng request

**User Story:** Là lập trình viên vận hành Cloak Gate, tôi muốn mỗi request tạo ra một bản ghi có cấu trúc về những gì pipeline đã làm, để tôi hiểu chính xác kỹ thuật nào đã chạy và tại sao.

#### Acceptance Criteria

1. WHEN API_Gateway hoàn tất xử lý một request nghiệp vụ, THE Console_Backend SHALL tạo một Decision_Trace gắn với Request_Id của request đó.
2. THE Decision_Trace SHALL ghi cho giai đoạn Request_Collapser một trong hai trạng thái "applied" hoặc "skipped" kèm một trường lý do (reason) dạng văn bản.
3. THE Decision_Trace SHALL ghi cho giai đoạn Semantic_Cache trạng thái "hit" hoặc "miss" hoặc "skipped", kèm giá trị Cosine_Similarity đo được, ngưỡng cấu hình đã dùng, và số token tiết kiệm được (`tokens_saved`) là số nguyên không âm.
4. WHERE Cosine_Similarity đo được lớn hơn hoặc bằng ngưỡng cấu hình, THE Decision_Trace SHALL ghi trạng thái "hit", kể cả trường hợp cả Cosine_Similarity và ngưỡng đều bằng 0.0.
5. THE Decision_Trace SHALL ghi cho giai đoạn RAG_Plugin trạng thái "applied" hoặc "skipped" và số đoạn (chunk) đã truy xuất là số nguyên không âm.
6. THE Decision_Trace SHALL ghi cho giai đoạn Context_Worker trạng thái đã tóm tắt hay chưa (summarized true/false) và số token đã cắt bớt (`tokens_trimmed`) là số nguyên không âm.
7. THE Decision_Trace SHALL ghi cho giai đoạn Prompt_Compressor số token trước nén, số token sau nén, tỷ lệ nén (`ratio`) trong khoảng (0.0, 1.0], và cờ đã dùng prompt gốc (`fell_back` true/false).
8. IF việc nén thất bại hoàn toàn hoặc tạo ra đầu ra bằng 0 token, THEN THE Decision_Trace SHALL ghi tỷ lệ nén (`ratio`) bằng 0.0, chấp nhận rằng giá trị này nằm ngoài khoảng (0.0, 1.0].
9. THE Decision_Trace SHALL ghi cho giai đoạn Router định danh key được chọn (`key_id`), lý do chọn (reason), và số lần thử fallback (`fallback_attempts`) là số nguyên không âm.
10. THE Decision_Trace SHALL ghi phần tổng hợp gồm số lần gọi Provider (`provider_calls`) là số nguyên không âm, chi phí ước tính bằng USD (`estimated_cost_usd`) là số thực không âm, và độ trễ đầu-cuối (`latency_ms`) là số thực không âm.
11. THE Decision_Trace SHALL lấy các giá trị số liệu từ dữ liệu thực do các thành phần Cloak_Gate sinh ra (ví dụ `CacheResult.similarity`, `CompressResult.ratio`, `ProviderKeyState.available_score`, các metric `tokens_saved` của Observability_Service) mà không sinh giá trị giả lập.
12. WHERE một giai đoạn pipeline bị bỏ qua, THE Decision_Trace SHALL ghi trạng thái "skipped" kèm lý do cụ thể (ví dụ `temperature > 0`, `stream = true`, tính năng bị tắt trong cấu hình).

### Requirement 2: Phơi bày Decision Trace qua API và chính sách lưu giữ

**User Story:** Là lập trình viên, tôi muốn truy xuất trace của một request theo định danh, để tôi kiểm tra và trực quan hóa quyết định của pipeline.

#### Acceptance Criteria

1. WHEN một request nghiệp vụ được xử lý, THE Console_Backend SHALL đính kèm Request_Id vào response trả về cho client dưới dạng một trường response hoặc một header phản hồi.
2. THE Console_Backend SHALL cung cấp endpoint `GET /v1/trace/{request_id}` trả về Decision_Trace tương ứng ở định dạng JSON có cấu trúc.
3. IF `request_id` được yêu cầu không tồn tại trong Trace_Store hoặc đã hết thời gian lưu giữ, THEN THE Console_Backend SHALL trả về mã lỗi HTTP 404 kèm đối tượng lỗi theo định dạng lỗi OpenAI.
4. THE Trace_Store SHALL lưu giữ mỗi Decision_Trace trong khoảng thời gian lưu giữ cấu hình (giá trị dương tính bằng giây, mặc định 86400 giây) và SHALL loại bỏ Decision_Trace vượt quá thời gian lưu giữ khỏi kết quả truy vấn trong khi vẫn giữ dữ liệu trong kho lưu trữ (không xóa vật lý) phục vụ khôi phục hoặc kiểm toán về sau.
5. WHEN một Virtual_Key gửi yêu cầu `GET /v1/trace/{request_id}`, THE Console_Backend SHALL chỉ trả về Decision_Trace thuộc cùng Tenant với Virtual_Key đó.
6. IF việc ghi hoặc lưu một Decision_Trace thất bại, THEN THE Console_Backend SHALL tiếp tục luồng xử lý request nghiệp vụ chính mà không gián đoạn và SHALL không trả về lỗi cho client vì lý do trace.

### Requirement 3: Không rò rỉ Provider_Key trong Decision Trace

**User Story:** Là quản trị viên bảo mật, tôi muốn trace hiển thị định danh key chứ không phải giá trị key, để bí mật không bị lộ khi tôi chia sẻ hoặc trực quan hóa trace.

#### Acceptance Criteria

1. THE Decision_Trace SHALL tham chiếu key được chọn bằng `key_id` và SHALL không chứa giá trị Provider_Key ở bất kỳ trường nào.
2. THE Console_Backend SHALL loại bỏ giá trị Provider_Key khỏi mọi Decision_Trace, mọi response của endpoint trace, và mọi log liên quan đến trace trước khi trả về hoặc ghi, không có ngoại lệ, kể cả log chẩn đoán nội bộ không rời khỏi backend an toàn.
3. IF một giá trị khớp mẫu Provider_Key được phát hiện trong nội dung chuẩn bị ghi vào Decision_Trace, THEN THE Console_Backend SHALL thay thế giá trị đó bằng chuỗi che (masked) trước khi lưu.
4. WHERE việc che (masking) đã được thực hiện, THE Console_Backend SHALL chấp nhận và lưu Decision_Trace với các giá trị đã che, kể cả khi một mẫu khớp Provider_Key vẫn còn bị phát hiện sau khi che, và SHALL không từ chối toàn bộ trace vì lý do này.
5. THE Console_Backend SHALL không ghi stack trace hoặc thông tin cấu hình nội bộ chứa bí mật vào Decision_Trace (giữ nguyên tinh thần cloak-gate R15.4).

### Requirement 4: Chế độ Baseline (bỏ qua tối ưu) cho so sánh công bằng

**User Story:** Là lập trình viên muốn chứng minh giá trị của Cloak Gate, tôi muốn gửi một request thẳng tới Provider với mọi tối ưu tắt, để tôi có mốc so sánh A/B công bằng.

#### Acceptance Criteria

1. WHERE một request chỉ định Baseline_Mode qua một header hoặc một cờ (flag) trong body, THE Console_Backend SHALL xử lý request đó với Semantic_Cache, Request_Collapser, Prompt_Compressor, Context_Worker, và RAG_Plugin đều bị tắt.
2. WHILE xử lý một request ở Baseline_Mode, THE Console_Backend SHALL chuyển tiếp request tới Provider được chỉ định mà không tham vấn Semantic_Cache và không ghi kết quả vào Semantic_Cache.
3. THE Console_Backend SHALL áp dụng Baseline_Mode theo từng request bằng cách dùng các override theo phạm vi request (request-scoped) tạm thời che cấu hình toàn cục trong khi xử lý request đó mà không thay đổi cấu hình toàn cục của Cloak_Gate.
4. WHEN một request ở Baseline_Mode hoàn tất, THE Console_Backend SHALL tạo Decision_Trace ghi trạng thái "skipped" kèm lý do "baseline mode" cho từng giai đoạn tối ưu bị tắt.
5. WHERE một request không chỉ định Baseline_Mode, THE Console_Backend SHALL xử lý request đó ở Optimized_Mode theo cấu hình hiện hành.
6. THE Console_Backend SHALL giữ nguyên yêu cầu xác thực Virtual_Key (cloak-gate R2) cho request ở Baseline_Mode.

### Requirement 5: Engine so sánh Baseline vs Optimized

**User Story:** Là lập trình viên, tôi muốn chạy cùng một request qua baseline và optimized rồi xem delta, để tôi biết Cloak Gate tiết kiệm được bao nhiêu.

#### Acceptance Criteria

1. WHEN người dùng khởi tạo một Comparison_Run với một request và số lần lặp R (số nguyên dương, mặc định 1), THE Comparison_Engine SHALL thực thi request đó R lần ở Baseline_Mode và R lần ở Optimized_Mode.
2. WHEN một Comparison_Run hoàn tất, THE Comparison_Engine SHALL báo cáo cho mỗi chế độ các chỉ số: độ trễ p50 và p95 tính bằng mili-giây (số thực không âm), số prompt token (số nguyên không âm), chi phí ước tính bằng USD (số thực không âm), số lần gọi Provider (số nguyên không âm), tỷ lệ thành công tính theo phần trăm trong khoảng [0.0, 100.0], và số lỗi 429 (số nguyên không âm).
3. WHEN một Comparison_Run hoàn tất, THE Comparison_Engine SHALL tính delta của mỗi chỉ số là hiệu của giá trị Optimized_Mode trừ giá trị Baseline_Mode.
4. WHEN một Comparison_Run hoàn tất với cả Baseline_Mode và Optimized_Mode đều thành công, THE Comparison_Engine SHALL đính kèm Quality_Score (giá trị chuẩn hóa trong khoảng [0.0, 1.0]) đo chất lượng câu trả lời Optimized_Mode so với Baseline_Mode.
5. THE Comparison_Engine SHALL lấy mọi chỉ số báo cáo từ Decision_Trace thực của các lần chạy Baseline_Mode và Optimized_Mode mà không sinh giá trị giả lập.
6. IF một chế độ của Comparison_Run không nhận được câu trả lời hợp lệ trong thời gian chờ cấu hình (giá trị dương tính bằng giây, mặc định 60 giây) hoặc trả về lỗi, THEN THE Comparison_Engine SHALL báo cáo trạng thái thất bại của chế độ đó kèm lý do và SHALL không tính Quality_Score cho Comparison_Run đó.

### Requirement 6: Điểm chất lượng luôn đi kèm số liệu tiết kiệm

**User Story:** Là lập trình viên, tôi muốn mỗi con số tiết kiệm token đi kèm một chỉ báo chất lượng, để tôi biết việc nén/tóm tắt có làm giảm chất lượng câu trả lời hay không.

#### Acceptance Criteria

1. WHEN Console hiển thị một giá trị token tiết kiệm hoặc chi phí tiết kiệm, THE Console SHALL hiển thị đồng thời một Quality_Score tương ứng trong cùng một khung nhìn (view).
2. THE Quality_Scorer SHALL tính Quality_Score là một giá trị chuẩn hóa trong khoảng [0.0, 1.0].
3. WHERE phương pháp tính là Cosine_Similarity giữa câu trả lời Baseline_Mode và câu trả lời Optimized_Mode, THE Quality_Scorer SHALL dùng Embedding_Engine cục bộ của Cloak_Gate để tạo vector nhúng.
4. WHERE phương pháp tính là LLM-judge, THE Quality_Scorer SHALL gửi cả hai câu trả lời tới một model chấm điểm được cấu hình và chuẩn hóa điểm trả về về khoảng [0.0, 1.0].
5. IF Quality_Scorer không tính được Quality_Score, THEN THE Console SHALL hiển thị chỉ báo "chưa có điểm chất lượng" thay cho giá trị số và SHALL không ẩn con số tiết kiệm.
6. THE Console SHALL không hiển thị bất kỳ giá trị tiết kiệm nào mà thiếu một chỉ báo chất lượng đi kèm (giá trị số hoặc chỉ báo "chưa có điểm chất lượng").

### Requirement 7: Demo tải (Stress Test) chứng minh nỗi đau 429

**User Story:** Là lập trình viên bị 429 khi sinh nội dung hàng loạt, tôi muốn bắn nhiều request qua một key so với qua Cloak Gate nhiều key, để tôi thấy rõ routing + fallback cứu được bao nhiêu request.

#### Acceptance Criteria

1. WHEN người dùng khởi tạo một Stress_Test, THE Stress_Test_Runner SHALL nhận các tham số cấu hình gồm tổng số request N (số nguyên dương), tỷ lệ trùng lặp (`duplicate_ratio`) trong khoảng [0.0, 1.0], và mức đồng thời (`concurrency`) là số nguyên dương.
2. WHEN một Stress_Test chạy, THE Stress_Test_Runner SHALL thực thi N request ở Baseline_Mode dùng một Provider_Key duy nhất và N request ở Optimized_Mode dùng nhiều Provider_Key với routing và fallback.
3. WHEN một Stress_Test hoàn tất, THE Stress_Test_Runner SHALL báo cáo cho mỗi chế độ: tỷ lệ thành công tính theo phần trăm, số lỗi 429, thời gian hoàn tất tính bằng mili-giây, số token tiết kiệm được, chi phí ước tính bằng USD, và Quality_Score tổng hợp.
4. THE Stress_Test_Runner SHALL lấy mọi số liệu báo cáo từ Decision_Trace thực của các request đã chạy mà không sinh giá trị giả lập.
5. WHILE một Stress_Test đang chạy, THE Console SHALL hiển thị tiến độ hoàn thành cập nhật theo thời gian gồm số request đã hoàn tất trên tổng số N.
6. IF một Stress_Test bị người dùng hủy trong khi đang chạy, THEN THE Stress_Test_Runner SHALL dừng phát request mới và báo cáo kết quả của các request đã hoàn tất tính đến thời điểm hủy.

### Requirement 8: Quản lý Provider và Key qua Settings UI

**User Story:** Là lập trình viên tự vận hành, tôi muốn thêm provider (kể cả free như Gemini, DeepSeek, Qwen, GLM) và dán API key qua UI, để tôi cấu hình middleware mà không phải sửa mã nguồn.

#### Acceptance Criteria

1. THE Settings_Service SHALL cho phép người dùng tạo một Provider_Profile khai báo loại Provider, `base_url` tương thích OpenAI, và một danh sách Provider_Key.
2. THE Settings_Service SHALL hỗ trợ các Provider tương thích OpenAI qua LiteLLM gồm Gemini, DeepSeek, Qwen, và GLM/Zhipu thông qua `base_url` cấu hình được.
3. WHEN người dùng lưu một Provider_Key qua Console, THE Settings_Service SHALL cho phép đặt hạn mức (quota) mỗi key và thứ tự fallback cho các key trong cùng Provider_Profile.
4. WHEN người dùng lưu một Provider_Profile, THE Settings_Service SHALL ghi cấu hình vào Secret_Store và kho cấu hình của Cloak_Gate mà không yêu cầu chỉnh sửa mã nguồn.
5. IF một Provider_Profile được lưu thiếu trường bắt buộc, THEN THE Settings_Service SHALL từ chối lưu và trả về thông điệp lỗi nêu rõ trường bắt buộc bị thiếu mà không ghi bất kỳ giá trị Provider_Key nào.
6. WHERE một Provider_Profile được lưu có đủ các trường bắt buộc nhưng `base_url` sai định dạng URL, THE Settings_Service SHALL cho phép lưu cấu hình (không xác thực định dạng `base_url` trước khi ghi).
7. WHEN một Provider_Profile mới được lưu thành công, THE Settings_Service SHALL làm cho Router sử dụng được các Provider_Key mới mà không cần khởi động lại thủ công Cloak_Gate.

### Requirement 9: Bảo vệ bí mật Provider_Key nhập qua UI

**User Story:** Là quản trị viên bảo mật, tôi muốn key nhập qua UI được mã hóa khi lưu và luôn hiển thị dạng che, để bí mật không bị lộ qua trình duyệt hay log.

#### Acceptance Criteria

1. WHEN một Provider_Key được nhận từ Console, THE Secret_Store SHALL mã hóa giá trị Provider_Key trước khi lưu (encryption at rest).
2. WHEN Console yêu cầu hiển thị một Provider_Key đã lưu, THE Settings_Service SHALL trả về giá trị đã che chỉ để lộ tối đa 4 ký tự cuối (dạng `••••abcd`) và SHALL không truyền giá trị Provider_Key đầy đủ về trình duyệt trong HTTP response, kể cả khi UI chỉ hiển thị bản đã che.
3. WHERE người dùng đang nhập một Provider_Key mới qua Console (quá trình nhập ban đầu), THE Settings_Service SHALL cho phép giá trị đầy đủ hiện diện trong trình duyệt trong lúc nhập trước khi lưu.
4. THE Settings_Service SHALL không ghi giá trị Provider_Key đầy đủ vào bất kỳ log nào.
5. WHERE Cloak_Gate cần giá trị Provider_Key đầy đủ để gọi Provider, THE Settings_Service SHALL giải mã giá trị đó chỉ trong bộ nhớ phía server tại thời điểm gọi và SHALL không truyền giá trị đầy đủ ra ngoài phía server.
6. THE Secret_Store SHALL giữ nguyên nguyên tắc cloak-gate R13.2 rằng Provider_Key không được nhúng trực tiếp trong mã nguồn.
7. WHERE tính năng được triển khai self-hosted một người dùng, THE Secret_Store SHALL dùng mô hình mối đe dọa (threat model) self-hosted nhưng SHALL lưu key theo cấu trúc cho phép bổ sung cô lập theo tenant về sau mà không phải di trú dữ liệu bí mật.

### Requirement 10: Console web UI trên nền React + Cloudscape

**User Story:** Là lập trình viên, tôi muốn một giao diện web hoàn chỉnh để xem trace, chạy so sánh và quản lý cấu hình, để tôi thao tác trực quan thay vì đọc log thô.

#### Acceptance Criteria

1. THE Console SHALL được xây dựng bằng React với TypeScript (dùng Vite) và AWS Cloudscape Design System.
2. THE Console SHALL cung cấp các trang gồm trực quan hóa trace theo từng request, Playground, demo Stress_Test, Savings_Dashboard, và Settings.
3. THE Console SHALL đọc mọi dữ liệu hiển thị từ các endpoint của Console_Backend mà không sinh nội dung hiển thị phía frontend; trong khi chờ phản hồi backend, Console SHALL chỉ hiển thị chỉ báo trạng thái tải (loading) chứ không hiển thị nội dung dữ liệu do frontend tự sinh hoặc dữ liệu giả lập.
4. WHERE người dùng chạy tính năng self-hosted bằng `docker compose up`, THE Console SHALL khởi động cùng ngăn xếp và kết nối được tới Console_Backend.
5. IF một endpoint của Console_Backend trả về lỗi, THEN THE Console SHALL hiển thị thông điệp lỗi cho người dùng mà không hiển thị bất kỳ giá trị Provider_Key nào.
6. THE Console SHALL bổ trợ cho Grafana dashboard tổng hợp hiện có của cloak-gate bằng cách tập trung vào trực quan hóa theo từng request và so sánh, thay vì lặp lại các biểu đồ tổng hợp của Grafana.

### Requirement 11: Trực quan hóa trace trực tiếp từ dữ liệu thật

**User Story:** Là lập trình viên, tôi muốn thấy các giai đoạn pipeline hiển thị động theo dữ liệu trace thật, để tôi hiểu đường đi của một request cụ thể.

#### Acceptance Criteria

1. WHEN người dùng chọn một Request_Id trong Console, THE Console SHALL truy xuất Decision_Trace tương ứng qua endpoint trace và hiển thị các giai đoạn pipeline theo đúng thứ tự xử lý.
2. THE Console SHALL phân biệt trực quan giai đoạn đã chạy (applied) với giai đoạn bị bỏ qua (skipped) cho mỗi Decision_Trace.
3. WHERE một giai đoạn bị bỏ qua, THE Console SHALL hiển thị lý do bỏ qua lấy từ trường reason của Decision_Trace, kể cả khi dữ liệu trace chứa trạng thái mâu thuẫn (vừa được đánh dấu "skipped" vừa "applied").
4. THE Console SHALL hiển thị các số liệu từng giai đoạn (Cosine_Similarity, tỷ lệ nén, số token tiết kiệm, `fallback_attempts`, `latency_ms`) đúng bằng giá trị lưu trong Decision_Trace.
5. THE Console SHALL không hiển thị bất kỳ số liệu trace nào mà không có Decision_Trace tương ứng làm nguồn.

### Requirement 12: Playground so sánh song song

**User Story:** Là lập trình viên, tôi muốn nhập một prompt và thấy câu trả lời baseline và optimized cạnh nhau kèm trace và metric, để tôi đánh giá nhanh sự khác biệt.

#### Acceptance Criteria

1. WHEN người dùng gửi một prompt trong Playground, THE Console SHALL kích hoạt một Comparison_Run cho prompt đó.
2. WHEN Comparison_Run hoàn tất, THE Console SHALL hiển thị cạnh nhau câu trả lời của Baseline_Mode và câu trả lời của Optimized_Mode.
3. WHEN Comparison_Run hoàn tất, THE Console SHALL hiển thị Decision_Trace và các metric so sánh (delta độ trễ, token, chi phí, số lần gọi Provider, số 429) kèm Quality_Score cho lần chạy đó.
4. IF một chế độ trong Comparison_Run thất bại, THEN THE Console SHALL hiển thị lý do thất bại của chế độ đó và vẫn hiển thị kết quả của chế độ còn lại.
5. THE Console SHALL hiển thị token tiết kiệm trong Playground kèm Quality_Score theo Requirement 6.

### Requirement 13: Dashboard tiết kiệm và chất lượng

**User Story:** Là lập trình viên, tôi muốn một trang tổng hợp lượng token/chi phí tiết kiệm kèm chất lượng, để tôi theo dõi giá trị Cloak Gate mang lại theo thời gian.

#### Acceptance Criteria

1. THE Savings_Dashboard SHALL hiển thị tổng token tiết kiệm và tổng chi phí ước tính tiết kiệm được tổng hợp từ các Decision_Trace trong khoảng thời gian được chọn.
2. THE Savings_Dashboard SHALL phân tách lượng tiết kiệm theo nguồn gồm cache hit và nén prompt, khớp với các nguồn tiết kiệm mà Observability_Service của cloak-gate phát ra.
3. THE Savings_Dashboard SHALL hiển thị Quality_Score tổng hợp đi kèm với các giá trị tiết kiệm theo Requirement 6.
4. WHERE một kỹ thuật tối ưu không tạo ra tiết kiệm trong khoảng thời gian được chọn (ví dụ cache bị bỏ qua do `temperature` > 0), THE Savings_Dashboard SHALL hiển thị giá trị tiết kiệm bằng 0 cho kỹ thuật đó kèm lý do không áp dụng.
5. THE Savings_Dashboard SHALL lấy mọi giá trị tổng hợp từ Decision_Trace thực hoặc metric của Observability_Service mà không sinh giá trị giả lập.
6. IF dữ liệu thực từ Decision_Trace hoặc Observability_Service tạm thời không sẵn có, THEN THE Savings_Dashboard SHALL hiển thị trạng thái lỗi hoặc trạng thái rỗng (empty state) và SHALL không dùng dữ liệu mô phỏng thay thế.

### Requirement 14: Trung thực về khả năng áp dụng (glassbox)

**User Story:** Là lập trình viên đánh giá công cụ, tôi muốn Console nói rõ khi một kỹ thuật KHÔNG áp dụng và tại sao, để tôi tin vào các con số thay vì nghi ngờ chúng bị thổi phồng.

#### Acceptance Criteria

1. WHERE một request có `temperature` lớn hơn 0, THE Console SHALL hiển thị Semantic_Cache và Request_Collapser ở trạng thái không áp dụng kèm lý do rằng kết quả không xác định nên các kỹ thuật này bị bỏ qua theo thiết kế.
2. THE Console SHALL chỉ dựa trên `temperature` để xác định khả năng áp dụng của Semantic_Cache và Request_Collapser; các nguồn không xác định khác khi `temperature` bằng 0 SHALL không làm thay đổi kết luận khả năng áp dụng này.
3. WHEN Console trình bày giá trị của Cloak_Gate cho một workload sinh nội dung sáng tạo, THE Console SHALL dẫn dắt bằng lợi ích từ định tuyến nhận biết rate-limit và fallback thay vì lợi ích từ cache.
4. WHERE một kỹ thuật tối ưu không mang lại lợi ích cho một request hoặc workload, THE Console SHALL hiển thị lợi ích bằng 0 cho kỹ thuật đó thay vì ẩn hoặc phóng đại nó.
5. THE Console SHALL gắn mỗi giá trị lợi ích hiển thị với Request_Id hoặc tập Request_Id nguồn để người dùng truy vết được về Decision_Trace thực.

### Requirement 15: Tích hợp với middleware Cloak Gate hiện có

**User Story:** Là lập trình viên, tôi muốn Console tái sử dụng dữ liệu và thành phần sẵn có của Cloak Gate, để tính năng không phải hiện thực lại logic và luôn nhất quán với middleware.

#### Acceptance Criteria

1. THE Console_Backend SHALL được bổ sung dưới dạng các endpoint FastAPI trong `app/` của Cloak_Gate.
2. THE Console_Backend SHALL tái sử dụng dữ liệu sẵn có của các thành phần Cloak_Gate gồm `CacheResult.similarity`, tỷ lệ của `CompressResult`, `ProviderKeyState.available_score`, và các metric `tokens_saved` của Observability_Service thay vì hiện thực lại các phép tính này.
3. THE Console_Backend SHALL không làm suy yếu các yêu cầu bảo mật hiện có của cloak-gate, cụ thể là không để lộ Provider_Key trong response, log, metric, hay Decision_Trace (giữ nguyên cloak-gate R2.4 và R15.4).
4. WHEN Console_Backend trả về bất kỳ phản hồi lỗi nào, THE Console_Backend SHALL dùng định dạng lỗi OpenAI thống nhất với Error_Mapper của cloak-gate.
5. THE Console_Backend SHALL không thay đổi hành vi mặc định của pipeline Cloak_Gate cho các request không dùng tính năng Console (Baseline_Mode, Comparison_Run, Stress_Test).
