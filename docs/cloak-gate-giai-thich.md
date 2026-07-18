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

```mermaid
graph LR
    A[Ứng dụng của bạn] -->|base_url trỏ về đây| B[🛡️ Cloak Gate\nNgười lễ tân trung gian]
    B -->|key thật, tự chọn| P1[OpenAI]
    B -->|key thật, tự chọn| P2[Groq]
    B -->|key thật, tự chọn| P3[Gemini]
    B -->|key thật, tự chọn| P4[...]

    style B fill:#4f46e5,color:#fff
```

---

## 2. Ba nguyên tắc thiết kế cốt lõi

| Nguyên tắc | Nghĩa là gì | Vì sao quan trọng |
| --- | --- | --- |
| **Zero Code Change** | Chỉ đổi 1 dòng `base_url` trong code hiện có | Không phải viết lại ứng dụng, tích hợp trong vài phút |
| **Drop-in Infrastructure** | Chạy toàn bộ hệ thống bằng 1 lệnh `docker compose up` | Không phải cài đặt thủ công từng dịch vụ |
| **An toàn theo mặc định** | Mọi request phải xác thực; API key thật không bao giờ lộ | Chống lạm dụng và rò rỉ khóa |

---

## 3. "OpenAI-compatible" nghĩa là gì? (Điểm hay gây hiểu nhầm)

**"Tương thích OpenAI" mô tả GIAO DIỆN PHÍA CLIENT, không phải giới hạn provider phía sau.**

```mermaid
graph TB
    subgraph Client["Phía Client (Northbound)"]
        App[Ứng dụng / OpenAI SDK]
    end

    subgraph GW["Cloak Gate"]
        IN[Ingress\nOpenAI-compatible API]
        CORE[Core Engine\nCache · Routing · Fallback · RAG]
        OUT[Egress Adapters]
    end

    subgraph Providers["Phía Provider (Southbound)"]
        P1[OpenAI]
        P2[Groq]
        P3[Gemini]
        P4[Anthropic]
        P5[...]
    end

    App -->|POST /v1/chat/completions\nngôn ngữ OpenAI| IN
    IN --> CORE
    CORE --> OUT
    OUT -->|OpenAI API| P1
    OUT -->|Groq API| P2
    OUT -->|Gemini API| P3
    OUT -->|Anthropic API| P4
    OUT -->|...| P5

    style IN fill:#16a34a,color:#fff
    style CORE fill:#4f46e5,color:#fff
    style OUT fill:#b45309,color:#fff
```

Tại sao chọn chuẩn OpenAI ở cổng vào:
- Định dạng Chat Completions của OpenAI đã thành **chuẩn de-facto** của cả ngành.
- Người dùng đang xài OpenAI SDK chỉ cần đổi `base_url` → đạt mục tiêu Zero Code Change.
- Gateway có **một schema duy nhất** để làm cache, routing, fallback, chuẩn hóa lỗi.

Giới hạn: nếu client dùng API native khác (Anthropic Messages, Gemini native...) thì đổi
`base_url` chưa đủ — cần thêm ingress adapter riêng. **OpenAI là tiếng phổ thông ở cổng
vào, không phải nhà cung cấp duy nhất.**

---

## 4. Kiến trúc tổng thể

```mermaid
graph TB
    Client[Ứng dụng người dùng\nOpenAI SDK] -->|Virtual Key| GW

    subgraph Docker["🐳 Docker Compose — 4 dịch vụ"]
        GW[API_Gateway\nFastAPI · LiteLLM]
        Redis[(Redis\nSemantic Cache)]
        Qdrant[(Qdrant\nVector DB · RAG)]
        MQ[[RabbitMQ\nMessage Broker]]

        GW <--> Redis
        GW <--> Qdrant
        GW <--> MQ
    end

    GW -->|Provider Key thật| P1[OpenAI]
    GW -->|Provider Key thật| P2[Groq]
    GW -->|Provider Key thật| P3[Gemini]

    Monitor[Prometheus\nGrafana] -.scrape /metrics.- GW
    Alert[Telegram / Discord] -.webhook cảnh báo.- GW

    style GW fill:#4f46e5,color:#fff
    style Docker fill:#f0f9ff,stroke:#0ea5e9
```

### Pipeline xử lý request (thứ tự có chủ đích)

