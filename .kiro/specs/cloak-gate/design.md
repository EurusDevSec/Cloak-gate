# Tài liệu Thiết kế: Cloak Gate

## Overview

Cloak Gate là một middleware tương thích chuẩn OpenAI, đứng giữa ứng dụng của người dùng và các nhà cung cấp LLM (Provider). Hệ thống được xây dựng theo kiến trúc microservices, đóng gói bằng Docker Compose, và tuân thủ ba nguyên tắc thiết kế cốt lõi:

- **Zero Code Change:** Người dùng chỉ đổi `base_url` trong SDK OpenAI hiện có để trỏ về Cloak Gate. Mọi endpoint, định dạng request/response và định dạng lỗi đều tương thích chuẩn OpenAI.
- **Drop-in Infrastructure:** Toàn bộ hệ thống (API_Gateway, Redis, Vector_DB, message broker) triển khai bằng một lệnh `docker compose up`.
- **An toàn theo mặc định:** Mọi request phải được xác thực bằng Virtual_Key; Provider_Key được lưu phía server và không bao giờ lộ ra client, log, hoặc metrics.

Tài liệu thiết kế này bám sát 15 requirement trong `requirements.md`. Mục tiêu kỹ thuật là đạt được: giảm lỗi 429 nhờ định tuyến nhận biết rate limit và fallback động (R3, R4), giảm token/độ trễ nhờ semantic cache và nén prompt (R7, R8), gộp request trùng lặp (R5), quản trị ngữ cảnh hội thoại dài (R9), truy xuất RAG cục bộ chi phí bằng 0 token (R10), và quan sát/cảnh báo vận hành (R11, R12).

### Bảng ánh xạ Requirement → Thành phần

| Requirement | Thành phần chịu trách nhiệm chính |
| --- | --- |
| R1 Cổng API OpenAI | API_Gateway, Schema_Validator |
| R2 Xác thực & Virtual Key | Auth_Middleware, Tenant_Context |
| R3 Định tuyến rate-limit | Router, RateLimit_State_Store |
| R4 Fallback động | Router, Fallback_Executor |
| R5 Request Collapsing | Request_Collapser |
| R6 Streaming SSE | Streaming_Handler |
| R7 Semantic Cache | Semantic_Cache, Embedding_Engine |
| R8 Nén Prompt | Prompt_Compressor |
| R9 Context Worker | Context_Worker, Message_Broker |
| R10 RAG Plugin | RAG_Plugin, Vector_DB, Re_Ranker |
| R11 Observability | Observability_Service |
| R12 Alerting | Alerting_Service |
| R13 Config & Secrets | Config_Loader, Secret_Manager |
| R14 Docker | docker-compose.yml, Health_Service |
| R15 Xử lý lỗi | Error_Mapper (xuyên suốt mọi thành phần) |

## Architecture

### Ngăn xếp công nghệ (Tech Stack v2.0)

| Lớp | Công nghệ | Vai trò |
| --- | --- | --- |
| API Gateway Core | Python 3.11 + FastAPI + LiteLLM | Xử lý bất đồng bộ (async), chuẩn hóa giao tiếp OpenAI, hỗ trợ streaming |
| Semantic Cache | Redis + FastEmbed (`all-MiniLM-L6-v2`) | Nhúng vector cục bộ trên CPU, lưu cache và mapping kết quả |
| Vector DB (RAG) | Qdrant (gRPC) | Lưu embedding tài liệu, truy xuất theo tenant |
| Re-ranker | bge-reranker-base qua ONNX Runtime | Chấm điểm lại đoạn văn cục bộ trên CPU |
| Context Worker | RabbitMQ + Celery | Tách luồng tóm tắt hội thoại bất đồng bộ |
| Compression | Heuristic (CPU) + LLMLingua (tùy chọn GPU) | Nén prompt giảm token |
| Observability | Prometheus + Grafana | Thu thập metrics, trực quan hóa |
| Đóng gói | Docker + Docker Compose | Triển khai một lệnh |

### Sơ đồ kiến trúc tổng thể

```mermaid
graph TB
    Client[Ứng dụng người dùng<br/>OpenAI SDK] -->|base_url + Virtual_Key| GW

    subgraph Cloak_Gate
        GW[API_Gateway<br/>FastAPI] --> Auth[Auth_Middleware]
        Auth --> Validator[Schema_Validator]
        Validator --> Pipeline[Request Pipeline]

        subgraph Pipeline_Detail[Request Pipeline]
            direction TB
            Collapser[Request_Collapser] --> Cache[Semantic_Cache]
            Cache --> RAG[RAG_Plugin]
            RAG --> Ctx[Context_Worker]
            Ctx --> Comp[Prompt_Compressor]
            Comp --> Router[Router<br/>rate-limit-aware + fallback]
        end

        Pipeline --> Pipeline_Detail
        Router --> Stream[Streaming_Handler]

        Cache <--> Embed[Embedding_Engine<br/>FastEmbed CPU]
        RAG <--> Reranker[Re_Ranker<br/>ONNX CPU]
        Cache <--> Redis[(Redis)]
        RAG <--> Qdrant[(Qdrant)]
        Ctx <--> Broker[[RabbitMQ]]

        Router --> ErrMap[Error_Mapper]
        Obs[Observability_Service] -.metrics.- Pipeline_Detail
        Alert[Alerting_Service] -.theo dõi tỷ lệ lỗi.- Router
    end

    Router -->|Provider_Key| P1[Provider: Groq]
    Router -->|Provider_Key| P2[Provider: Gemini]
    Router -->|Provider_Key| P3[Provider: OpenAI]

    Obs --> Prometheus[Prometheus/Grafana]
    Alert --> Webhook[Telegram/Discord]
```

### Luồng xử lý request `POST /v1/chat/completions`

