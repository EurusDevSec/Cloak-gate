# Tài liệu Thiết kế: Cloak Gate Console

## Overview

Cloak Gate Console biến middleware Cloak Gate từ một "hộp đen" thành một "hộp kính" (glassbox): mỗi request đi qua pipeline sẽ để lại một bản ghi quyết định có cấu trúc (Decision_Trace), và người dùng có thể phát lại (replay), so sánh (Baseline vs Optimized), và chứng minh giá trị của middleware bằng dữ liệu thật.

Tính năng gồm hai phần bổ sung, KHÔNG viết lại middleware:

- **Console_Backend**: một tập endpoint FastAPI mới được nhúng thẳng vào `app/` của Cloak Gate. Nó ghi lại Decision_Trace cho từng request, phơi bày trace qua API, điều phối Baseline_Mode / Comparison_Run / Stress_Test, tính Quality_Score, và quản lý Provider/Provider_Key qua Settings.
- **Console (frontend)**: một ứng dụng React + TypeScript (Vite) + AWS Cloudscape Design System, chỉ hiển thị dữ liệu do Console_Backend trả về (không tự sinh số liệu), gồm các trang: trực quan hóa trace, Playground, Stress_Test, Savings_Dashboard, và Settings.

Tài liệu này bám sát 15 requirement trong `requirements.md` và tái sử dụng tối đa các thành phần đã hiện thực trong `app/` (Router, Semantic_Cache, Prompt_Compressor, Context_Worker, RAG_Plugin, Observability_Service, Error_Mapper, Config_Loader/SecretManager, Embedding_Engine).

### Nguyên tắc thiết kế cốt lõi

Bốn nguyên tắc từ phần Introduction của `requirements.md` chi phối mọi quyết định kỹ thuật:

1. **Trung thực về giá trị (honest value)** — Console phải trình bày trung thực khi một kỹ thuật KHÔNG áp dụng (lợi ích bằng 0). Với workload sáng tạo (`temperature > 0`), cache/collapsing bị bỏ qua theo thiết kế, nên câu chuyện giá trị được dẫn dắt bằng routing + fallback.
2. **Tiết kiệm luôn đi kèm chất lượng** — mọi giá trị token/chi phí tiết kiệm phải hiển thị cùng một chỉ báo Quality_Score (hoặc chỉ báo "chưa có điểm chất lượng").
3. **Dữ liệu thật, không bịa** — mọi số liệu bắt nguồn từ Decision_Trace thực hoặc metric thật của Observability_Service; không có số liệu giả lập ở backend lẫn frontend.
4. **Bí mật là bí mật** — Provider_Key được mã hóa at rest, không bao giờ trả đầy đủ về trình duyệt (che dạng `••••abcd`), không bao giờ vào log hay Decision_Trace.

### Bảng ánh xạ Requirement → Thành phần

| Requirement | Thành phần chịu trách nhiệm chính |
| --- | --- |
| R1 Thu thập Decision_Trace | Trace_Recorder, Pipeline hooks |
| R2 Phơi bày trace + retention | Trace_Store, Trace_API (`GET /v1/trace/{id}`) |
| R3 Không rò rỉ key trong trace | Secret_Redactor, Trace_Recorder |
| R4 Baseline_Mode | Mode_Resolver, RequestOverrides, Pipeline |
| R5 Comparison_Engine | Comparison_Engine |
| R6 Quality luôn kèm savings | Quality_Scorer, Console views |
| R7 Stress_Test | Stress_Test_Runner |
| R8 Settings Provider/Key | Settings_Service, Provider_Profile |
| R9 Bảo vệ bí mật key UI | Secret_Store, Settings_Service |
| R10 Console web UI | Console (React + Cloudscape) |
| R11 Trực quan hóa trace | Console Trace page |
| R12 Playground | Console Playground page + Comparison_Engine |
| R13 Savings_Dashboard | Console Dashboard + Savings_Aggregator |
| R14 Trung thực glassbox | Applicability_Evaluator, Console |
| R15 Tích hợp middleware | Toàn bộ Console_Backend (nhúng trong `app/`) |

## Architecture

### Ngăn xếp công nghệ

| Lớp | Công nghệ | Vai trò |
| --- | --- | --- |
| Console_Backend | Python 3.11 + FastAPI (nhúng trong `app/`) | Trace, Baseline, Comparison, Stress_Test, Settings endpoints |
| Trace_Store | Redis (tái dùng instance cache) + fallback in-memory | Lưu Decision_Trace theo retention, cách ly theo Tenant |
| Secret_Store | Tệp mã hóa at rest (Fernet/AES-GCM) + SecretManager | Lưu Provider_Key mã hóa, cấu trúc sẵn sàng multi-tenant |
| Quality_Scorer | Embedding_Engine (FastEmbed CPU) hoặc LLM-judge | Tính Quality_Score chuẩn hóa [0.0, 1.0] |
| Console (frontend) | React + TypeScript (Vite) + AWS Cloudscape | Trực quan hóa và điều khiển |
| Đóng gói | Docker + Docker Compose | `docker compose up` chạy cả backend lẫn Console |

### Sơ đồ kiến trúc tổng thể

