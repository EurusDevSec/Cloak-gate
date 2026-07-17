# Cloak Gate — Giải thích toàn bộ kỹ thuật & lý thuyết

> Tài liệu này giải thích Cloak Gate từ gốc: nó là gì, giải quyết vấn đề gì, mỗi bộ phận
> hoạt động ra sao và tại sao lại thiết kế như vậy. Mục tiêu là bạn đọc xong nắm được
> **toàn bộ bức tranh** mà không cần đọc code.

---

## 1. Cloak Gate là gì? (Giải thích bằng ẩn dụ)

Hãy tưởng tượng bạn có một **văn phòng** (ứng dụng của bạn) cần gọi điện liên tục cho nhiều
**tổng đài tư vấn** (các nhà cung cấp LLM như OpenAI, Groq, Gemini).

Vấn đề gặp phải:
- Mỗi tổng đài giới hạn số cuộc gọi mỗi phút (rate limit). Gọi nhiều quá bị chặn (lỗi 429).
- Mỗi cuộc gọi tính tiền theo độ dài câu hỏi + câu trả lời (token). Càng dài càng đắt.
- Nếu một tổng đài bận/hỏng, cuộc gọi của bạn thất bại.
- Nhiều nhân viên hỏi cùng một câu giống hệt nhau → tốn tiền gọi lặp lại.

**Cloak Gate là người lễ tân trung gian** ngồi giữa văn phòng và các tổng đài. Nó:
- Giữ danh bạ số điện thoại bí mật (API key), nhân viên không bao giờ thấy.
- Tự chọn tổng đài nào còn rảnh để gọi (routing).
- Nếu tổng đài A hỏng thì tự gọi tổng đài B (fallback).
- Nhớ câu trả lời cũ để khỏi gọi lại (cache).
- Rút gọn câu hỏi dài dòng trước khi gọi (nén prompt).
- Ghi chép thống kê để bạn biết tiết kiệm được bao nhiêu (observability).

Điểm mấu chốt: **nhân viên (code của bạn) không cần đổi cách làm việc.** Họ vẫn quay số như cũ,
chỉ là số đó giờ trỏ về người lễ tân thay vì gọi thẳng tổng đài.

---

## 2. Ba nguyên tắc thiết kế cốt lõi

| Nguyên tắc | Nghĩa là gì | Vì sao quan trọng |
| --- | --- | --- |
| **Zero Code Change** | Chỉ đổi 1 dòng `base_url` trong code hiện có | Không phải viết lại ứng dụng, tích hợp trong vài phút |
| **Drop-in Infrastructure** | Chạy toàn bộ hệ thống bằng 1 lệnh `docker compose up` | Không phải cài đặt thủ công từng dịch vụ |
| **An toàn theo mặc định** | Mọi request phải xác thực; API key thật không bao giờ lộ | Chống lạm dụng và rò rỉ khóa |

---

## 3. "OpenAI-compatible" nghĩa là gì? (Điểm hay gây hiểu nhầm)

Đây là câu hỏi bạn vừa đặt, và rất quan trọng nên tách riêng một mục.

**"Tương thích OpenAI" mô tả GIAO DIỆN PHÍA CLIENT, không phải giới hạn provider phía sau.**

```
  Ứng dụng của bạn
        │   nói bằng "ngôn ngữ OpenAI" (định dạng request/response chuẩn OpenAI)
        ▼
   ┌─────────────┐
   │ Cloak Gate  │   dịch sang định dạng nội bộ chung
   └─────────────┘
        │   gọi provider bằng adapter tương ứng
        ▼
  OpenAI | Groq | Gemini | Anthropic | ...
```

Tại sao chọn "ngôn ngữ OpenAI" làm chuẩn chung ở cổng vào:
- Định dạng Chat Completions của OpenAI đã thành **chuẩn de-facto** của cả ngành. Rất nhiều
  provider (Groq, một số endpoint Gemini, Together, v.v.) đã hỗ trợ hoặc mô phỏng nó.
- Người dùng đang xài OpenAI SDK chỉ cần đổi `base_url` → đạt mục tiêu Zero Code Change.
- Gateway có **một schema duy nhất** để làm cache, routing, fallback, chuẩn hóa lỗi.