```mermaid
sequenceDiagram
    participant C as Client
    participant GW as API_Gateway
    participant A as Auth_Middleware
    participant RC as Request_Collapser
    participant SC as Semantic_Cache
    participant CW as Context_Worker
    participant PC as Prompt_Compressor
    participant R as Router
    participant P as Provider

    C->>GW: POST /v1/chat/completions + Bearer Virtual_Key
    GW->>A: Xác thực Virtual_Key
    alt Virtual_Key không hợp lệ/thu hồi/hết hạn
        A-->>C: 401 error (định dạng OpenAI)
    else Hợp lệ
        A->>GW: Gắn Tenant vào request context
        GW->>GW: Kiểm tra schema OpenAI
        alt Schema sai / model không hỗ trợ
            GW-->>C: 400/404 error (định dạng OpenAI)
        else Hợp lệ
            GW->>RC: Chuyển tiếp (nếu deterministic & non-stream)
            RC->>SC: Kiểm tra cache
            alt Cache_Hit (>= ngưỡng)
                SC-->>C: Trả kết quả đã lưu
            else Cache_Miss
                SC->>CW: Quản lý context nếu vượt ngưỡng token
                CW->>PC: Nén prompt (nếu bật)
                PC->>R: Chọn Provider_Key theo rate limit
                R->>P: Gọi Provider (kèm fallback)
                P-->>R: Response / lỗi
                R->>SC: Ghi cache (nếu đủ điều kiện)
                R-->>C: Response (định dạng OpenAI)
            end
        end
    end
```

### Thứ tự pipeline và lý do

Thứ tự các thành phần trong pipeline được thiết kế có chủ đích:

1. **Auth trước tiên** (R2): không tiêu tốn tài nguyên nào cho request chưa xác thực.
2. **Schema validation** (R1): loại request sai định dạng trước khi vào logic nghiệp vụ.
3. **Request_Collapser** (R5): gộp sớm để tránh xử lý trùng lặp toàn bộ pipeline phía sau.
4. **Semantic_Cache** (R7): trả kết quả cache trước khi tốn công nén/định tuyến/gọi Provider.
5. **RAG + Context_Worker** (R9, R10): làm giàu và cắt gọn ngữ cảnh trước khi nén.
6. **Prompt_Compressor** (R8): nén ngay trước khi gửi để tối đa token tiết kiệm.
7. **Router** (R3, R4): chọn key và thực thi fallback ở bước cuối cùng gọi Provider.

Mỗi bước bỏ qua chính nó khi request không đủ điều kiện (streaming, temperature > 0, v.v.) và chuyển tiếp nguyên vẹn tới bước sau.

## Components and Interfaces

### API_Gateway

Thành phần lõi dựa trên FastAPI, expose các endpoint tương thích OpenAI.

**Endpoints (R1):**
- `POST /v1/chat/completions` — chat completions, hỗ trợ `stream`.
- `POST /v1/embeddings` — tạo embedding.
- `GET /v1/models` — danh sách model khả dụng (health check gần nhất thành công).
- `GET /health` — trạng thái sẵn sàng của hệ thống và phụ thuộc (R13.5, R14.6).
- `GET /metrics` — Prometheus exposition format (R11.1).

**Interface xử lý chính:**
```python
async def handle_chat_completion(
    request: ChatCompletionRequest,
    tenant: Tenant,
    request_id: str,
) -> ChatCompletionResponse | StreamingResponse | ErrorResponse
```

### Auth_Middleware (R2)

Xác thực Virtual_Key và gắn Tenant. Chạy trước mọi logic nghiệp vụ trên các route `/v1/*`.

```python
class AuthMiddleware:
    def authenticate(self, authorization_header: str | None) -> AuthResult:
        """
        Trả về AuthResult:
          - INVALID_MISSING: thiếu header / rỗng / sai scheme Bearer  -> 401
          - INVALID_UNKNOWN: token đúng định dạng nhưng không tồn tại -> 401
          - INVALID_INACTIVE: revoked/disabled/expired               -> 401
          - OK(tenant, virtual_key): hợp lệ
        """

    def check_rate_limit(self, vkey: VirtualKey, now: datetime) -> bool:
        """Trả True nếu còn trong hạn mức; False nếu đạt/vượt -> 429 (R2.6)."""
```

Parser Bearer token phải xử lý đúng các trường hợp biên: header rỗng, chỉ có `Bearer` không token, token rỗng sau tiền tố, sai scheme.

### Router (R3, R4)

Chọn Provider_Key dựa trên trạng thái rate limit ước lượng và thực thi fallback.

```python
class Router:
    def select_key(self, model: str, candidates: list[ProviderKeyState], now: datetime) -> ProviderKeyState | None:
        """
        Chọn Provider_Key có hạn mức khả dụng ước lượng cao nhất, loại bỏ key
        đang cooldown hoặc remaining_requests == 0. Tie-break bằng thứ tự cấu hình
        (registration_order nhỏ nhất). Trả None nếu không có ứng viên -> fallback.
        """

    def on_response_headers(self, key_id: str, headers: dict, now: datetime) -> None:
        """Cập nhật remaining_requests / remaining_tokens từ header trong <= 1s (R3.2)."""

    def on_request_sent(self, key_id: str) -> None:
        """Giảm remaining_requests đi 1, không âm (R3.3)."""

    def on_rate_limited(self, key_id: str, now: datetime, cooldown_s: int = 60) -> None:
        """Đặt cooldown và remaining_requests = 0 (R3.6)."""

    async def execute_with_fallback(self, request, fallback_chain: list[FallbackEntry]) -> RouteResult:
        """
        Thử tuần tự theo thứ tự khai báo. Retry khi 429/5xx/timeout(30s)/lỗi mạng.
        Dừng khi 2xx hoặc cạn danh sách (-> 502). Giới hạn max_retries [1..10], default 3.
        """
```

**Cấu trúc hàm ước lượng hạn mức khả dụng** dùng để so sánh khi chọn key:
`available_score(key) = min(remaining_requests, floor(remaining_tokens / avg_tokens_per_request))` — nhưng để đơn giản và bám requirement, thiết kế dùng `remaining_requests` là tiêu chí chính, `remaining_tokens` là tiêu chí phụ khi bằng điểm (chi tiết trong Data Models).

### Request_Collapser (R5)

Gộp các request giống hệt nhau đang in-flight.

```python
class RequestCollapser:
    def compute_hash(self, tenant_id: str, model: str, body: dict) -> str:
        """
        Chuẩn hóa body: trim văn bản, sắp khóa theo alphabet tăng dần,
        loại trường null/không đặt. Băm (tenant_id, model, normalized_body).
        """

    def is_collapsible(self, body: dict) -> bool:
        """False nếu temperature > 0, n > 1, hoặc stream == true (R5.3, R5.4)."""

    async def collapse_or_forward(self, key: str, coro_factory) -> Any:
        """
        Nếu key đang in-flight và số key < 1000: subscribe vào future đang chờ.
        Ngược lại: tạo request mới. Timeout 60s -> lỗi timeout cho mọi subscriber.
        Phân phối cùng kết quả/lỗi tới mọi subscriber rồi giải phóng key.
        """
```