```mermaid
graph TB
    subgraph Browser[Trình duyệt]
        UI[Console<br/>React + Cloudscape]
    end

    subgraph CloakGate[Cloak Gate app/]
        GW[API_Gateway<br/>FastAPI]

        subgraph Console_Backend[Console_Backend endpoints]
            TraceAPI[Trace_API<br/>GET /v1/trace/id]
            CompAPI[Comparison_API]
            StressAPI[StressTest_API]
            SetAPI[Settings_API]
        end

        subgraph Core[Middleware lõi hiện có]
            Pipeline[CloakGatePipeline]
            Router[Router]
            Cache[Semantic_Cache]
            Comp[Prompt_Compressor]
            Ctx[Context_Worker]
            RAG[RAG_Plugin]
            Obs[Observability_Service]
            Embed[Embedding_Engine]
            ErrMap[Error_Mapper]
        end

        Recorder[Trace_Recorder<br/>+ Secret_Redactor]
        TStore[(Trace_Store<br/>Redis)]
        SStore[(Secret_Store<br/>mã hóa at rest)]
        ModeRes[Mode_Resolver]
        QScore[Quality_Scorer]
        CompEng[Comparison_Engine]
        StressRun[Stress_Test_Runner]
        SetSvc[Settings_Service]
    end

    UI -->|HTTPS + Virtual_Key| GW
    GW --> Console_Backend
    GW --> Pipeline
    ModeRes -.request-scoped overrides.-> Pipeline
    Pipeline --> Router & Cache & Comp & Ctx & RAG
    Pipeline -.stage events.-> Recorder
    Recorder --> TStore
    TraceAPI --> TStore
    CompAPI --> CompEng --> Pipeline
    CompEng --> QScore --> Embed
    StressAPI --> StressRun --> Pipeline
    SetAPI --> SetSvc --> SStore
    SetSvc -.reload.-> Router
    Console_Backend --> ErrMap
```

### Luồng ghi Decision_Trace (R1, R2, R3)

```mermaid
sequenceDiagram
    participant C as Client/Console
    participant GW as API_Gateway
    participant P as CloakGatePipeline
    participant St as Các stage (Cache/RAG/Ctx/Comp/Router)
    participant R as Trace_Recorder
    participant Rd as Secret_Redactor
    participant TS as Trace_Store

    C->>GW: POST /v1/chat/completions (+ Virtual_Key)
    GW->>P: chat_completion(body, tenant, request_id)
    loop mỗi stage
        P->>St: chạy stage
        St-->>P: kết quả thật (CacheResult, CompressResult, ...)
        P->>R: record_stage(request_id, stage, status, metrics)
    end
    P-->>GW: response
    GW-->>C: response + header x-request-id
    Note over R,Rd: Sau khi hoàn tất request (không chặn luồng chính)
    R->>Rd: redact(trace) — che mọi Provider_Key
    Rd-->>R: trace đã che
    R->>TS: lưu trace theo tenant + TTL retention
    Note over R,TS: Lỗi ghi trace -> nuốt lỗi, không ảnh hưởng request (R2.6)
```

### Luồng Baseline_Mode (R4)

Baseline_Mode được kích hoạt theo TỪNG request qua header `X-Cloak-Mode: baseline` (hoặc cờ `cloak_baseline: true` trong body). Mode_Resolver dựng một đối tượng `RequestOverrides` phạm vi-request, tạm che cấu hình toàn cục (không mutate `Config` toàn cục), và pipeline đọc override này để TẮT Semantic_Cache, Request_Collapser, Prompt_Compressor, Context_Worker, RAG_Plugin. Auth Virtual_Key vẫn được giữ nguyên (R4.6). Khi hoàn tất, Trace_Recorder ghi mỗi stage tối ưu là `skipped` với reason `"baseline mode"`.

```mermaid
graph LR
    Req[Request] --> MR{Mode_Resolver}
    MR -->|X-Cloak-Mode: baseline| BO[RequestOverrides<br/>tất cả tối ưu = OFF]
    MR -->|mặc định| OO[RequestOverrides<br/>theo Config hiện hành]
    BO --> P[Pipeline đọc overrides]
    OO --> P
    P --> Trace[Decision_Trace]
```

### Luồng Comparison_Run và Stress_Test (R5, R7)

Comparison_Engine và Stress_Test_Runner đều điều phối bằng cách gọi LẠI pipeline nội bộ (in-process) với `RequestOverrides` phù hợp cho từng chế độ, rồi ĐỌC LẠI Decision_Trace thật để lấy số liệu — không tự tính lại từ nguồn khác, không sinh số liệu giả.

- **Comparison_Run**: chạy request R lần ở Baseline_Mode và R lần ở Optimized_Mode, tổng hợp p50/p95 latency, prompt tokens, cost, provider_calls, success_rate, số 429 từ các trace; tính delta = Optimized − Baseline; đính kèm Quality_Score khi cả hai chế độ thành công.
- **Stress_Test**: bắn N request (theo `concurrency`, `duplicate_ratio`) ở Baseline_Mode (một key) so với Optimized_Mode (nhiều key + routing/fallback); báo cáo success_rate, số 429, thời gian hoàn tất, token tiết kiệm, cost, Quality_Score tổng hợp; hỗ trợ hủy giữa chừng.

### Nguyên tắc tích hợp không xâm lấn (R15)

- Console_Backend là các router FastAPI bổ sung, đăng ký cùng app qua `create_app(...)`; không đổi hành vi các route `/v1/*` hiện có cho request thường.
- Trace_Recorder được gắn vào pipeline dưới dạng hook/observer tùy chọn (inject qua constructor). Khi không bật, pipeline chạy y như cũ (R15.5).
- Mọi phản hồi lỗi của Console_Backend đi qua `Error_Mapper` để dùng đúng định dạng lỗi OpenAI (R15.4).
- Không viết lại phép tính đã có: dùng `CacheResult.similarity`, `CompressResult.ratio`, `ProviderKeyState.available_score()`, và metric `tokens_saved` của Observability_Service (R15.2).

## Components and Interfaces

### Trace_Recorder (R1, R3)

Thu thập sự kiện từng stage và lắp ráp thành một `DecisionTrace`. Được pipeline gọi sau mỗi stage. Tất cả số liệu lấy từ đối tượng kết quả thật của stage.