```mermaid
flowchart LR
    R[Request] --> A1

    A1{Auth\nR2} -->|401| ERR[Lỗi]
    A1 -->|OK| A2

    A2{Schema\nValidation R1} -->|400/404| ERR
    A2 -->|OK| A3

    A3[Request\nCollapser R5] --> A4

    A4{Semantic\nCache R7} -->|HIT| RESP[Response]
    A4 -->|MISS| A5

    A5[RAG + Context\nWorker R9·R10] --> A6

    A6[Prompt\nCompressor R8] --> A7

    A7[Router\nR3·R4] --> PROV[Provider]
    PROV --> RESP

    style A4 fill:#16a34a,color:#fff
    style A7 fill:#4f46e5,color:#fff
    style ERR fill:#dc2626,color:#fff
    style RESP fill:#15803d,color:#fff
```

> **Nguyên tắc:** loại bỏ việc tốn kém **càng sớm càng tốt**. Auth rẻ nhất → kiểm tra trước;
> gọi Provider đắt nhất → để cuối cùng.

---

## 5. Giải thích từng thành phần + lý thuyết đằng sau

### 5.1. Xác thực & Virtual Key — "chìa khóa ảo"

**Vấn đề:** Không thể đưa API key thật cho client (họ sẽ lạm dụng hoặc làm lộ).

```mermaid
sequenceDiagram
    participant C as Client
    participant GW as Cloak Gate
    participant P as Provider

    C->>GW: POST /v1/chat/completions\nAuthorization: Bearer vk-abc123 (Virtual Key)
    GW->>GW: Tra cứu vk-abc123 → Tenant A\nKiểm tra status + rate limit
    alt Virtual Key không hợp lệ / hết hạn / vượt hạn mức
        GW-->>C: 401 / 429 (định dạng OpenAI)
    else Hợp lệ
        GW->>P: POST request\nAuthorization: Bearer sk-real-key (Provider Key thật)
        Note over C,P: Client không bao giờ thấy Provider Key
        P-->>GW: Response
        GW-->>C: Response (Provider Key bị loại bỏ)
    end
```

Lý thuyết liên quan:
- **Tenant isolation:** mỗi Virtual Key → một Tenant → dữ liệu cache/RAG không rò rỉ chéo.
- Virtual Key lưu dạng **hash** — DB bị lộ thì khóa vẫn an toàn.
- **Rate limit theo Virtual Key:** chống một client chiếm hết tài nguyên.

---

### 5.2. Router nhận biết Rate Limit — "chọn tổng đài rảnh"

**Vấn đề:** Nhiều free key, gọi mù thì dễ 429.

```mermaid
graph TB
    R[Router] --> Q{Tìm key\ntốt nhất}

    Q --> K1["Key A\nremaining: 45 ✅"]
    Q --> K2["Key B\nremaining: 12 ✅"]
    Q --> K3["Key C\n⏸️ cooldown 58s"]
    Q --> K4["Key D\nremaining: 0 ❌"]

    K1 -->|Điểm cao nhất| SELECT[✅ Chọn Key A]

    SELECT --> P[Gọi Provider]
    P -->|Header: x-ratelimit-remaining: 44| UPDATE[Cập nhật\nremaining = 44]
    P -->|HTTP 429| COOL["⏸️ Key A cooldown 60s\nremaining = 0"]
```

Cách hoạt động:
- Provider trả header `x-ratelimit-remaining-*` → Router cập nhật **chính xác**.
- Chưa có header → Router **tự trừ 1** (ước lượng thận trọng).
- Bị 429 → **cooldown 60s**, hạn mức về 0, loại khỏi danh sách.
- Đây là **stateful load balancing** — khác round-robin vì dựa trên sức khỏe thực tế của key.

---

### 5.3. Fallback động — "tổng đài A hỏng thì gọi B"

```mermaid
flowchart TD
    START[Gọi Provider A\ngpt-4] -->|429 hoặc 5xx hoặc timeout| F1

    F1[Fallback 1\nGroq · llama-70b] -->|429 hoặc 5xx| F2
    F1 -->|200 ✅| SUCCESS[Trả kết quả về client]

    F2[Fallback 2\nGemini · gemini-pro] -->|429 hoặc 5xx| EXHAUST
    F2 -->|200 ✅| SUCCESS

    EXHAUST[Cạn danh sách fallback] --> ERR[502 Bad Gateway\nOpenAI error format]

    style SUCCESS fill:#15803d,color:#fff
    style ERR fill:#dc2626,color:#fff
    style EXHAUST fill:#7c3aed,color:#fff
```