### Semantic_Cache & Embedding_Engine (R7)

```python
class EmbeddingEngine:
    def embed(self, text: str) -> list[float]:
        """FastEmbed cục bộ trên CPU, không gọi mạng ngoài (R7.1)."""

class SemanticCache:
    def is_cacheable(self, body: dict) -> bool:
        """False nếu temperature > 0 hoặc stream == true (R7.6)."""

    async def lookup(self, tenant_id: str, prompt: str, now: datetime) -> CacheResult:
        """
        Nhúng prompt, tìm mục cùng tenant, chưa hết TTL, có cosine cao nhất.
        Hit nếu cosine >= threshold (default 0.92). Lỗi Redis/embed -> Miss (R7.8).
        """

    async def store(self, tenant_id: str, prompt: str, response: dict, ttl_s: int = 3600) -> None:
        """Ghi mục cache trong phạm vi tenant với TTL (R7.4, R7.5, R7.7)."""
```

Cách ly tenant: mọi key Redis mang tiền tố `tenant:{tenant_id}:cache:` để đảm bảo không rò rỉ chéo (R7.5).

### Prompt_Compressor (R8)

```python
class PromptCompressor:
    def compress_heuristic(self, prompt: str) -> str:
        """
        Thu gọn khoảng trắng liên tiếp thành 1, trim đầu/cuối, chuẩn hóa JSON/Markdown.
        GIỮ NGUYÊN nội dung trong code block và chuỗi trong dấu ngoặc kép (R8.2).
        """

    def compress(self, prompt: str, deep: bool, has_gpu: bool, timeout_s: int = 5) -> CompressResult:
        """
        Heuristic luôn áp dụng khi bật nén. Deep + GPU -> LLMLingua (>= 50% token gốc).
        Lỗi/timeout/vượt ngưỡng an toàn (< 50% token gốc) -> trả prompt gốc (R8.5-8.7).
        Ghi metrics token trước/sau/tỷ lệ (R8.4).
        """
```

### Context_Worker & Message_Broker (R9)

```python
class ContextWorker:
    def needs_summarization(self, history_tokens: int, threshold: int = 2000) -> bool:
        """True khi vượt ngưỡng token cấu hình [500..32000]."""

    def split_history(self, messages: list[Message], k: int = 6) -> tuple[list[Message], list[Message]]:
        """Trả (old_messages, k_recent) — k trong [1..50]."""

    async def enqueue_summary(self, session_id: str, old_messages: list[Message]) -> None:
        """Đưa vào RabbitMQ trong <= 100ms, không block main thread (R9.2)."""

    def build_prompt(self, summary: str | None, k_recent: list[Message], new_query: Message) -> list[Message]:
        """
        Nếu có summary: [summary] + [k_recent] + [new_query] (R9.3).
        Nếu summary thất bại/chưa xong: dùng lịch sử cắt bớt <= ngưỡng token,
        ưu tiên tin gần nhất (R9.4).
        """
```

Summary được cache theo `session_id` để tái sử dụng cho tới lần vượt ngưỡng kế tiếp (R9.6). Timeout summary mặc định 10s (R9.5).

### RAG_Plugin, Vector_DB & Re_Ranker (R10)

```python
class RAGPlugin:
    async def ingest(self, tenant_id: str, document: Document) -> IngestResult:
        """
        Validate định dạng (PDF/DOCX/TXT/MD) và kích thước (<= 50MB) (R10.6).
        Chunk 512 token, overlap 64. Embed cục bộ. Lưu Qdrant theo tenant (R10.1).
        Lỗi embed -> hủy toàn bộ ingest, không lưu vector nào (R10.7).
        """

    async def retrieve(self, tenant_id: str, query: str, top_k: int = 3) -> RetrieveResult:
        """
        Truy xuất <= 20 ứng viên từ Qdrant trong phạm vi tenant (R10.2).
        Re_Ranker chọn top-k (default 3) (R10.3). Chèn vào context (R10.4).
        Qdrant lỗi -> error OpenAI, không chèn đoạn nào (R10.5).
        """
```

### Observability_Service (R11) & Alerting_Service (R12)

```python
class ObservabilityService:
    def inc_cache(self, result: Literal["hit", "miss"]) -> None: ...
    def inc_provider_429(self, provider: str) -> None: ...
    def add_tokens_saved(self, source: Literal["nén prompt", "cache hit"], amount: int) -> None: ...
    def observe_latency(self, provider: str, latency_ms: float) -> None: ...
    def render_prometheus(self) -> str:
        """Exposition format trong <= 1000ms (R11.1). Lỗi metric lẻ không chặn request (R11.7)."""

class AlertingService:
    def evaluate(self, provider: str, window: ErrorWindow, now: datetime) -> AlertDecision:
        """
        Alert khi error_rate >= threshold (default 50%) trên >= 20 request trong
        cửa sổ (default 5 phút). Tôn trọng cooldown (default 15 phút) (R12.1, R12.5).
        """
    async def send(self, alert: Alert) -> None:
        """Gửi webhook trong <= 10s, kèm đủ trường (R12.2). Retry 3 lần, cách 30s (R12.3, R12.4)."""
```

### Config_Loader & Secret_Manager (R13)

```python
class ConfigLoader:
    def load(self, path: str, env: dict) -> Config:
        """
        Nạp Provider/Provider_Key/model mapping/ngưỡng cache/nén/context.
        Provider_Key lấy từ env/secret file, không nhúng mã nguồn (R13.2).
        Thiếu trường/sai định dạng/thiếu key -> dừng khởi động, log tên trường,
        KHÔNG in giá trị bí mật (R13.3, R13.4).
        """
```

### Error_Mapper (R15)

Thành phần dùng chung, chuẩn hóa mọi lỗi về định dạng OpenAI.

```python
class ErrorMapper:
    def to_openai_error(
        self, message: str, error_type: str, http_status: int,
        param: str | None = None, code: str | None = None, request_id: str = "",
    ) -> tuple[int, dict]:
        """
        Trả (http_status, {"error": {"message", "type", "param", "code"}}).
        Đảm bảo http_status khớp loại lỗi, đính kèm request_id (R15.1, R15.2, R15.6).
        Không bao giờ chứa Provider_Key/stack trace/config nội bộ (R15.4).
        """
```

## Data Models

### VirtualKey & Tenant (R2)