```python
class TraceRecorder:
    def start(self, request_id: str, tenant_id: str, mode: Literal["baseline", "optimized"]) -> TraceBuilder:
        """Khởi tạo một trace builder gắn với request_id và tenant."""

    def record_stage(self, builder: TraceBuilder, stage: StageName, status: str,
                     reason: str | None = None, metrics: dict | None = None) -> None:
        """Ghi trạng thái + số liệu thật cho một stage (applied/skipped/hit/miss)."""

    async def finalize(self, builder: TraceBuilder, summary: TraceSummary) -> None:
        """Che bí mật (Secret_Redactor) rồi lưu vào Trace_Store.
        Nuốt mọi lỗi lưu trữ để không gián đoạn request chính (R2.6)."""
```

Trace_Recorder KHÔNG bao giờ nhận hay lưu giá trị Provider_Key; Router chỉ cung cấp `key_id` (R3.1). Trước khi lưu, `finalize` chạy Secret_Redactor trên toàn bộ trace đã tuần tự hóa.

### Secret_Redactor (R3)

```python
class SecretRedactor:
    def redact(self, payload: Any, known_secrets: Iterable[str]) -> Any:
        """Thay mọi giá trị khớp mẫu Provider_Key hoặc trùng secret đã biết bằng
        chuỗi che. Trả về payload đã che; KHÔNG BAO GIỜ ném lỗi khiến trace bị từ
        chối — nếu sau khi che vẫn còn mẫu khớp, vẫn chấp nhận lưu (R3.4)."""
```

Áp dụng cả hai chiến lược: (1) so khớp danh sách secret đã biết từ SecretManager, và (2) so khớp regex các mẫu key phổ biến (ví dụ `sk-...`, `AIza...`). Stack trace và cấu hình nội bộ không được đưa vào trace (R3.5).

### Trace_Store (R2)

```python
class TraceStore:
    async def put(self, trace: DecisionTrace, retention_s: int) -> None:
        """Lưu trace với TTL retention. Khóa mang tiền tố tenant để cách ly (R2.5)."""

    async def get(self, request_id: str, tenant_id: str) -> DecisionTrace | None:
        """Trả trace CHỈ khi thuộc đúng tenant và CHƯA hết retention.
        Trace quá hạn bị loại khỏi kết quả nhưng KHÔNG xóa vật lý (R2.4)."""
```

Retention mặc định 86400s (cấu hình `trace_retention_s`, giá trị dương). Trace quá hạn được đánh dấu logic (so `now - created_at >= retention_s`) và loại khỏi truy vấn, dữ liệu vẫn giữ lại để kiểm toán/khôi phục.

### Trace_API (R2, R11, R15)

```
GET /v1/trace/{request_id}   (yêu cầu Virtual_Key)
```

- 200: trả `DecisionTrace` JSON có cấu trúc, đã che bí mật.
- 404: khi không tồn tại hoặc quá retention, dùng Error_Mapper (`not_found_error`).
- Chỉ trả trace cùng Tenant với Virtual_Key (R2.5).

### Mode_Resolver & RequestOverrides (R4)

```python
@dataclass
class RequestOverrides:
    disable_cache: bool = False
    disable_collapser: bool = False
    disable_compressor: bool = False
    disable_context: bool = False
    disable_rag: bool = False

    @classmethod
    def baseline(cls) -> "RequestOverrides":
        return cls(True, True, True, True, True)

class ModeResolver:
    def resolve(self, headers: Mapping[str, str], body: dict) -> tuple[Literal["baseline","optimized"], RequestOverrides]:
        """baseline nếu header X-Cloak-Mode == 'baseline' hoặc body.cloak_baseline == True,
        ngược lại optimized với overrides rỗng (dùng Config hiện hành)."""
```

Pipeline nhận `RequestOverrides` theo phạm vi request; các stage kiểm tra cờ tương ứng trước khi chạy. Không stage nào mutate `Config` toàn cục (R4.3).

### Comparison_Engine (R5, R12)

```python
class ComparisonEngine:
    async def run(self, request_body: dict, tenant: Tenant, iterations: int = 1,
                  timeout_s: int = 60) -> ComparisonResult:
        """Chạy request `iterations` lần ở mỗi chế độ (baseline/optimized).
        Đọc số liệu từ Decision_Trace thật của từng lần chạy, tổng hợp per-mode
        metrics, tính delta = optimized - baseline, đính kèm Quality_Score khi cả
        hai chế độ thành công. Chế độ timeout/lỗi -> báo failure + reason, bỏ
        Quality_Score (R5.6)."""
```

### Quality_Scorer (R5, R6)

```python
class QualityScorer:
    def score_cosine(self, baseline_answer: str, optimized_answer: str) -> float | None:
        """Nhúng cả hai câu trả lời bằng Embedding_Engine cục bộ, trả cosine
        chuẩn hóa về [0.0, 1.0]. None nếu không tính được (R6.5)."""

    async def score_llm_judge(self, baseline_answer: str, optimized_answer: str) -> float | None:
        """Gửi hai câu trả lời tới model chấm điểm cấu hình, chuẩn hóa về [0.0, 1.0]."""
```

Cosine gốc trong [-1, 1] được ánh xạ về [0, 1] bằng `(c + 1) / 2` rồi kẹp biên. Trả `None` khi thiếu dữ liệu để Console hiển thị "chưa có điểm chất lượng" mà KHÔNG ẩn con số tiết kiệm (R6.5, R6.6).

### Stress_Test_Runner (R7)

```python
class StressTestRunner:
    async def run(self, request_body: dict, tenant: Tenant, n: int,
                  duplicate_ratio: float, concurrency: int) -> StressTestHandle:
        """Bắn N request ở baseline (một key) và N ở optimized (nhiều key +
        routing/fallback), giới hạn đồng thời `concurrency`. Phát tiến độ
        completed/N. Đọc số liệu từ Decision_Trace thật (R7.4)."""

    async def cancel(self, handle: StressTestHandle) -> StressTestReport:
        """Dừng phát request mới, báo cáo kết quả các request đã hoàn tất (R7.6)."""
```