Giới hạn cần hiểu rõ:
- Nếu client của bạn dùng **API native khác** (ví dụ Anthropic dùng `POST /v1/messages`,
  Gemini có cấu trúc riêng), thì "chỉ đổi base_url" **chưa đủ** vì schema khác nhau.
- Hướng mở rộng: thêm các **ingress adapter** riêng cho từng provider-native, rồi bên trong
  đều quy về một `CanonicalRequest` (request chuẩn hóa nội bộ) để xử lý chung.

Tóm lại: **OpenAI là "tiếng phổ thông" ở cổng vào, không phải nhà cung cấp duy nhất.**

---

## 4. Kiến trúc tổng thể

Cloak Gate gồm 4 dịch vụ chạy trong Docker:

```
┌──────────────────────── Cloak Gate ────────────────────────┐
│                                                             │
│   API_Gateway (FastAPI)  ← bộ não, nhận & điều phối request │
│        │                                                    │
│        ├── Redis          ← lưu semantic cache              │
│        ├── Qdrant         ← vector DB cho RAG               │
│        └── RabbitMQ       ← hàng đợi cho tác vụ nền          │
│                                                             │
└─────────────────────────────────────────────────────────────┘
        │
        ▼  gọi ra ngoài bằng API key thật
   Các LLM Provider (OpenAI, Groq, Gemini...)
```

### Pipeline xử lý một request (thứ tự có chủ đích)

Khi một request đi vào, nó chạy qua chuỗi các bước sau. **Thứ tự này được sắp xếp để loại
bỏ việc tốn kém càng sớm càng tốt:**

```
1. Auth        → chưa xác thực thì loại ngay, không tốn tài nguyên gì
2. Validation  → sai định dạng thì loại trước khi vào logic nghiệp vụ
3. Collapser   → gộp request trùng lặp đang chờ, tránh xử lý lặp
4. Cache       → có sẵn câu trả lời cũ thì trả luôn, khỏi gọi provider
5. RAG + Context → làm giàu và cắt gọn ngữ cảnh
6. Compressor  → nén prompt ngay trước khi gửi để tiết kiệm token tối đa
7. Router      → chọn key tốt nhất & fallback, đây là bước cuối gọi provider
```

Nguyên tắc: mỗi bước **tự bỏ qua** nếu request không đủ điều kiện (ví dụ streaming, hoặc
`temperature > 0`) và chuyển tiếp nguyên vẹn sang bước sau.

---

## 5. Giải thích từng thành phần + lý thuyết đằng sau

### 5.1. Xác thực & Virtual Key — "chìa khóa ảo"

**Vấn đề:** Không thể đưa API key thật cho client (họ sẽ lạm dụng hoặc làm lộ).

**Giải pháp:** Cloak Gate cấp cho client một **Virtual Key** (khóa ảo). Client dùng khóa ảo
này để gọi vào gateway. Bên trong, gateway mới dùng **Provider Key** (khóa thật) để gọi ra.

```
Client  ──(Virtual Key)──►  Cloak Gate  ──(Provider Key thật)──►  OpenAI
```

Lý thuyết liên quan:
- **Tenant (đơn vị cô lập dữ liệu):** mỗi Virtual Key gắn với một Tenant. Dữ liệu cache, RAG
  của tenant này **không bao giờ** rò rỉ sang tenant khác. Giống như mỗi khách hàng có một
  ngăn tủ khóa riêng.
- **Rate limit theo Virtual Key:** giới hạn số request mỗi client trong một cửa sổ thời gian,
  chống một client dùng hết tài nguyên của cả hệ thống.
- Khóa ảo được lưu dạng **hash** (băm), không lưu văn bản gốc — nếu DB bị lộ thì khóa vẫn an toàn.

### 5.2. Router nhận biết Rate Limit — "chọn tổng đài rảnh"

**Vấn đề:** Bạn có nhiều free key. Gọi mù thì dễ bị 429.

**Lý thuyết:** Router giữ một **bảng ước lượng hạn mức còn lại** cho mỗi key:
- `remaining_requests`: số request còn gọi được.
- `remaining_tokens`: số token còn dùng được.