```python
@dataclass
class VirtualKey:
    token_hash: str            # lưu dạng hash, không lưu plaintext
    tenant_id: str
    status: Literal["active", "revoked", "disabled", "expired"]
    expires_at: datetime | None
    rate_limit: RateLimitConfig | None   # hạn mức request/cửa sổ thời gian

@dataclass
class Tenant:
    tenant_id: str
    display_name: str
```

### ProviderKeyState (R3)

```python
@dataclass
class ProviderKeyState:
    key_id: str
    provider: str
    registration_order: int          # dùng tie-break (R3.4)
    models: list[str]                # model ánh xạ tới key
    remaining_requests: int          # >= 0, khởi tạo = hạn mức cấu hình
    remaining_tokens: int            # >= 0, khởi tạo = hạn mức cấu hình
    cooldown_until: datetime | None  # None nếu không cooldown

    def is_available(self, model: str, now: datetime) -> bool:
        return (
            model in self.models
            and (self.cooldown_until is None or now >= self.cooldown_until)
            and self.remaining_requests > 0
        )

    def available_score(self) -> tuple[int, int]:
        # Tiêu chí chính: remaining_requests; phụ: remaining_tokens
        return (self.remaining_requests, self.remaining_tokens)
```

### FallbackEntry & Config (R4, R13)

```python
@dataclass
class FallbackEntry:
    provider: str
    model: str

@dataclass
class ModelRoute:
    requested_model: str
    fallback_chain: list[FallbackEntry]   # <= 10 mục, có thứ tự (R4.1)

@dataclass
class Config:
    providers: list[ProviderConfig]
    model_routes: dict[str, ModelRoute]
    cache_threshold: float = 0.92          # [0.0, 1.0]
    cache_ttl_s: int = 3600                # > 0
    compression_min_ratio: float = 0.5     # ngưỡng an toàn nén
    context_token_threshold: int = 2000    # [500, 32000]
    context_k_recent: int = 6              # [1, 50]
    summary_timeout_s: int = 10            # [1, 60]
    max_fallback_retries: int = 3          # [1, 10]
    provider_cooldown_s: int = 60
```

### CacheEntry (R7)

```python
@dataclass
class CacheEntry:
    tenant_id: str
    embedding: list[float]
    prompt: str
    response: dict
    created_at: datetime
    ttl_s: int

    def is_expired(self, now: datetime) -> bool:
        return (now - self.created_at).total_seconds() >= self.ttl_s
```

### Message & ConversationContext (R9)

```python
@dataclass
class Message:
    role: Literal["system", "user", "assistant"]
    content: str
    token_count: int

@dataclass
class ConversationContext:
    session_id: str
    summary: str | None
    messages: list[Message]
```

### OpenAIError (R15)

```python
@dataclass
class OpenAIError:
    message: str
    type: str
    param: str | None = None
    code: str | None = None
    # Bao bọc: {"error": {message, type, param, code}}
```

### CollapseKey (R5)

Khóa băm được tính từ bộ ba `(tenant_id, model, normalized_body)` với chuẩn hóa xác định (deterministic), đảm bảo hai request giống nhau về mặt ngữ nghĩa cho ra cùng một khóa.

## Correctness Properties

*Một property (thuộc tính) là một đặc điểm hoặc hành vi phải đúng trên mọi lần thực thi hợp lệ của hệ thống — về bản chất là một phát biểu hình thức về những gì hệ thống phải làm. Các property đóng vai trò cầu nối giữa đặc tả dạng ngôn ngữ tự nhiên và các bảo đảm đúng đắn có thể kiểm chứng tự động.*

Các property dưới đây được rút ra từ phần prework, đã qua bước hợp nhất để loại bỏ trùng lặp. Mỗi property đều là phát biểu lượng hóa phổ quát ("với mọi") và tham chiếu về acceptance criteria mà nó kiểm chứng.

### Property 1: Danh sách model khả dụng phản ánh đúng trạng thái health

*Với mọi* tập model được cấu hình kèm trạng thái health check của chúng, `GET /v1/models` chỉ trả về đúng những model có health check gần nhất thành công, và mỗi mục tuân đúng cấu trúc response Models của OpenAI.

**Validates: Requirements 1.3**

### Property 2: Response chat completions luôn đủ trường bắt buộc

*Với mọi* request hợp lệ, response trả về chứa đầy đủ các trường bắt buộc theo đặc tả OpenAI Chat Completions, sao cho có thể phân tích được mà không phát sinh lỗi định dạng.

**Validates: Requirements 1.4**

### Property 3: Body không phân tích được JSON luôn bị từ chối 400

*Với mọi* chuỗi thân request không phải là JSON hợp lệ, API_Gateway trả về HTTP 400 kèm đối tượng lỗi định dạng OpenAI.

**Validates: Requirements 1.6**

### Property 4: JSON sai đặc tả bị từ chối và không forward

*Với mọi* body là JSON hợp lệ nhưng thiếu trường bắt buộc hoặc sai kiểu dữ liệu theo đặc tả OpenAI, API_Gateway trả về HTTP 400 kèm lỗi OpenAI và không chuyển tiếp request tới bất kỳ Provider nào.

**Validates: Requirements 1.7**

### Property 5: Model không hỗ trợ bị từ chối 404 và không forward

*Với mọi* request chỉ định model không nằm trong ánh xạ cấu hình, API_Gateway trả về HTTP 404 kèm đối tượng lỗi OpenAI mô tả model không tồn tại và không gửi bất kỳ request nào tới Provider.

**Validates: Requirements 1.8, 15.3**

### Property 6: Mọi request không xác thực hợp lệ đều bị 401 và không forward

*Với mọi* request mà header `Authorization` thiếu, rỗng, sai scheme `Bearer`, có token rỗng, chứa Virtual_Key không tồn tại, hoặc chứa Virtual_Key ở trạng thái revoked/disabled/expired, API_Gateway trả về HTTP 401 kèm lỗi OpenAI và không chuyển tiếp request tới bất kỳ Provider nào.

**Validates: Requirements 2.1, 2.2, 2.3**

### Property 7: Provider_Key không bao giờ lộ trong đầu ra

*Với mọi* Provider_Key và mọi nội dung response/log/metric mà hệ thống sinh ra (kể cả khi có lỗi nội bộ HTTP 500), giá trị Provider_Key, stack trace, và thông tin cấu hình nội bộ không xuất hiện trong các đầu ra đó.

**Validates: Requirements 2.4, 15.4**

### Property 8: Request xác thực thành công gắn đúng Tenant