Mẫu thiết kế: **graceful degradation** — thà dùng model yếu hơn còn hơn không trả lời được.
Giới hạn tổng số lần thử: 1–10 (mặc định 3) để tránh loop vô hạn.

---

### 5.4. Request Collapsing — "gộp câu hỏi trùng"

**Vấn đề:** 100 người cùng hỏi y hệt → gọi provider 100 lần là lãng phí.

```mermaid
sequenceDiagram
    participant C1 as Client 1
    participant C2 as Client 2
    participant C3 as Client 3
    participant RC as Request Collapser
    participant P as Provider

    C1->>RC: "Thủ đô VN là gì?" hash=X
    RC->>P: Gọi Provider (lần DUY NHẤT)
    C2->>RC: "Thủ đô VN là gì?" hash=X
    Note over RC: hash X đang in-flight → đăng ký chờ
    C3->>RC: "Thủ đô VN là gì?" hash=X
    Note over RC: hash X đang in-flight → đăng ký chờ
    P-->>RC: Response "Hà Nội"
    RC-->>C1: "Hà Nội"
    RC-->>C2: "Hà Nội"
    RC-->>C3: "Hà Nội"
    Note over RC: Giải phóng hash X
```

Kỹ thuật **single-flight**: khóa băm = `hash(tenant + model + nội dung chuẩn hóa)`.
Không gộp khi: `temperature > 0` (ngẫu nhiên), `n > 1`, hoặc `stream = true`.

---

### 5.5. Semantic Cache — "trí nhớ theo ý nghĩa"

**Vấn đề:** Cache thông thường chỉ khớp khi câu hỏi giống **từng chữ**.

#### Lý thuyết Embedding & Cosine Similarity

```mermaid
graph LR
    subgraph Embedding["Không gian Vector (hình dung 2D)"]
        V1["'Thủ đô VN là gì?'\n→ vector [0.8, 0.6]"]
        V2["'VN có thủ đô nào?'\n→ vector [0.82, 0.57]"]
        V3["'Trời hôm nay thế nào?'\n→ vector [0.1, 0.9]"]
    end

    V1 <-->|cosine = 0.98 ✅ HIT| V2
    V1 <-->|cosine = 0.41 ❌ MISS| V3
```

#### Luồng tra cứu cache

```mermaid
flowchart TD
    Q[Câu hỏi mới] --> E[Tính Embedding\nFastEmbed · CPU · không gọi API]
    E --> S[Tìm trong Redis\ncùng Tenant · chưa hết TTL]
    S --> CMP{Cosine Similarity\nvới mục gần nhất}

    CMP -->|≥ 0.92\nCache HIT| RETURN[Trả kết quả cũ\n⚡ không gọi Provider]
    CMP -->|< 0.92\nCache MISS| CALL[Gọi Provider]
    CALL --> STORE[Lưu kết quả vào cache\ntheo Tenant · TTL 3600s]
    STORE --> RETURN2[Trả kết quả mới]

    ERR[Redis lỗi /\nEmbed lỗi] -->|fail-open| CALL

    style RETURN fill:#15803d,color:#fff
    style CMP fill:#4f46e5,color:#fff
```

**"Chi phí bằng 0":** embedding chạy **cục bộ trên CPU** — tốn điện, không tốn token API.

---

### 5.6. Nén Prompt thích ứng — "rút gọn câu hỏi"

```mermaid
flowchart TD
    PROMPT[Prompt gốc\n1000 tokens] --> H[Tầng 1: Heuristic\nCPU · luôn chạy]
    H -->|Gộp khoảng trắng\nChuẩn hóa JSON/Markdown| H2[Prompt sau heuristic\n~920 tokens]

    H2 --> CHECK{Bật nén sâu\nvà có GPU?}
    CHECK -->|Không| DONE
    CHECK -->|Có| DEEP[Tầng 2: LLMLingua\nPerplexity-based · GPU]

    DEEP --> RATIO{Tỷ lệ nén\n> 50% token gốc?}
    RATIO -->|Còn ≥ 50%\nan toàn| DONE[Prompt nén\ngửi tới Router]
    RATIO -->|< 50%\nnghi mất thông tin| FALLBACK[⚠️ Dùng prompt GỐC]

    TIMEOUT[Timeout 5s] --> FALLBACK
    ERROR[Lỗi nén] --> FALLBACK

    style DONE fill:#15803d,color:#fff
    style FALLBACK fill:#b45309,color:#fff
```