Cách cập nhật:
- Provider trả về header như `x-ratelimit-remaining-requests` → Router đọc và cập nhật chính xác.
- Chưa có header → Router **tự trừ đi 1** sau mỗi lần gửi (ước lượng lạc quan).

Cách chọn key: **chọn key còn nhiều hạn mức nhất.** Nếu hòa nhau → chọn key khai báo trước
(để kết quả có tính xác định, dễ debug).

**Cooldown:** nếu một key bị 429, Router "phạt" nó bằng cách cho nghỉ (mặc định 60 giây),
đặt hạn mức về 0, và loại khỏi danh sách chọn cho tới khi hết phạt.

Đây là một dạng thuật toán **load balancing có trạng thái** (stateful), khác với round-robin
đơn giản vì nó dựa trên "sức khỏe" thực tế của từng key.

### 5.3. Fallback động — "tổng đài A hỏng thì gọi B"

**Vấn đề:** Provider có thể lỗi (429, 5xx), timeout, hoặc mất mạng.

**Lý thuyết:** Với mỗi model, config khai báo một **chuỗi fallback có thứ tự**:

```yaml
gpt-4:
  - {provider: openai,  model: gpt-4}       # thử đầu tiên
  - {provider: groq,    model: llama-70b}   # nếu trên fail
  - {provider: gemini,  model: gemini-pro}  # nếu vẫn fail
```

Router thử tuần tự theo thứ tự cho tới khi có một cái trả về thành công (2xx), hoặc cạn danh
sách thì trả lỗi 502. Có giới hạn số lần thử (mặc định 3) để tránh thử vô hạn.

Đây là mẫu **circuit breaker + retry với degradation** (suy giảm có kiểm soát): thà trả lời
bằng model yếu hơn còn hơn không trả lời được.

### 5.4. Request Collapsing — "gộp câu hỏi trùng"

**Vấn đề:** 100 người cùng lúc hỏi y hệt một câu. Gọi provider 100 lần là lãng phí.

**Lý thuyết:** Đây là kỹ thuật **single-flight / de-duplication**.
- Tính một **khóa băm** từ `(tenant, model, nội dung đã chuẩn hóa)`.
- Chuẩn hóa = bỏ khoảng trắng thừa + sắp xếp các trường + bỏ trường null. Nhờ vậy hai câu
  hỏi "giống nhau về bản chất" cho ra **cùng một khóa băm**.
- Nếu một request với khóa X **đang bay** (in-flight), request thứ hai cùng khóa X sẽ
  **chờ ké** kết quả thay vì gọi lại. Khi có kết quả, tất cả cùng nhận.

Điều kiện KHÔNG gộp: `temperature > 0` (kết quả ngẫu nhiên), `n > 1`, hoặc streaming — vì
những request này không thể chia sẻ chung một kết quả.

### 5.5. Semantic Cache — "trí nhớ theo ý nghĩa"

**Vấn đề:** Cache thông thường chỉ khớp khi câu hỏi giống **từng chữ**. Nhưng "Thủ đô Việt Nam
là gì?" và "Việt Nam có thủ đô nào?" cùng ý nghĩa mà chữ khác nhau.

**Lý thuyết — Embedding & Cosine Similarity:**
- **Embedding** là biến một câu thành một **vector** (dãy số) sao cho câu cùng ý nghĩa cho
  vector gần nhau trong không gian nhiều chiều.
- **Cosine Similarity** đo góc giữa hai vector, giá trị từ -1 đến 1. Càng gần 1 = càng giống
  nghĩa.

Cách hoạt động:
1. Câu hỏi mới → tính embedding.
2. Tìm trong cache (cùng tenant, chưa hết hạn) câu có cosine cao nhất.
3. Nếu cosine ≥ ngưỡng (mặc định **0.92**) → **Cache Hit**, trả kết quả cũ, không gọi provider.
4. Nếu thấp hơn → **Cache Miss**, gọi provider và lưu kết quả mới.

Điểm hay — **"chi phí bằng 0":** embedding chạy **cục bộ trên CPU** bằng FastEmbed, không gọi
API bên ngoài nên không tốn token. Chi phí chỉ là điện + CPU của máy bạn.