*Với mọi* Virtual_Key hợp lệ, request được gắn đúng Tenant tương ứng với Virtual_Key đó trong suốt quá trình xử lý cho tới khi trả về response.

**Validates: Requirements 2.5**

### Property 9: Vượt hạn mức Virtual_Key trả 429 và không forward

*Với mọi* cấu hình hạn mức của một Virtual_Key và mọi chuỗi request trong một cửa sổ thời gian, khi số request đã xử lý đạt hoặc vượt hạn mức thì request tiếp theo bị trả về HTTP 429 kèm lỗi OpenAI và không được chuyển tiếp tới Provider.

**Validates: Requirements 2.6**

### Property 10: Trạng thái hạn mức khởi tạo bằng cấu hình

*Với mọi* Provider_Key mà Router chưa nhận được bất kỳ header hạn mức nào, số request còn lại và số token còn lại ước lượng bằng đúng hạn mức cấu hình của Provider_Key đó.

**Validates: Requirements 3.1**

### Property 11: Cập nhật hạn mức khớp giá trị header

*Với mọi* response chứa header `x-ratelimit-remaining-requests` hoặc `x-ratelimit-remaining-tokens` với giá trị số nguyên không âm, trạng thái hạn mức khả dụng ước lượng tương ứng của Provider_Key được cập nhật bằng đúng giá trị đọc từ header.

**Validates: Requirements 3.2**

### Property 12: Giảm hạn mức khi gửi request không âm

*Với mọi* trạng thái Provider_Key, khi gửi một request qua key đó mà response chưa mang header hạn mức cập nhật, số request còn lại ước lượng giảm đi đúng 1 và không bao giờ nhỏ hơn 0.

**Validates: Requirements 3.3**

### Property 13: Chọn Provider_Key theo hạn mức cao nhất với tie-break xác định

*Với mọi* tập Provider_Key ánh xạ tới model được yêu cầu, key được chọn là key khả dụng (không cooldown và còn request > 0) có hạn mức khả dụng ước lượng cao nhất; nếu có nhiều key cùng giá trị cao nhất, key được chọn là key có `registration_order` nhỏ nhất.

**Validates: Requirements 3.4**

### Property 14: Không còn ứng viên khả dụng thì kích hoạt fallback

*Với mọi* tập Provider_Key ánh xạ tới model mà tất cả đều đang cooldown hoặc có số request còn lại bằng 0, quy trình chọn key trả về "không có ứng viên" và kích hoạt fallback.

**Validates: Requirements 3.5**

### Property 15: Lỗi 429 đưa key vào cooldown và đặt hạn mức về 0

*Với mọi* Provider_Key nhận response 429, key đó được đặt cooldown trong khoảng thời gian cấu hình và số request còn lại ước lượng được đặt về 0; trong khi còn cooldown key bị loại khỏi tập ứng viên, và được khôi phục ứng viên sau khi hết cooldown.

**Validates: Requirements 3.6, 3.7**

### Property 16: Fallback thử tuần tự đúng thứ tự tới khi thành công hoặc cạn

*Với mọi* danh sách fallback và mọi chuỗi kết quả Provider (429, 5xx, timeout, lỗi mạng, hoặc 2xx), Router thử các mục theo đúng thứ tự khai báo, dừng ngay khi một mục trả về 2xx, và chuyển sang mục kế tiếp với các lỗi 429/5xx/timeout/mạng.

**Validates: Requirements 4.2, 4.3, 4.4**

### Property 17: Cạn fallback trả 502

*Với mọi* danh sách fallback mà mọi mục đều thất bại, API_Gateway trả về HTTP 502 kèm đối tượng lỗi OpenAI mô tả tất cả provider đã thất bại.

**Validates: Requirements 4.5**

### Property 18: Số lần thử fallback không vượt giới hạn cấu hình

*Với mọi* giá trị `max_fallback_retries` trong khoảng [1, 10] và mọi danh sách fallback có độ dài bất kỳ, tổng số lần thử Provider cho một request không vượt quá `max_fallback_retries`.

**Validates: Requirements 4.6**

### Property 19: Không có fallback thì trả lỗi gốc mà không thử lại

*Với mọi* model không có danh sách fallback (không tồn tại hoặc rỗng), Router chỉ gọi Provider đầu tiên đúng một lần và trả về phản hồi lỗi gốc từ Provider đó mà không thực hiện fallback.

**Validates: Requirements 4.7**

### Property 20: Khóa băm collapsing bất biến theo chuẩn hóa

*Với mọi* cặp request cùng Tenant và cùng model mà thân request tương đương sau chuẩn hóa (khác thứ tự khóa, khoảng trắng đầu/cuối thừa, hoặc chứa trường null/không đặt), hai request cho ra cùng một khóa băm; ngược lại hai request khác nhau về nội dung có nghĩa cho ra khóa băm khác nhau.

**Validates: Requirements 5.1**

### Property 21: Request trùng hash chỉ gọi Provider một lần

*Với mọi* tập request cùng Tenant có cùng khóa băm đến đồng thời (và đủ điều kiện gộp, số hash đang chờ < 1000), Provider chỉ được gọi đúng một lần cho khóa băm đó.

**Validates: Requirements 5.2**

### Property 22: Điều kiện không gộp request

*Với mọi* request có `temperature` lớn hơn 0, `n` lớn hơn 1, hoặc `stream` bằng true, Request_Collapser không gộp request và chuyển tiếp trực tiếp tới Router.

**Validates: Requirements 5.3, 5.4**

### Property 23: Mọi subscriber cùng hash nhận cùng kết cục và key được giải phóng

*Với mọi* tập request gắn vào cùng một khóa băm đang gộp, khi kết thúc (thành công, lỗi, hoặc timeout 60s) tất cả subscriber nhận cùng một nội dung kết cục và khóa băm đó được giải phóng khỏi tập hợp đang chờ xử lý.

**Validates: Requirements 5.5, 5.6, 5.7**

### Property 24: Ngưỡng số hash đang chờ tắt gộp

*Với mọi* trạng thái mà số khóa băm đang chờ xử lý đồng thời đạt 1000, request mới đến không được gộp mà chuyển tiếp trực tiếp tới Router.

**Validates: Requirements 5.8**

### Property 25: Streaming trả SSE đúng định dạng

*Với mọi* request có `stream` bằng true, phản hồi có `Content-Type` là `text/event-stream` và các chunk tuân theo định dạng streaming của OpenAI Chat Completions.