### Settings_Service & Secret_Store (R8, R9)

```python
class SettingsService:
    def save_profile(self, profile: ProviderProfile) -> SaveResult:
        """Kiểm tra trường bắt buộc; thiếu -> từ chối, KHÔNG ghi bất kỳ key nào
        (R8.5). base_url sai định dạng URL vẫn được lưu (R8.6). Ghi cấu hình vào
        kho cấu hình + key mã hóa vào Secret_Store, rồi reload Router (R8.4, R8.7)."""

    def get_profile_masked(self, profile_id: str) -> ProviderProfileView:
        """Trả profile với mỗi key ở dạng che `••••abcd` (tối đa 4 ký tự cuối);
        KHÔNG truyền giá trị key đầy đủ về client (R9.2)."""

class SecretStore:
    def encrypt_and_put(self, key_id: str, plaintext: str) -> None:
        """Mã hóa at rest trước khi lưu (R9.1). Cấu trúc lưu sẵn sàng tenant (R9.7)."""

    def decrypt_in_memory(self, key_id: str) -> str:
        """Giải mã chỉ trong bộ nhớ server tại thời điểm gọi Provider (R9.5)."""
```

Settings_Service ghép nối với `SecretManager` hiện có: sau khi lưu, Router được cấp lại `ProviderKeyState` mới từ cấu hình để dùng ngay không cần restart (R8.7). Không log giá trị key đầy đủ (R9.4).

### Applicability_Evaluator (R14)

```python
class ApplicabilityEvaluator:
    def cache_applicable(self, temperature: float) -> Applicability:
        """CHỈ dựa trên temperature: temperature > 0 -> không áp dụng (Semantic_Cache,
        Request_Collapser) kèm reason 'kết quả không xác định'. temperature == 0 ->
        áp dụng, bất kể các nguồn không xác định khác (R14.1, R14.2)."""
```

### Console (frontend, R10–R14)

React + TypeScript (Vite) + Cloudscape. Các trang:

- **Trace page** (R11): chọn Request_Id, gọi `GET /v1/trace/{id}`, vẽ các stage theo thứ tự xử lý, phân biệt trực quan applied vs skipped, hiển thị reason và số liệu thật từ trace.
- **Playground** (R12): gửi prompt -> kích hoạt Comparison_Run -> hiển thị hai câu trả lời cạnh nhau + trace + delta metrics + Quality_Score.
- **Stress_Test page** (R7): cấu hình N/duplicate_ratio/concurrency, hiển thị tiến độ, kết quả hai chế độ.
- **Savings_Dashboard** (R13): tổng token/chi phí tiết kiệm theo khoảng thời gian, phân tách theo nguồn (cache hit / nén prompt), Quality_Score tổng hợp, empty/error state khi thiếu dữ liệu thật.
- **Settings** (R8, R9): quản lý Provider_Profile và key (nhập mới hiển thị đầy đủ khi gõ, sau lưu chỉ hiển thị che).

Console chỉ hiển thị dữ liệu từ Console_Backend; trong lúc chờ chỉ hiện trạng thái loading, không render dữ liệu tự sinh (R10.3). Lỗi backend hiển thị thông điệp không chứa giá trị key (R10.5).

## Data Models

### DecisionTrace (R1, R2, R3)

```python
@dataclass
class StageRecord:
    stage: Literal["request_collapser", "semantic_cache", "rag_plugin",
                   "context_worker", "prompt_compressor", "router"]
    status: str                      # "applied"|"skipped"|"hit"|"miss"
    reason: str | None = None        # lý do khi skipped
    metrics: dict = field(default_factory=dict)  # số liệu thật từng stage

@dataclass
class TraceSummary:
    provider_calls: int              # >= 0
    estimated_cost_usd: float        # >= 0.0
    latency_ms: float                # >= 0.0

@dataclass
class DecisionTrace:
    request_id: str
    tenant_id: str
    mode: Literal["baseline", "optimized"]
    created_at: datetime
    stages: list[StageRecord]
    summary: TraceSummary
```

Số liệu từng stage (ánh xạ về nguồn thật):

| Stage | Trường metrics | Nguồn |
| --- | --- | --- |
| semantic_cache | `similarity`, `threshold`, `tokens_saved` (>=0) | `CacheResult.similarity`, `Config.cache_threshold`, Observability `tokens_saved` |
| rag_plugin | `chunks_retrieved` (>=0) | `RetrieveResult.chunks` |
| context_worker | `summarized` (bool), `tokens_trimmed` (>=0) | Context_Worker |
| prompt_compressor | `tokens_before`, `tokens_after`, `ratio` ∈ (0.0,1.0] (0.0 khi thất bại), `fell_back` (bool) | `CompressResult` |
| router | `key_id`, `reason`, `fallback_attempts` (>=0) | Router / `ProviderKeyState` |

Quy tắc hit theo ngưỡng: `similarity >= threshold` -> `"hit"`, kể cả khi cả hai bằng 0.0 (R1.4).

### ProviderProfile (R8)

```python
@dataclass
class ProviderKeyEntry:
    key_id: str
    quota: int                       # hạn mức mỗi key, >= 0
    fallback_order: int              # thứ tự fallback trong profile

@dataclass
class ProviderProfile:
    profile_id: str
    provider_type: str               # gemini | deepseek | qwen | glm | ...
    base_url: str                    # OpenAI-compatible (không validate định dạng - R8.6)
    keys: list[ProviderKeyEntry]     # key value lưu riêng trong Secret_Store
```

### ProviderProfileView (R9)