Fail-open: nếu Redis chết hoặc embedding lỗi → coi như Cache Miss và gọi provider bình thường,
**không làm hỏng request**. Cache là tối ưu, không phải bắt buộc.

### 5.6. Nén Prompt thích ứng — "rút gọn câu hỏi"

**Vấn đề:** Prompt dài = nhiều token = đắt tiền + chậm.

**Hai tầng nén:**

1. **Heuristic (luôn chạy, trên CPU):** gộp khoảng trắng thừa, bỏ xuống dòng dư, chuẩn hóa
   JSON/Markdown. **Giữ nguyên** nội dung trong code block và chuỗi trong ngoặc kép (vì đổi
   chúng sẽ làm sai nghĩa).

2. **Nén sâu bằng LLMLingua (tùy chọn, cần GPU):** dùng lý thuyết **perplexity** — một mô hình
   nhỏ đánh giá từ nào "ít thông tin" (dễ đoán) thì loại bỏ, giữ lại từ mang nhiều thông tin.

**Cơ chế an toàn (fail-safe):** nếu nén lỗi, quá 5 giây, hoặc nén xuống dưới 50% token gốc
(nghi ngờ mất thông tin) → **vứt bản nén, dùng prompt gốc**. Thà không tiết kiệm còn hơn làm
sai ý người dùng.

### 5.7. Context Worker — "quản lý trí nhớ hội thoại dài"

**Vấn đề:** Chat lâu → lịch sử dài → vượt giới hạn token của model.

**Lý thuyết — chiến lược lai "Summary + K-Recent":**
- Giữ nguyên **K tin nhắn gần nhất** (mặc định 6) — vì gần đây thường quan trọng nhất.
- **Tóm tắt** các tin cũ hơn thành một đoạn ngắn.
- Prompt gửi đi = `[tóm tắt cũ] + [K tin gần nhất] + [câu hỏi mới]`.

Điểm kỹ thuật quan trọng — **xử lý bất đồng bộ:**
- Việc tóm tắt tốn thời gian nên được đẩy vào **hàng đợi RabbitMQ** để làm nền, **không chặn**
  request chính.
- Nếu tóm tắt chưa xong/lỗi → dùng tạm lịch sử **cắt bớt** (ưu tiên tin gần nhất) để request
  vẫn chạy.
- Tóm tắt xong được **lưu lại tái dùng** cho các lượt sau, tránh tóm tắt lặp.

### 5.8. RAG Plugin — "trả lời dựa trên tài liệu của bạn"

**RAG = Retrieval-Augmented Generation** (sinh câu trả lời có bổ trợ truy xuất).

**Vấn đề:** Model không biết dữ liệu riêng của bạn (tài liệu nội bộ, sổ tay công ty).

**Quy trình 2 giai đoạn:**

**A. Nạp tài liệu (ingest):**
1. Nhận file (PDF/DOCX/TXT/MD, ≤ 50MB).
2. **Chunk** — cắt thành đoạn nhỏ (512 token, chồng lấp 64 token). Chồng lấp để không cắt đứt
   ý ở ranh giới đoạn.
3. Tạo embedding cho từng đoạn (cục bộ).
4. Lưu vào **Qdrant** (vector DB) theo tenant.
   - Tính nguyên tử: nếu embedding lỗi giữa chừng → hủy toàn bộ, không lưu nửa vời.

**B. Truy vấn (retrieve) — mẫu "Retrieve → Re-rank":**
1. Từ câu hỏi, lấy tối đa **20 đoạn ứng viên** gần nghĩa nhất từ Qdrant (truy xuất thô, nhanh).
2. **Re-ranker** (bge-reranker-base qua ONNX, chạy cục bộ) chấm điểm lại kỹ hơn, chọn ra
   **top 3** đoạn tốt nhất.
3. Chèn 3 đoạn này vào ngữ cảnh gửi cho model.

Tại sao 2 tầng? Vector search nhanh nhưng thô; re-ranker chính xác nhưng chậm. Kết hợp: dùng
vector lọc nhanh còn 20, rồi re-ranker tinh lọc còn 3. Đây là cân bằng **tốc độ vs độ chính xác**.

### 5.9. Streaming (SSE) — "trả lời từng chữ"