**Lý thuyết Perplexity:** từ "dễ đoán" = ít thông tin = nén được. Ví dụ "Thủ đô của" rất dễ
đoán tiếp theo là "Việt Nam" → có thể rút gọn; từ tên riêng, số liệu thì "bất ngờ" → giữ lại.

---

### 5.7. Context Worker — "quản lý trí nhớ hội thoại dài"

```mermaid
flowchart TD
    HIST[Lịch sử hội thoại\n5000 tokens] --> CHECK{Vượt ngưỡng\n2000 tokens?}

    CHECK -->|Không| SEND[Gửi nguyên vẹn\ntới Provider]
    CHECK -->|Có| SPLIT[Tách lịch sử]

    SPLIT --> OLD[Tin cũ\n&gt; 6 tin gần nhất]
    SPLIT --> RECENT[K=6 tin gần nhất]

    OLD -->|Đẩy vào RabbitMQ\nxử lý nền · không block| WORKER[Celery Worker\nTóm tắt bằng LLM]
    WORKER -->|Xong| SAVE[Lưu tóm tắt\ntheo session]

    RECENT --> BUILD[Dựng Prompt]
    SAVE -->|Tóm tắt sẵn| BUILD
    OLD -->|Tóm tắt chưa xong| TRUNCATE[Cắt bớt lịch sử\n≤ ngưỡng token]
    TRUNCATE --> BUILD

    BUILD --> FINAL["[tóm tắt] + [6 tin gần] + [câu mới]\n→ Router"]

    style BUILD fill:#4f46e5,color:#fff
    style FINAL fill:#15803d,color:#fff
```

**Chiến lược lai Summary + K-Recent:** giữ ngữ cảnh quan trọng nhất (gần đây) + tóm lược quá
khứ → model không bị quên mạch hội thoại mà cũng không vượt giới hạn token.

---

### 5.8. RAG Plugin — "trả lời dựa trên tài liệu của bạn"

**RAG = Retrieval-Augmented Generation**

#### A. Nạp tài liệu (Ingest)

```mermaid
flowchart LR
    DOC[Tài liệu\nPDF·DOCX·TXT·MD\n≤ 50MB] --> VALID{Validate\nđịnh dạng & kích thước}
    VALID -->|Không hợp lệ| ERR[❌ Từ chối · lỗi OpenAI]
    VALID -->|OK| CHUNK[Chunk\n512 tokens\noverlap 64]
    CHUNK --> EMBED[Embedding\nFastEmbed · CPU]
    EMBED -->|Lỗi ở bất kỳ chunk| ABORT[❌ Hủy toàn bộ\ntính nguyên tử]
    EMBED -->|Thành công| STORE[Lưu Qdrant\ntheo Tenant]

    style ERR fill:#dc2626,color:#fff
    style ABORT fill:#dc2626,color:#fff
    style STORE fill:#15803d,color:#fff
```

#### B. Truy vấn — mẫu Retrieve → Re-rank

```mermaid
flowchart LR
    Q[Câu hỏi] --> VEC[Tính Embedding]
    VEC --> FETCH[Lấy 20 đoạn ứng viên\ntừ Qdrant\ncùng Tenant]
    FETCH --> RERANK[Re-ranker\nbge-reranker-base · ONNX · CPU\nChấm điểm kỹ hơn]
    RERANK --> TOP3[Top 3 đoạn\nchính xác nhất]
    TOP3 --> CTX[Chèn vào Context\ngửi tới Model]

    style FETCH fill:#b45309,color:#fff
    style RERANK fill:#4f46e5,color:#fff
    style TOP3 fill:#15803d,color:#fff
```

**Tại sao 2 tầng?**
- Vector search: **nhanh** nhưng thô → lấy 20 ứng viên.
- Re-ranker: **chính xác** nhưng chậm → tinh lọc còn 3.
- Kết hợp = cân bằng tốc độ vs độ chính xác.

---

### 5.9. Streaming (SSE) — "trả lời từng chữ"

```mermaid
sequenceDiagram
    participant C as Client
    participant GW as Cloak Gate
    participant P as Provider

    C->>GW: POST /v1/chat/completions\nstream: true
    GW->>P: Forward request

    Note over GW,P: Kết nối HTTP giữ mở

    P-->>GW: chunk 1: {"delta": "Hà"}
    GW-->>C: data: {"delta": "Hà"}

    P-->>GW: chunk 2: {"delta": " Nội"}
    GW-->>C: data: {"delta": " Nội"}

    P-->>GW: chunk N: ...
    GW-->>C: data: ...

    P-->>GW: [stream end]
    GW-->>C: data: [DONE]

    Note over GW,C: Nếu lỗi giữa chừng → gửi chunk lỗi,\nĐỌNG gửi [DONE], đóng luồng
    Note over C,GW: Nếu client ngắt → hủy request tới Provider\ntrong vòng 5 giây
```