```python
@dataclass
class MaskedKeyView:
    key_id: str
    masked_value: str                # dạng "••••abcd", tối đa 4 ký tự cuối

@dataclass
class ProviderProfileView:
    profile_id: str
    provider_type: str
    base_url: str
    keys: list[MaskedKeyView]        # không bao giờ chứa giá trị key đầy đủ
```

### ComparisonResult & StressTestReport (R5, R7)

```python
@dataclass
class ModeMetrics:
    latency_p50_ms: float            # >= 0.0
    latency_p95_ms: float            # >= 0.0
    prompt_tokens: int               # >= 0
    estimated_cost_usd: float        # >= 0.0
    provider_calls: int              # >= 0
    success_rate_pct: float          # [0.0, 100.0]
    error_429_count: int             # >= 0
    failed: bool = False
    failure_reason: str | None = None

@dataclass
class ComparisonResult:
    baseline: ModeMetrics
    optimized: ModeMetrics
    delta: dict[str, float]          # optimized - baseline theo từng metric
    quality_score: float | None      # [0.0, 1.0], None nếu một chế độ thất bại

@dataclass
class StressTestReport:
    baseline: StressModeSummary
    optimized: StressModeSummary
    completed: int                   # số request đã hoàn tất
    total: int                       # N
    cancelled: bool = False
```

### SavingsSummary (R13)

```python
@dataclass
class SavingsBySource:
    source: Literal["cache hit", "nén prompt"]
    tokens_saved: int                # >= 0 (0 kèm reason khi không áp dụng)
    cost_saved_usd: float            # >= 0.0
    not_applicable_reason: str | None = None

@dataclass
class SavingsSummary:
    window_start: datetime
    window_end: datetime
    by_source: list[SavingsBySource]
    total_tokens_saved: int
    total_cost_saved_usd: float
    aggregate_quality_score: float | None
    source_request_ids: list[str]    # truy vết về trace thật (R14.5)
```

## Correctness Properties

*Một property (thuộc tính) là một đặc điểm hoặc hành vi phải đúng trên mọi lần thực thi hợp lệ của hệ thống — về bản chất là một phát biểu hình thức về những gì hệ thống phải làm. Các property đóng vai trò cầu nối giữa đặc tả dạng ngôn ngữ tự nhiên và các bảo đảm đúng đắn có thể kiểm chứng tự động.*

Các property dưới đây được rút ra từ phần prework và đã qua bước hợp nhất (reflection) để loại bỏ trùng lặp. Chúng nhắm vào lớp LOGIC của Console_Backend (lắp ráp trace, che bí mật, override chế độ, tính delta, chuẩn hóa điểm chất lượng, lọc retention, tổng hợp tiết kiệm). Các ràng buộc thuần UI/hạ tầng (React/Cloudscape, docker compose, bố cục trang) được xử lý bằng snapshot/example test trong phần Testing Strategy, không phải property test.

### Property 1: Decision_Trace luôn tồn tại và mang đúng Request_Id

*Với mọi* request nghiệp vụ được xử lý qua pipeline có Trace_Recorder bật, tồn tại đúng một Decision_Trace mang đúng `request_id` của request đó và đúng `tenant_id` tương ứng.

**Validates: Requirements 1.1, 2.1**

### Property 2: Bất biến cấu trúc và miền giá trị của Decision_Trace

*Với mọi* Decision_Trace sinh ra từ dữ liệu chạy thật, mỗi StageRecord có `status` hợp lệ theo stage (collapser/RAG/context: `applied`|`skipped`; cache: `hit`|`miss`|`skipped`) và mọi trường số liệu tuân đúng miền giá trị: `tokens_saved`, `chunks_retrieved`, `tokens_trimmed`, `fallback_attempts`, `provider_calls` là số nguyên không âm; `estimated_cost_usd`, `latency_ms` là số thực không âm; `ratio` thuộc (0.0, 1.0] khi số token sau nén lớn hơn 0 và bằng đúng 0.0 khi nén thất bại hoặc tạo ra 0 token.

**Validates: Requirements 1.2, 1.3, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10**

### Property 3: Mọi stage bị bỏ qua đều có lý do cụ thể

*Với mọi* Decision_Trace và mọi StageRecord có `status == "skipped"`, trường `reason` tồn tại và không rỗng.

**Validates: Requirements 1.12**

### Property 4: Quyết định Cache_Hit theo ngưỡng cosine

*Với mọi* cặp giá trị (`similarity`, `threshold`) đo được của giai đoạn Semantic_Cache, Decision_Trace ghi `status == "hit"` khi và chỉ khi `similarity >= threshold`, kể cả trường hợp cả `similarity` và `threshold` đều bằng 0.0.

**Validates: Requirements 1.4**

### Property 5: Store/Get Decision_Trace là round-trip trong cùng Tenant và trong hạn retention

*Với mọi* Decision_Trace được lưu vào Trace_Store, truy vấn `get(request_id, tenant_id)` cùng Tenant khi tuổi trace nhỏ hơn `retention_s` trả về một trace tương đương với trace đã lưu.

**Validates: Requirements 2.2**

### Property 6: Trace không tồn tại hoặc quá hạn trả về 404

*Với mọi* `request_id` không có trong Trace_Store, hoặc có nhưng tuổi lớn hơn hoặc bằng `retention_s`, endpoint `GET /v1/trace/{request_id}` trả về HTTP 404 kèm đối tượng lỗi định dạng OpenAI, trong khi dữ liệu quá hạn vẫn được giữ trong kho (không xóa vật lý).

**Validates: Requirements 2.3, 2.4**

### Property 7: Cách ly Tenant khi truy vấn trace

*Với mọi* Decision_Trace thuộc Tenant A, mọi truy vấn `get` hoặc `GET /v1/trace/{request_id}` bằng Virtual_Key thuộc Tenant B khác A không bao giờ trả về trace đó.