**Vấn đề:** Chờ cả câu trả lời dài mới hiện ra thì UX kém.

**Lý thuyết — Server-Sent Events (SSE):** một kết nối HTTP giữ mở, server đẩy dữ liệu thành
từng **chunk** (mẩu nhỏ) theo thời gian thực. `Content-Type: text/event-stream`.

Cloak Gate **chuyển tiếp nguyên vẹn** từng chunk từ provider tới client theo đúng thứ tự,
không sửa, không gộp. Kết thúc bằng sự kiện đặc biệt `data: [DONE]`.

Xử lý lỗi giữa luồng: nếu chunk đầu quá 30s không tới, hoặc luồng đứt giữa chừng → gửi một
chunk lỗi rồi đóng, và **không** gửi `[DONE]` (để client biết là lỗi chứ không phải kết thúc
bình thường). Nếu client ngắt kết nối → hủy request tới provider để khỏi lãng phí.

### 5.10. Observability — "đo lường để biết hiệu quả"

**Lý thuyết — Prometheus:** một chuẩn thu thập **metrics** (số đo). Ứng dụng phơi bày số liệu
tại endpoint `/metrics`, Prometheus định kỳ đến "hút" về, Grafana vẽ biểu đồ.

Các loại metric dùng ở đây:
- **Counter** (bộ đếm, chỉ tăng): số cache hit/miss, số lỗi 429 theo provider, tổng token tiết kiệm.
- **Histogram** (phân bố): độ trễ request theo provider (để tính p50, p95, p99).

Nguyên tắc: **lỗi ghi metric không được làm hỏng request** (fail-open). Đo lường là phụ trợ.

### 5.11. Alerting — "báo động khi có sự cố"

Khi tỷ lệ lỗi của một provider vượt ngưỡng (mặc định ≥ 50% trên ít nhất 20 request trong 5
phút) → gửi cảnh báo qua webhook **Telegram/Discord**.

Cơ chế chống spam:
- **Retry:** gửi thất bại thì thử lại (mặc định 3 lần, cách 30s).
- **Cooldown:** không gửi cảnh báo trùng cho cùng provider trong khoảng lặng (mặc định 15 phút),
  tránh "bão thông báo".

### 5.12. Config & Quản lý bí mật

- Mọi thứ khai báo ở **một file config**: danh sách provider, mapping model, ngưỡng cache, nén...
- **Provider Key lấy từ biến môi trường / secret file**, KHÔNG nhúng trong code.
- **Fail-fast:** nếu config thiếu trường, sai định dạng, hoặc thiếu key khi khởi động → hệ thống
  **dừng ngay**, không mở cổng, và báo lỗi rõ ràng (nhưng **không in giá trị bí mật** ra log).

### 5.13. Xử lý lỗi chuẩn hóa

**Vấn đề:** Mỗi provider trả lỗi một kiểu. Code client sẽ vỡ nếu định dạng lỗi khác nhau.

**Giải pháp:** Mọi lỗi được `Error_Mapper` bọc về **đúng định dạng lỗi OpenAI**:

```json
{ "error": { "message": "...", "type": "...", "param": null, "code": null } }
```

Mã HTTP khớp với loại lỗi (400/401/404/429/500/502). Có kèm `request_id` để truy vết. Và
**tuyệt đối không lộ** API key, stack trace, hay thông tin cấu hình nội bộ trong phản hồi lỗi.

---

## 6. Ngăn xếp công nghệ (Tech Stack) và lý do chọn

| Thành phần | Công nghệ | Vì sao chọn |
| --- | --- | --- |
| API Gateway | Python + FastAPI + LiteLLM | Async hiệu năng cao; LiteLLM chuẩn hóa nhiều provider |
| Cache | Redis + FastEmbed | Redis cực nhanh; FastEmbed nhúng cục bộ, chi phí 0 token |
| Vector DB | Qdrant | Chuyên cho vector search, hỗ trợ lọc theo tenant |
| Re-ranker | bge-reranker-base qua ONNX | Chạy cục bộ trên CPU, không tốn token |
| Hàng đợi | RabbitMQ + Celery | Tách tác vụ nền (tóm tắt) khỏi luồng chính |
| Nén sâu | LLMLingua | Nén dựa trên perplexity, tùy chọn GPU |
| Đo lường | Prometheus + Grafana | Chuẩn công nghiệp cho metrics + dashboard |
| Đóng gói | Docker Compose | Triển khai một lệnh |