**Validates: Requirements 1.5, 6.1**

### Property 26: Streaming chuyển tiếp chunk bảo toàn thứ tự và nội dung

*Với mọi* chuỗi chunk nhận từ Provider, các chunk được chuyển tiếp tới client theo đúng thứ tự nhận được, không thay đổi nội dung và không gộp nhiều chunk thành một; khi luồng kết thúc bình thường, sự kiện cuối cùng gửi tới client là `data: [DONE]`.

**Validates: Requirements 6.2, 6.3**

### Property 27: Lookup cache chọn mục cực đại cosine trong tenant và còn hạn

*Với mọi* tập mục cache và một prompt truy vấn, kết quả lookup chỉ xét các mục thuộc đúng Tenant của request và chưa hết TTL, và trả về mục có Cosine_Similarity cao nhất trong số đó.

**Validates: Requirements 7.2**

### Property 28: Quyết định Hit/Miss theo ngưỡng cosine

*Với mọi* mục lưu gần nhất, nếu Cosine_Similarity của nó lớn hơn hoặc bằng ngưỡng cấu hình thì trả về Cache_Hit mà không gọi Provider; nếu nhỏ hơn ngưỡng hoặc không tìm thấy mục nào trong Tenant thì coi là Cache_Miss, chuyển tiếp tới Provider và ghi kết quả vào cache trong phạm vi Tenant.

**Validates: Requirements 7.3, 7.4**

### Property 29: Cách ly cache theo Tenant

*Với mọi* tập mục cache thuộc nhiều Tenant khác nhau, thao tác lookup và store của một request không bao giờ trả về hoặc ghi đè mục thuộc Tenant khác với Tenant của request.

**Validates: Requirements 7.5**

### Property 30: Bỏ qua cache cho request không xác định hoặc streaming

*Với mọi* request có `temperature` lớn hơn 0 hoặc `stream` bằng true, Semantic_Cache bỏ qua cả việc đọc và ghi cache và chuyển tiếp trực tiếp tới Provider.

**Validates: Requirements 7.6**

### Property 31: Mục cache hết hạn bị loại khỏi kết quả

*Với mọi* mục cache có tuổi (now trừ created_at) lớn hơn hoặc bằng TTL, mục đó bị loại khỏi kết quả tìm kiếm.

**Validates: Requirements 7.7**

### Property 32: Lỗi hạ tầng cache dẫn tới Miss không gián đoạn (fail-open)

*Với mọi* trường hợp Redis không truy cập được hoặc Embedding_Engine không tạo được vector, request được coi là Cache_Miss, được chuyển tiếp tới Provider, và sự kiện lỗi được ghi vào metrics mà việc xử lý request không bị gián đoạn.

**Validates: Requirements 7.8**

### Property 33: Nén heuristic loại bỏ khoảng trắng thừa ngoài vùng bảo vệ

*Với mọi* prompt, sau khi nén heuristic, phần văn bản nằm ngoài code block và chuỗi trong dấu ngoặc kép không còn chuỗi khoảng trắng liên tiếp dài hơn một ký tự và không có khoảng trắng ở đầu hoặc cuối prompt.

**Validates: Requirements 8.1**

### Property 34: Nén bảo toàn nguyên vẹn vùng được bảo vệ

*Với mọi* prompt chứa code block hoặc chuỗi trong dấu ngoặc kép, nội dung bên trong các vùng đó được giữ nguyên từng ký tự sau khi nén.

**Validates: Requirements 8.2**

### Property 35: Nén sâu giữ ngưỡng an toàn tỷ lệ token

*Với mọi* prompt khi bật cờ nén sâu và có GPU khả dụng, số token sau nén LLMLingua không thấp hơn 50% số token gốc.

**Validates: Requirements 8.3**

### Property 36: Nén fail-safe trả prompt gốc khi lỗi hoặc vượt ngưỡng an toàn

*Với mọi* prompt, nếu quá trình nén phát sinh lỗi hoặc kết quả nén có số token thấp hơn 50% số token gốc, Prompt_Compressor chuyển tiếp prompt gốc chưa nén tới Router mà không thay đổi nội dung prompt gốc.

**Validates: Requirements 8.5, 8.6**

### Property 37: Nén ghi nhận metric token trước/sau/tỷ lệ

*Với mọi* lần nén hoàn tất, Observability_Service ghi nhận số token trước nén, số token sau nén và tỷ lệ nén (số token sau chia số token gốc).

**Validates: Requirements 8.4**

### Property 38: Cắt lịch sử giữ đúng K tin gần nhất

*Với mọi* lịch sử hội thoại và giá trị K cấu hình, khi tổng token vượt ngưỡng, thao tác tách giữ lại đúng K tin nhắn gần nhất và đưa phần còn lại vào tập tin cũ để tóm tắt.

**Validates: Requirements 9.1**

### Property 39: Prompt dựng đúng thứ tự ba phần

*Với mọi* phần tóm tắt, K tin gần nhất, và câu hỏi mới, prompt gửi tới model chính được dựng theo đúng thứ tự: (1) tóm tắt lịch sử, (2) K tin gần nhất, (3) câu hỏi mới.

**Validates: Requirements 9.3**

### Property 40: Fallback context cắt bớt không vượt ngưỡng token

*Với mọi* lịch sử hội thoại, khi tóm tắt thất bại hoặc chưa hoàn tất, lịch sử được cắt bớt sao cho tổng số token không vượt ngưỡng cấu hình, ưu tiên giữ lại các tin nhắn gần nhất.

**Validates: Requirements 9.4**

### Property 41: Tóm tắt được tái sử dụng cho tới lần vượt ngưỡng kế tiếp

*Với mọi* chuỗi request trong cùng một phiên hội thoại, sau khi một tóm tắt hoàn tất thành công, hệ thống tái sử dụng tóm tắt đó và không kích hoạt tóm tắt lại cho tới khi lịch sử hội thoại vượt ngưỡng token lần tiếp theo.

**Validates: Requirements 9.6**

### Property 42: Chunk hóa tài liệu tuân đúng kích thước và overlap trong tenant

*Với mọi* tài liệu hợp lệ được nạp, mọi chunk có kích thước không vượt quá 512 token, phần chồng lấp giữa các chunk liên tiếp là 64 token, và mọi vector được lưu vào Vector_DB trong đúng phạm vi Tenant tương ứng.

**Validates: Requirements 10.1**

### Property 43: Truy xuất RAG giới hạn 20 ứng viên trong tenant