**Validates: Requirements 2.5**

### Property 8: Lỗi ghi trace không gián đoạn request chính

*Với mọi* request nghiệp vụ, khi thao tác ghi/lưu Decision_Trace thất bại (Trace_Store ném lỗi), luồng xử lý request chính vẫn trả về kết quả như khi trace thành công và không trả về lỗi cho client vì lý do trace.

**Validates: Requirements 2.6**

### Property 9: Redaction loại bỏ mọi giá trị Provider_Key khỏi đầu ra

*Với mọi* nội dung chuẩn bị ghi vào Decision_Trace, response endpoint trace, hoặc log — chứa một hoặc nhiều giá trị Provider_Key đã biết — kết quả sau khi Secret_Redactor xử lý không còn chứa giá trị Provider_Key nào; Decision_Trace chỉ tham chiếu key qua `key_id`.

**Validates: Requirements 3.1, 3.2, 3.3, 9.4, 15.3**

### Property 10: Redaction không bao giờ từ chối trace

*Với mọi* nội dung đầu vào (kể cả nội dung mà sau khi che vẫn còn một mẫu khớp Provider_Key), Secret_Redactor luôn trả về một payload lưu được và không bao giờ ném lỗi hay từ chối toàn bộ trace.

**Validates: Requirements 3.4**

### Property 11: Baseline_Mode tắt toàn bộ tối ưu và ghi lý do đồng nhất

*Với mọi* request chỉ định Baseline_Mode, Decision_Trace ghi cả năm giai đoạn tối ưu (Semantic_Cache, Request_Collapser, Prompt_Compressor, Context_Worker, RAG_Plugin) ở `status == "skipped"` với `reason == "baseline mode"`, và Semantic_Cache không được tham vấn cũng không được ghi.

**Validates: Requirements 4.1, 4.2, 4.4**

### Property 12: Baseline_Mode không làm thay đổi cấu hình toàn cục

*Với mọi* request xử lý ở Baseline_Mode, ảnh chụp `Config` toàn cục của Cloak_Gate trước và sau khi xử lý request là giống hệt nhau (override chỉ có phạm vi request).

**Validates: Requirements 4.3**

### Property 13: Phân giải chế độ theo cờ request

*Với mọi* cặp (headers, body), Mode_Resolver trả về `baseline` với `RequestOverrides` tắt-toàn-bộ khi và chỉ khi có header `X-Cloak-Mode == "baseline"` hoặc `body.cloak_baseline == true`; ngược lại trả về `optimized` với overrides rỗng.

**Validates: Requirements 4.5**

### Property 14: Baseline_Mode giữ nguyên yêu cầu xác thực

*Với mọi* request Baseline_Mode có `Authorization` thiếu/rỗng/sai scheme/không tồn tại/không hợp lệ, hệ thống trả về HTTP 401 và không chuyển tiếp tới Provider.

**Validates: Requirements 4.6**

### Property 15: Comparison_Run thực thi đúng số lần mỗi chế độ

*Với mọi* số lần lặp R là số nguyên dương, Comparison_Engine thực thi request đúng R lần ở Baseline_Mode và đúng R lần ở Optimized_Mode.

**Validates: Requirements 5.1**

### Property 16: Miền giá trị metric per-mode hợp lệ

*Với mọi* kết quả Comparison_Run hoặc Stress_Test, mỗi tập metric theo chế độ thỏa: `latency_p50_ms`, `latency_p95_ms`, `estimated_cost_usd` là số thực không âm; `prompt_tokens`, `provider_calls`, `error_429_count` là số nguyên không âm; `success_rate_pct` thuộc [0.0, 100.0].

**Validates: Requirements 5.2, 7.3**

### Property 17: Delta bằng hiệu Optimized trừ Baseline

*Với mọi* Comparison_Run hoàn tất, với mỗi metric `m`, `delta[m] == optimized[m] - baseline[m]`.

**Validates: Requirements 5.3**

### Property 18: Điều kiện đính kèm Quality_Score cho Comparison_Run

*Với mọi* Comparison_Run: nếu cả Baseline_Mode và Optimized_Mode đều thành công thì `quality_score` khác None và thuộc [0.0, 1.0]; nếu có ít nhất một chế độ thất bại (timeout hoặc lỗi) thì chế độ đó được đánh dấu `failed` kèm `failure_reason`, và `quality_score` là None.

**Validates: Requirements 5.4, 5.6**

### Property 19: Quality_Score luôn chuẩn hóa trong [0.0, 1.0]

*Với mọi* cặp câu trả lời (baseline, optimized) và mọi phương pháp tính (Cosine_Similarity hoặc LLM-judge), nếu Quality_Scorer trả về một giá trị số thì giá trị đó thuộc [0.0, 1.0].

**Validates: Requirements 6.2, 6.4**

### Property 20: Tiết kiệm luôn đi kèm chỉ báo chất lượng

*Với mọi* view-model hiển thị giá trị token/chi phí tiết kiệm (Playground, Savings_Dashboard), luôn tồn tại một chỉ báo chất lượng đi kèm trong cùng khung nhìn: hoặc một Quality_Score dạng số, hoặc chỉ báo "chưa có điểm chất lượng"; giá trị tiết kiệm không bao giờ bị ẩn khi thiếu điểm.

**Validates: Requirements 6.1, 6.5, 6.6, 12.5, 13.3**

### Property 21: Tham số Stress_Test được xác thực theo miền

*Với mọi* bộ tham số, Stress_Test_Runner chấp nhận khi và chỉ khi `N` là số nguyên dương, `duplicate_ratio` thuộc [0.0, 1.0], và `concurrency` là số nguyên dương; tham số ngoài miền bị từ chối.

**Validates: Requirements 7.1**

### Property 22: Stress_Test phát đúng số request cho mỗi chế độ