Chunk được chuyển tiếp **nguyên vẹn, theo thứ tự, không gộp**. `[DONE]` chỉ gửi khi kết thúc
bình thường — client dùng điều này để phân biệt hoàn tất vs lỗi.

---

### 5.10. Observability — "đo lường để biết hiệu quả"

```mermaid
graph LR
    subgraph CloakGate["Cloak Gate"]
        GW[API Gateway]
        GW -->|ghi| M1[cache_hits_total\ncounter]
        GW -->|ghi| M2[cache_misses_total\ncounter]
        GW -->|ghi| M3[provider_429_total\ncounter · nhãn provider]
        GW -->|ghi| M4[tokens_saved_total\ncounter · nhãn nguồn]
        GW -->|ghi| M5[request_latency_ms\nhistogram · nhãn provider]
    end

    subgraph Monitor["Monitoring Stack"]
        PROM[Prometheus\nscrape /metrics mỗi 15s]
        GRAF[Grafana\nDashboard]
    end

    M1 & M2 & M3 & M4 & M5 -->|GET /metrics| PROM
    PROM --> GRAF

    style PROM fill:#e85d04,color:#fff
    style GRAF fill:#1e3a5f,color:#fff
```

**Nguyên tắc fail-open:** lỗi ghi metric → bỏ qua, **không làm hỏng request**. Đo lường là
phụ trợ, không phải điều kiện bắt buộc để phục vụ user.

---

### 5.11. Alerting — "báo động khi có sự cố"

```mermaid
flowchart TD
    WINDOW[Cửa sổ 5 phút\ntheo dõi lỗi Provider] --> CALC[Tính tỷ lệ lỗi\n= lỗi / tổng request]
    CALC --> CHECK{≥ 20 request\nvà tỷ lệ lỗi ≥ 50%?}

    CHECK -->|Không| WAIT[Tiếp tục theo dõi]
    CHECK -->|Có| COOL{Đang trong\ncooldown 15 phút?}

    COOL -->|Có| SKIP[Bỏ qua\nchống spam]
    COOL -->|Không| SEND[Gửi Webhook\nTelegram / Discord]

    SEND -->|Thành công| RESET[Bắt đầu cooldown 15 phút]
    SEND -->|Thất bại| RETRY[Retry tối đa 3 lần\ncách 30s]
    RETRY -->|Vẫn thất bại| LOG[Ghi log\ndừng gửi sự kiện này]

    style SEND fill:#4f46e5,color:#fff
    style SKIP fill:#b45309,color:#fff
    style LOG fill:#dc2626,color:#fff
```

---

### 5.12. Config & Quản lý bí mật

```mermaid
flowchart TD
    START[Cloak Gate khởi động] --> LOAD[Đọc config.yaml]
    LOAD --> VAL{Config hợp lệ?}

    VAL -->|Thiếu trường / sai định dạng| FAIL1[❌ Dừng khởi động\nLog: tên trường bị lỗi\nKHÔNG in giá trị bí mật]
    VAL -->|OK| KEYS[Nạp Provider Keys\ntừ ENV / secret file]

    KEYS --> KVAL{Tìm thấy\ntất cả keys?}
    KVAL -->|Thiếu key| FAIL2[❌ Dừng khởi động\nLog: tên key bị thiếu\nKHÔNG in giá trị]
    KVAL -->|OK| READY[✅ Mở cổng\nSẵn sàng nhận request]

    style FAIL1 fill:#dc2626,color:#fff
    style FAIL2 fill:#dc2626,color:#fff
    style READY fill:#15803d,color:#fff
```

**Fail-fast:** sai config → chết sớm có lỗi rõ ràng, tốt hơn là chạy dở rồi lỗi giữa chừng.

---

### 5.13. Xử lý lỗi chuẩn hóa