Triết lý chung: **đẩy chi phí về phần cứng cục bộ (CPU/GPU của bạn) thay vì token API bên
ngoài.** Embedding, re-ranking, nén heuristic đều chạy tại chỗ — tốn điện chứ không tốn tiền API.

---

## 7. Các khái niệm lý thuyết cốt lõi (tóm tắt để ghi nhớ)

| Khái niệm | Một câu giải thích |
| --- | --- |
| **Middleware / Proxy** | Lớp trung gian đứng giữa client và server để thêm chức năng |
| **Rate Limit** | Giới hạn số request trong một khoảng thời gian |
| **Embedding** | Biến văn bản thành vector số phản ánh ý nghĩa |
| **Cosine Similarity** | Đo độ giống nghĩa giữa hai vector (−1 đến 1) |
| **Semantic Cache** | Cache khớp theo ý nghĩa, không cần giống từng chữ |
| **Request Collapsing** | Gộp các request trùng đang bay thành một lần gọi |
| **Fallback / Failover** | Tự chuyển sang lựa chọn dự phòng khi cái chính hỏng |
| **RAG** | Truy xuất tài liệu liên quan rồi đưa vào prompt để model trả lời chính xác |
| **Re-ranking** | Chấm điểm lại kết quả truy xuất để chọn cái tốt nhất |
| **Perplexity** | Độ "bất ngờ" của từ; từ dễ đoán = ít thông tin = nén được |
| **SSE (streaming)** | Server đẩy dữ liệu từng mẩu qua kết nối giữ mở |
| **Tenant isolation** | Cô lập dữ liệu giữa các khách hàng khác nhau |
| **Fail-open vs Fail-fast** | Lỗi phụ trợ thì bỏ qua (open); lỗi cấu hình thì dừng ngay (fast) |
| **Observability** | Đo lường hệ thống qua metrics/logs để hiểu hành vi |
| **Idempotency / Determinism** | Cùng input cho cùng output (điều kiện để cache & gộp) |

---

## 8. Luồng đi của một request — kể lại thành câu chuyện

Giả sử ứng dụng của bạn hỏi "Thủ đô Việt Nam là gì?":

1. Request đến gateway kèm **Virtual Key**. Gateway xác thực → hợp lệ, gắn **Tenant**.
2. Kiểm tra định dạng OpenAI → đúng chuẩn.
3. **Collapser** kiểm tra: có ai đang hỏi y hệt không? Không → đi tiếp.
4. **Cache** tính embedding, tìm câu tương tự trong tenant. Cosine 0.95 ≥ 0.92 → **Cache Hit!**
   Trả kết quả cũ ngay, **không gọi provider**, tiết kiệm token + độ trễ. Ghi metric hit.

Nếu là câu mới lạ (Cache Miss):
5. **Context Worker** kiểm tra lịch sử có quá dài không → nếu có thì tóm tắt (nền).
6. **Compressor** nén prompt để giảm token.
7. **Router** chọn key còn nhiều hạn mức nhất, gọi provider.
   - Provider A trả 429 → phạt cooldown, thử **fallback** sang B.
   - B trả về 200 thành công.
8. Kết quả được **lưu vào cache** (cho lần sau), **ghi metric** độ trễ, rồi trả về client
   đúng **định dạng OpenAI**.

Mọi lỗi trên đường đi đều được bọc về định dạng lỗi OpenAI chuẩn, kèm `request_id`, và không
bao giờ để lộ khóa thật.

---

## 9. Ghi nhớ một câu

> **Cloak Gate là một lớp proxy thông minh, tương thích OpenAI ở cổng vào, đa provider ở cổng
> ra — bảo vệ API key, tiết kiệm token & độ trễ bằng cache/nén/gộp request, tăng độ bền bằng
> routing + fallback, và đẩy chi phí AI phụ trợ về phần cứng cục bộ thay vì token bên ngoài.**