*Với mọi* `N` hợp lệ, Stress_Test_Runner phát đúng N request ở Baseline_Mode (dùng một Provider_Key duy nhất) và đúng N request ở Optimized_Mode (dùng nhiều Provider_Key với routing và fallback).

**Validates: Requirements 7.2**

### Property 23: Tiến độ Stress_Test bị chặn và đơn điệu

*Với mọi* thời điểm trong khi một Stress_Test chạy, số request hoàn tất `completed` thỏa `0 <= completed <= N` và không bao giờ giảm theo thời gian.

**Validates: Requirements 7.5**

### Property 24: Hủy Stress_Test dừng phát request mới

*Với mọi* thời điểm hủy, sau khi hủy Stress_Test_Runner không phát thêm request mới và báo cáo `completed` bằng đúng số request đã hoàn tất tính đến thời điểm hủy (`cancelled == true`).

**Validates: Requirements 7.6**

### Property 25: Round-trip lưu/đọc Provider_Profile (không gồm giá trị key)

*Với mọi* Provider_Profile hợp lệ, lưu rồi đọc lại (dạng đã che) bảo toàn `provider_type`, `base_url`, và với mỗi key: `key_id`, `quota`, `fallback_order`.

**Validates: Requirements 8.1, 8.3**

### Property 26: Thiếu trường bắt buộc thì từ chối và không ghi key

*Với mọi* Provider_Profile thiếu ít nhất một trường bắt buộc, Settings_Service từ chối lưu kèm thông điệp nêu rõ trường thiếu và Secret_Store không bị ghi thêm bất kỳ giá trị Provider_Key nào.

**Validates: Requirements 8.5**

### Property 27: base_url sai định dạng vẫn được lưu khi đủ trường

*Với mọi* Provider_Profile có đủ trường bắt buộc nhưng `base_url` sai định dạng URL, Settings_Service vẫn lưu cấu hình thành công (không xác thực định dạng `base_url`).

**Validates: Requirements 8.6**

### Property 28: Round-trip mã hóa Provider_Key at rest

*Với mọi* giá trị Provider_Key, giá trị lưu trong Secret_Store khác với plaintext (đã mã hóa), và `decrypt_in_memory` khôi phục lại đúng plaintext ban đầu.

**Validates: Requirements 9.1**

### Property 29: Hiển thị key luôn được che

*Với mọi* Provider_Key đã lưu, giá trị trả về cho Console là chuỗi che chỉ để lộ tối đa 4 ký tự cuối và không bằng giá trị đầy đủ (khi độ dài key lớn hơn 4).

**Validates: Requirements 9.2**

### Property 30: Hiển thị số liệu trace trung thực

*Với mọi* Decision_Trace, view-model trực quan hóa hiển thị các stage theo đúng thứ tự pipeline chuẩn, và mọi số liệu hiển thị (Cosine_Similarity, tỷ lệ nén, token tiết kiệm, `fallback_attempts`, `latency_ms`) bằng đúng giá trị lưu trong trace; không hiển thị số liệu nào không có nguồn trace tương ứng.

**Validates: Requirements 11.1, 11.4, 11.5**

### Property 31: Tổng hợp tiết kiệm bằng cộng dồn trace trong cửa sổ

*Với mọi* tập Decision_Trace và mọi khoảng thời gian được chọn, tổng token/chi phí tiết kiệm của Savings_Dashboard bằng đúng tổng cộng dồn giá trị tiết kiệm của các trace nằm trong cửa sổ, và tổng theo từng nguồn (cache hit, nén prompt) cộng lại bằng tổng chung.

**Validates: Requirements 13.1, 13.2**

### Property 32: Kỹ thuật không tạo tiết kiệm hiển thị 0 kèm lý do

*Với mọi* nguồn tối ưu không tạo ra tiết kiệm trong cửa sổ được chọn, Savings_Dashboard hiển thị `tokens_saved == 0` (và `cost_saved_usd == 0.0`) kèm một `not_applicable_reason` không rỗng, thay vì ẩn hoặc phóng đại.

**Validates: Requirements 13.4, 14.4**

### Property 33: Khả năng áp dụng chỉ phụ thuộc temperature

*Với mọi* giá trị `temperature`: nếu `temperature > 0` thì Semantic_Cache và Request_Collapser được đánh giá là không áp dụng kèm lý do "kết quả không xác định"; nếu `temperature == 0` thì được đánh giá là áp dụng, bất kể mọi nguồn không xác định khác.

**Validates: Requirements 14.1, 14.2**

### Property 34: Mỗi giá trị lợi ích truy vết được về trace nguồn

*Với mọi* giá trị lợi ích hiển thị trong Savings_Dashboard, tồn tại tập `source_request_ids` không rỗng gắn giá trị đó với các Decision_Trace thật tương ứng.

**Validates: Requirements 14.5**

### Property 35: Mọi phản hồi lỗi của Console_Backend dùng định dạng lỗi OpenAI

*Với mọi* phản hồi lỗi do Console_Backend trả về, payload tuân đúng định dạng lỗi OpenAI (`{"error": {message, type, param, code}}`) với HTTP status khớp loại lỗi, và không chứa giá trị Provider_Key.

**Validates: Requirements 15.4, 10.5**

### Property 36: Không xâm lấn hành vi pipeline mặc định

*Với mọi* request nghiệp vụ thường (không dùng Baseline_Mode/Comparison_Run/Stress_Test), kết quả xử lý khi Trace_Recorder được bật giống hệt kết quả khi Trace_Recorder tắt.

**Validates: Requirements 15.5**

## Error Handling

Xử lý lỗi tuân thủ nguyên tắc tích hợp không xâm lấn và an-toàn-theo-mặc-định của Cloak_Gate.