```mermaid
graph TB
    subgraph Sources["Nguồn lỗi"]
        E1[Body không phải JSON]
        E2[Thiếu trường bắt buộc]
        E3[Virtual Key sai / hết hạn]
        E4[Model không tồn tại]
        E5[Vượt hạn mức]
        E6[Cạn fallback]
        E7[Lỗi upstream Provider]
        E8[Lỗi nội bộ]
    end

    subgraph Mapper["Error_Mapper"]
        EM[Chuẩn hóa về\nđịnh dạng OpenAI\n+ request_id\n- KHÔNG lộ key/stack trace]
    end

    subgraph Output["Phản hồi client"]
        R400[400 invalid_request_error]
        R401[401 authentication_error]
        R404[404 model not found]
        R429[429 rate_limit_error]
        R500[500 api_error]
        R502[502 api_error]
    end

    E1 & E2 --> EM --> R400
    E3 --> EM --> R401
    E4 --> EM --> R404
    E5 --> EM --> R429
    E8 --> EM --> R500
    E6 & E7 --> EM --> R502

    style EM fill:#4f46e5,color:#fff
```

---

## 6. Ngăn xếp công nghệ (Tech Stack) và lý do chọn

```mermaid
graph TB
    subgraph Stack["Tech Stack v2.0"]
        direction LR
        GW["🐍 FastAPI + LiteLLM\nAsync · multi-provider adapter"]
        CACHE["⚡ Redis + FastEmbed\nCache nhanh · embed local CPU"]
        VDB["🔍 Qdrant gRPC\nVector search · tenant filter"]
        RERANK["🎯 bge-reranker + ONNX\nRe-rank cục bộ CPU"]
        MQ["🐇 RabbitMQ + Celery\nTách tác vụ nền"]
        COMPRESS["✂️ LLMLingua\nNén perplexity · GPU tuỳ chọn"]
        OBS["📊 Prometheus + Grafana\nMetrics chuẩn công nghiệp"]
        INFRA["🐳 Docker Compose\n1 lệnh triển khai"]
    end
```

**Triết lý chung:** đẩy chi phí AI phụ trợ (embedding, re-ranking, nén) về **phần cứng cục
bộ** — tốn điện thay vì tốn token API bên ngoài.

---

## 7. Bảng tra cứu khái niệm lý thuyết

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
| **Fail-open** | Lỗi thành phần phụ trợ → bỏ qua, request vẫn chạy |
| **Fail-fast** | Lỗi cấu hình khi khởi động → dừng ngay, báo rõ nguyên nhân |
| **Observability** | Đo lường hệ thống qua metrics/logs để hiểu hành vi |
| **Idempotency / Determinism** | Cùng input cho cùng output — điều kiện để cache & gộp request |
| **Single-flight** | Kỹ thuật chỉ thực thi một lần cho nhiều request trùng nhau |
| **Graceful degradation** | Chất lượng giảm có kiểm soát thay vì dừng hẳn khi có sự cố |

---

## 8. Luồng đi của một request — kể lại thành câu chuyện

```mermaid
sequenceDiagram
    participant App as Ứng dụng
    participant GW as Cloak Gate
    participant Cache as Semantic Cache
    participant Router as Router
    participant PA as Provider A
    participant PB as Provider B (fallback)

    App->>GW: "Thủ đô VN là gì?" + Virtual Key
    GW->>GW: ✅ Xác thực key → Tenant A
    GW->>GW: ✅ Schema đúng định dạng OpenAI

    GW->>Cache: Tìm câu tương tự (cosine ≥ 0.92)?
    alt Cache HIT (cosine = 0.95)
        Cache-->>App: ⚡ Trả kết quả cũ — không gọi provider
    else Cache MISS
        GW->>GW: Nén prompt (−8%)
        GW->>Router: Chọn key tốt nhất
        Router->>PA: Gọi Provider A
        PA-->>Router: ❌ 429 Too Many Requests
        Router->>Router: Cooldown Provider A 60s
        Router->>PB: Fallback → Provider B
        PB-->>Router: ✅ 200 "Hà Nội"
        Router->>Cache: Lưu vào cache (TTL 3600s)
        Router-->>App: Response chuẩn OpenAI + request_id
    end
```

---

## 9. Ghi nhớ một câu

> **Cloak Gate là một lớp proxy thông minh, tương thích OpenAI ở cổng vào, đa provider ở
> cổng ra — bảo vệ API key bằng Virtual Key & Tenant isolation, tiết kiệm token & độ trễ
> bằng semantic cache / nén prompt / request collapsing, tăng độ bền bằng stateful routing
> và fallback động, và đẩy chi phí AI phụ trợ về phần cứng cục bộ thay vì token bên ngoài.**