*Với mọi* truy vấn RAG, số đoạn ứng viên truy xuất từ Vector_DB không vượt quá 20 và tất cả đều thuộc đúng Tenant của truy vấn.

**Validates: Requirements 10.2**

### Property 44: Re-ranker chọn tối đa top-k đoạn điểm cao nhất

*Với mọi* tập đoạn ứng viên và giá trị k cấu hình, Re_Ranker trả về không quá k đoạn, và các đoạn được chọn là những đoạn có điểm cao nhất trong tập ứng viên; các đoạn được chọn đều được chèn vào ngữ cảnh gửi tới model chính.

**Validates: Requirements 10.3, 10.4**

### Property 45: Lỗi Qdrant không chèn đoạn nào

*Với mọi* truy vấn khi Vector_DB không truy cập được, RAG_Plugin trả về đối tượng lỗi OpenAI và không chèn bất kỳ đoạn nào vào ngữ cảnh.

**Validates: Requirements 10.5**

### Property 46: Tài liệu không hợp lệ bị từ chối và không lưu vector

*Với mọi* tài liệu có định dạng ngoài danh sách hỗ trợ hoặc kích thước vượt quá 50 MB, RAG_Plugin từ chối nạp, trả về đối tượng lỗi OpenAI, và không lưu bất kỳ vector nào vào Vector_DB.

**Validates: Requirements 10.6**

### Property 47: Ingest có tính nguyên tử khi embed lỗi

*Với mọi* tài liệu mà việc tạo vector nhúng thất bại ở bất kỳ chunk nào, toàn bộ quá trình nạp bị hủy và không có đoạn nào của tài liệu đó được lưu vào Vector_DB.

**Validates: Requirements 10.7**

### Property 48: Đếm cache hit/miss chính xác

*Với mọi* chuỗi kết quả tra cứu cache, metric đếm có nhãn "hit" bằng đúng số lần hit và metric đếm có nhãn "miss" bằng đúng số lần miss trong chuỗi.

**Validates: Requirements 7.9, 11.2, 11.3**

### Property 49: Đếm lỗi 429 theo Provider chính xác

*Với mọi* chuỗi lỗi 429 từ các Provider, metric đếm lỗi 429 có nhãn của mỗi Provider bằng đúng số lần Provider đó trả về 429.

**Validates: Requirements 11.4**

### Property 50: tokens_saved đơn điệu không giảm và không âm

*Với mọi* chuỗi sự kiện cộng token tiết kiệm (nhãn nguồn thuộc {"nén prompt", "cache hit"}), giá trị metric tổng token tiết kiệm luôn là số nguyên không âm và không bao giờ giảm giữa hai lần đọc liên tiếp.

**Validates: Requirements 11.5**

### Property 51: Ghi nhận latency cho mỗi request tới Provider

*Với mọi* chuỗi request hoàn tất tới các Provider, số quan sát trong histogram latency có nhãn của mỗi Provider bằng đúng số request hoàn tất tới Provider đó.

**Validates: Requirements 11.6**

### Property 52: Lỗi cập nhật metric không gián đoạn request (fail-open)

*Với mọi* trường hợp việc thu thập hoặc cập nhật một metric riêng lẻ thất bại, luồng xử lý request chính vẫn hoàn tất bình thường và không trả về lỗi cho client vì lý do metric.

**Validates: Requirements 11.7**

### Property 53: Quyết định cảnh báo theo ngưỡng và điều kiện tối thiểu

*Với mọi* cửa sổ quan sát lỗi của một Provider, Alerting_Service quyết định gửi cảnh báo khi và chỉ khi số yêu cầu quan sát đạt tối thiểu 20 và tỷ lệ lỗi lớn hơn hoặc bằng ngưỡng cấu hình, đồng thời không đang trong khoảng lặng (cooldown) của Provider đó.

**Validates: Requirements 12.1, 12.5**

### Property 54: Nội dung cảnh báo đủ trường bắt buộc

*Với mọi* cảnh báo được gửi, nội dung bao gồm tên Provider, tỷ lệ lỗi theo phần trăm, số yêu cầu đã quan sát, khoảng thời gian quan sát, và dấu thời gian phát hiện.

**Validates: Requirements 12.2**

### Property 55: Số lần thử gửi webhook không vượt giới hạn cấu hình

*Với mọi* cấu hình số lần retry và trường hợp gửi webhook thất bại, tổng số lần thử gửi cho một sự kiện cảnh báo không vượt quá số lần cấu hình (mặc định 3).

**Validates: Requirements 12.3**

### Property 56: Khởi động fail-fast an toàn khi cấu hình không hợp lệ

*Với mọi* Config_File thiếu trường bắt buộc, sai định dạng, hoặc tham chiếu Provider_Key không có giá trị tương ứng, Cloak_Gate dừng quá trình khởi động, không mở cổng phục vụ request, và ghi thông điệp lỗi nêu rõ tên trường/tên khóa bị thiếu mà không in ra bất kỳ giá trị bí mật nào.

**Validates: Requirements 13.3, 13.4**

### Property 57: Trạng thái /health phản ánh đúng phụ thuộc

*Với mọi* tổ hợp trạng thái kết nối của các phụ thuộc bắt buộc (API_Gateway, Redis, Vector_DB, message broker), `GET /health` trả về "sẵn sàng" khi và chỉ khi tất cả phụ thuộc kết nối được, ngược lại trả về "không sẵn sàng" kèm danh sách các phụ thuộc bị lỗi.

**Validates: Requirements 13.5, 14.6**

### Property 58: Mọi phản hồi lỗi tuân đúng cấu trúc lỗi OpenAI với status khớp và request id

*Với mọi* phản hồi lỗi do API_Gateway trả về, lỗi được bao trong đối tượng gốc `error` gồm các trường `message`, `type`, `param`, `code` (trong đó `param` và `code` có thể null), mã trạng thái HTTP của phản hồi khớp với loại lỗi được mô tả, và phản hồi đính kèm định danh request (request id).

**Validates: Requirements 15.1, 15.2, 15.6**

### Property 59: Lỗi upstream được ánh xạ giữ nguyên status và không lộ key

*Với mọi* phản hồi lỗi từ một Provider phía trên, API_Gateway ánh xạ lỗi đó sang đối tượng `error` định dạng OpenAI, giữ nguyên mã trạng thái HTTP mà Provider trả về, và không để lộ Provider_Key trong nội dung phản hồi.

**Validates: Requirements 15.5**