- **Lỗi ghi trace (fail-safe, R2.6):** Trace_Recorder bọc toàn bộ thao tác `finalize`/`put` trong khối bắt lỗi và chỉ log; request nghiệp vụ chính không bao giờ bị gián đoạn hay trả lỗi vì lý do trace. Đây là cùng triết lý fail-open đã dùng ở Semantic_Cache/Observability.
- **Trace không tồn tại/hết hạn (R2.3):** `GET /v1/trace/{id}` trả 404 qua `Error_Mapper.to_openai_error(..., error_type="not_found_error")`.
- **Cách ly Tenant (R2.5):** truy vấn trace của tenant khác trả 404 (không phân biệt "không tồn tại" và "không thuộc tenant" để tránh rò rỉ sự tồn tại).
- **Redaction luôn thành công (R3.4):** Secret_Redactor không bao giờ ném lỗi làm hỏng việc lưu trace; nếu còn mẫu khớp sau khi che, vẫn lưu bản đã che.
- **Comparison/Stress một chế độ lỗi (R5.6, R7.6):** chế độ lỗi/timeout được đánh dấu `failed` + `failure_reason`; Quality_Score bị bỏ; chế độ còn lại vẫn báo cáo bình thường.
- **Settings thiếu trường (R8.5):** trả lỗi `invalid_request_error` (400) nêu tên trường thiếu; Secret_Store không bị ghi; không log giá trị key.
- **Bí mật không rò rỉ khi có lỗi (R9.4, R15.3):** mọi thông điệp lỗi đi qua `Error_Mapper` với danh sách `secrets` để che Provider_Key; lỗi nội bộ dùng thông điệp cố định an toàn (`from_internal_error`).
- **Console (R10.5):** khi endpoint trả lỗi, Console hiển thị `error.message` đã che; không bao giờ hiển thị giá trị key.
- **Dashboard thiếu dữ liệu thật (R13.6):** hiển thị empty/error state, tuyệt đối không thay bằng dữ liệu mô phỏng.

## Testing Strategy

Áp dụng phương pháp kiểm thử kép: **property-based test** cho lớp logic backend và **example/snapshot/integration test** cho UI, hạ tầng và tích hợp.

### Property-Based Testing (lớp logic Console_Backend)

- **Thư viện:** dùng [Hypothesis](https://hypothesis.readthedocs.io/) cho Python (KHÔNG tự hiện thực PBT). Console frontend không dùng PBT.
- **Cấu hình:** mỗi property test chạy tối thiểu 100 vòng lặp (`@settings(max_examples=100)`).
- **Gắn thẻ:** mỗi test property gắn comment theo định dạng **Feature: cloak-gate-console, Property {number}: {property_text}**.
- **Ánh xạ:** mỗi property (1–36) ở phần Correctness Properties được hiện thực bằng ĐÚNG MỘT property test.
- **Generators trọng yếu:**
  - Decision_Trace/StageRecord: sinh status, reason, và số liệu ngẫu nhiên gồm biên (0, 0.0, ratio nằm trong và ngoài (0,1], compressed_tokens == 0 cho edge-case 1.8).
  - Cặp (similarity, threshold): bao gồm biên 0.0/0.0 và các trường hợp bằng nhau (Property 4).
  - temperature: gồm 0, số dương nhỏ, số dương lớn (Property 33).
  - Provider_Key/secret: chuỗi ngẫu nhiên gồm ký tự đặc biệt, độ dài <=4 và >4 (Property 9, 10, 28, 29).
  - Tập trace đa-tenant và mốc thời gian `now` để kiểm retention và cách ly (Property 5, 6, 7).
  - R, N, duplicate_ratio, concurrency: gồm biên và giá trị ngoài miền (Property 15, 21, 22).

### Example / Unit Tests

- Luật quyết định và tích hợp Error_Mapper (định dạng lỗi OpenAI cho các mã 400/404).
- Provider cụ thể trong Settings: Gemini, DeepSeek, Qwen, GLM với `base_url` tương ứng (R8.2).
- Ghi cấu hình + reload Router sau khi lưu profile (R8.4, R8.7) — integration test in-process.
- Trace có trạng thái mâu thuẫn (vừa skipped vừa applied) vẫn hiển thị reason (R11.3) — edge-case test.
- Nhập key mới cho phép giá trị đầy đủ trước khi submit (R9.3).

### Integration Tests

- Round-trip end-to-end: gửi request qua `POST /v1/chat/completions`, đọc `x-request-id`, truy vấn `GET /v1/trace/{id}`, xác nhận trace phản ánh các stage thật (R1.11, R5.5, R7.4, R13.5, R15.2 — xác minh số liệu bắt nguồn từ `CacheResult`/`CompressResult`/`ProviderKeyState`/Observability thật).
- Comparison_Run và Stress_Test in-process với pipeline dùng Provider giả lập (mock LiteLLM) để tránh gọi mạng nhưng vẫn đi qua logic thật.

### Frontend Tests (Console)

- **Snapshot/component test** (React Testing Library): trạng thái loading khi chờ backend, không render dữ liệu tự sinh (R10.3); hiển thị lỗi không lộ key (R10.5); phân biệt applied/skipped (R11.2); bố cục hai câu trả lời cạnh nhau (R12.2).
- **Smoke test**: `docker compose up` khởi động Console và kết nối được Console_Backend (R10.4); sự hiện diện các route trang (R10.2); ngăn xếp React + TypeScript (Vite) + Cloudscape (R10.1).

### Smoke / Review Checks (không phù hợp PBT)

Các ràng buộc mang tính nguyên tắc/nguồn gốc/kiến trúc được kiểm bằng review và smoke test thay vì property test: R1.11, R5.5, R6.3, R7.4, R9.5, R9.6, R9.7, R10.1, R10.4, R10.6, R13.5, R14.3, R15.1, R15.2.