## Error Handling

Mọi lỗi trong Cloak Gate được chuẩn hóa qua `Error_Mapper` về đúng định dạng lỗi OpenAI (R15). Nguyên tắc chung:

- **Cấu trúc thống nhất:** mọi phản hồi lỗi có dạng `{"error": {"message", "type", "param", "code"}}`, kèm header request id để truy vết (R15.1, R15.6).
- **Ánh xạ status:** mã HTTP khớp `type` của lỗi (R15.2). Bảng ánh xạ chính:

| Tình huống | HTTP | `type` |
| --- | --- | --- |
| Body không phải JSON hợp lệ (R1.6) | 400 | `invalid_request_error` |
| Thiếu/sai trường theo đặc tả (R1.7) | 400 | `invalid_request_error` |
| Thiếu/sai xác thực (R2.1–2.3) | 401 | `authentication_error` |
| Vượt hạn mức Virtual_Key (R2.6) | 429 | `rate_limit_error` |
| Model không tồn tại (R1.8, R15.3) | 404 | `invalid_request_error` (code `model_not_found`) |
| Cạn fallback (R4.5) | 502 | `api_error` |
| Lỗi truy xuất RAG/Qdrant (R10.5) | 502 | `api_error` |
| Lỗi nội bộ chưa xử lý (R15.4) | 500 | `api_error` |
| Lỗi upstream (R15.5) | giữ nguyên status Provider | ánh xạ theo loại |

- **Fail-safe / fail-open:** các thành phần phụ trợ (Semantic_Cache R7.8, Prompt_Compressor R8.5, Observability R11.7) không được làm gián đoạn luồng request chính khi gặp lỗi — chúng suy biến an toàn (Miss / prompt gốc / bỏ qua metric) và ghi nhận sự kiện lỗi.
- **Fail-fast khi khởi động:** cấu hình không hợp lệ khiến hệ thống dừng khởi động, không mở cổng (R13.3, R13.4).
- **An toàn bí mật:** `Error_Mapper` và lớp logging đảm bảo Provider_Key, stack trace và cấu hình nội bộ không bao giờ xuất hiện trong phản hồi lỗi (R15.4). Đây là invariant được kiểm chứng bởi Property 7.
- **Streaming:** lỗi phát sinh giữa luồng SSE được gửi dưới dạng chunk lỗi định dạng OpenAI rồi đóng luồng, và KHÔNG gửi `data: [DONE]` (R6.4, R6.5).

## Testing Strategy

Cloak Gate áp dụng chiến lược kiểm thử kép: **property-based tests** cho logic phổ quát và **unit/integration tests** cho ví dụ cụ thể, edge case, và hạ tầng.

### Phân tầng kiểm thử

**Property-based tests (PBT)** — áp dụng cho logic thuần và bất biến đã liệt kê trong mục Correctness Properties (Router selection, rate-limit estimation, request-collapsing hash, cache threshold/tenant isolation, prompt compression, context windowing, metric counting, error mapping). Đây là các hàm có input/output rõ ràng và không gian input lớn.

- Thư viện đề xuất: **Hypothesis** (Python). KHÔNG tự cài đặt PBT từ đầu.
- Mỗi property test chạy tối thiểu **100 iterations**.
- Mỗi test gắn comment tham chiếu property theo định dạng:
  `# Feature: cloak-gate, Property {number}: {property_text}`
- Mock các phụ thuộc ngoài (Provider HTTP, Redis, Qdrant, RabbitMQ) để giữ chi phí thấp và cho phép chạy nhiều iteration. Ví dụ: Property 21 (collapsing gọi Provider đúng 1 lần) dùng Provider mock đếm số lần gọi; Property 27–31 dùng in-memory cache store thay Redis.

**Unit tests (example-based)** — cho các tiêu chí phân loại EXAMPLE:
- Sự hiện diện endpoint `POST /v1/chat/completions`, `POST /v1/embeddings` (R1.1, R1.2).
- Embedding không tạo network call (R7.1) — mock lớp mạng.
- Enqueue tóm tắt không block main thread (R9.2).
- Client disconnect hủy upstream (R6.6).
- Nạp Provider_Key từ env không nhúng mã nguồn (R13.2).

**Edge-case tests** — cho các tiêu chí EDGE_CASE, phần lớn được phủ bởi generator của property tests nhưng bổ sung test biên tường minh:
- Timeout chunk đầu 30s và gián đoạn luồng 60s (R6.4, R6.5).
- Timeout nén 5s (R8.7), timeout tóm tắt (R9.5).
- Timeout collapsing 60s (R5.7) — là nhánh của Property 23.
- Cạn retry alert (R12.4).
- Giới hạn khai báo fallback tối đa 10 mục (R4.1), validate schema config (R13.1).

**Integration tests** — cho hạ tầng và dịch vụ ngoài (1–3 ví dụ đại diện, KHÔNG dùng PBT):
- `docker compose up` khởi động và gateway sẵn sàng trong 120s (R14.2).
- Volume bền vững sau restart cho Redis và Qdrant (R14.3).
- `/health` không sẵn sàng khi phụ thuộc lỗi (R14.6).
- `/metrics` trả đúng exposition format và thời gian phản hồi (R11.1).

**Smoke tests** — kiểm tra artifact cấu hình một lần:
- File Grafana Dashboard tồn tại và hợp lệ (R11.8).
- `docker-compose.yml` khai báo đủ 4 dịch vụ với tên/image (R14.1), healthcheck + depends_on (R14.4), restart policy (R14.5).

### Lý do một số tiêu chí KHÔNG dùng PBT

- **Docker/IaC (R14.1, R14.4, R14.5):** cấu hình khai báo, không có input/output biến thiên → snapshot/smoke test.
- **Triển khai & volume (R14.2, R14.3):** hành vi hạ tầng thực tế → integration test.
- **Sự hiện diện route và nguồn nạp secret (R1.1, R1.2, R13.2):** kiểm tra một lần, không biến thiên theo input → unit test.
- **`/metrics` exposition (R11.1):** chủ yếu là định dạng + hiệu năng → integration test.

### Bao phủ

Kết hợp lại: property tests kiểm chứng tính đúng đắn phổ quát của logic cốt lõi (59 property), unit/edge-case tests bắt các hành vi cụ thể và biên, integration/smoke tests xác nhận hạ tầng và đóng gói. Toàn bộ 15 requirement đều có ít nhất một chiến lược kiểm thử ánh xạ tới.
