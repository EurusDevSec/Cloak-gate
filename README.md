# Cloak Gate — API Gateway Tránh Rate Limit cho LLM + Console Hộp Kính

**Cloak Gate** là một API Gateway thông minh, tương thích 100% với chuẩn OpenAI API, giải quyết triệt để vấn đề **Rate Limit (HTTP 429)** khi gọi API LLM. Gateway tự động quản lý pool nhiều API key, đưa key lỗi vào cooldown, và định tuyến sang key/provider dự phòng (fallback) hoàn toàn tự động — kèm semantic cache, nén prompt, quản trị ngữ cảnh và RAG.

**Cloak Gate Console** là giao diện web đồng hành (React + TypeScript + AWS Cloudscape) biến gateway từ "hộp đen" thành "hộp kính": trực quan hóa từng quyết định của pipeline theo từng request, so sánh Baseline vs Optimized, chạy stress test, xem tiết kiệm token/chi phí kèm chỉ báo chất lượng, và quản lý provider/key qua UI.

---

## Mục lục

1. [Tính năng chính](#1-tính-năng-chính)
2. [Kiến trúc & thành phần](#2-kiến-trúc--thành-phần)
3. [Cấu hình (`config.yaml`)](#3-cấu-hình-configyaml)
4. [Khởi chạy nhanh bằng Docker](#4-khởi-chạy-nhanh-bằng-docker)
5. [Sử dụng Gateway (Drop-in OpenAI)](#5-sử-dụng-gateway-drop-in-openai)
6. [Sử dụng Console (hộp kính)](#6-sử-dụng-console-hộp-kính)
7. [Tham chiếu API](#7-tham-chiếu-api)
8. [Phát triển & kiểm thử](#8-phát-triển--kiểm-thử)
9. [Bảo mật](#9-bảo-mật)

---

## 1. Tính năng chính

**Gateway (lõi middleware)**
- Tương thích OpenAI API (`/v1/chat/completions`, `/v1/embeddings`, `/v1/models`) — drop-in replacement.
- Định tuyến nhận biết rate-limit + fallback tự động giữa nhiều key/provider (tránh 429).
- Semantic Cache (bỏ qua với `temperature > 0`), Request Collapser, Prompt Compressor, Context Worker, RAG.
- Observability (Prometheus `/metrics`), health check `/health`, alerting.

**Console (hộp kính)** — mỗi request để lại một `Decision_Trace` có cấu trúc:
- **Trace**: xem giai đoạn nào chạy/bị bỏ qua kèm lý do và số liệu thật.
- **Playground**: gửi 1 prompt, chạy Baseline vs Optimized song song, xem delta + Quality_Score.
- **Stress Test**: bắn N request (1 key vs nhiều key + fallback), theo dõi tiến độ, hủy giữa chừng.
- **Savings Dashboard**: tổng token/chi phí tiết kiệm theo nguồn, luôn kèm chỉ báo chất lượng.
- **Settings**: thêm provider/key (Gemini, DeepSeek, Qwen, GLM...) qua UI; key mã hóa at-rest, hiển thị dạng che `••••abcd`.

---

## 2. Kiến trúc & thành phần

| Thành phần | Cổng | Vai trò |
| --- | --- | --- |
| `api_gateway` | `8000` | FastAPI + pipeline + Console_Backend (các endpoint `/v1/*`) |
| `console` | `5173` | Web UI (React + Vite + Cloudscape) |
| `redis` | — | Semantic cache + Trace_Store |
| `vector_db` (Qdrant) | — | Embedding cho RAG |
| `message_broker` (RabbitMQ) | — | Hàng đợi tóm tắt ngữ cảnh |

Console_Backend nhúng thẳng trong `app/` và **không thay đổi hành vi** các route `/v1/*` hiện có khi không bật tính năng Console.

---

## 3. Cấu hình (`config.yaml`)

Tạo tệp `config.yaml` tại thư mục gốc để khai báo provider, key và định tuyến dự phòng:

```yaml
# Nhà cung cấp LLM (Upstream Providers)
providers:
  - name: "openai"
    base_url: "https://api.openai.com/v1"
    keys:
      - key_id: "key-openai-primary"
        provider: "openai"
        api_key_env: "OPENAI_API_KEY"      # Nạp từ biến môi trường, KHÔNG nhúng key vào file
        models: ["gpt-4", "text-embedding-3-small"]
        max_requests: 100
        max_tokens: 80000
        registration_order: 1

  - name: "anthropic"
    base_url: "https://api.anthropic.com"
    keys:
      - key_id: "key-anthropic-backup"
        provider: "anthropic"
        api_key_env: "ANTHROPIC_API_KEY"
        models: ["claude-3-opus"]
        max_requests: 50
        max_tokens: 40000
        registration_order: 2

# Định tuyến dự phòng: khi gpt-4 hết key/429 -> fallback sang claude-3-opus
model_routes:
  gpt-4:
    fallback_chain:
      - provider: "anthropic"
        model: "claude-3-opus"

# Cấu hình hệ thống mặc định
cache_threshold: 0.85          # Độ tương đồng tối thiểu để hit cache
cache_ttl_s: 3600              # Thời gian lưu cache (giây)
compression_min_ratio: 0.5     # Tỷ lệ nén prompt tối thiểu
context_token_threshold: 2000  # Ngưỡng tóm tắt lịch sử hội thoại
context_k_recent: 5            # Giữ lại 5 tin nhắn gần nhất khi tóm tắt
summary_timeout_s: 5           # Timeout tóm tắt
max_fallback_retries: 3        # Thử lại tối đa 3 lần khi lỗi
```

> Ngoài `config.yaml`, provider/key cũng có thể thêm động qua **Console → Settings** mà không cần sửa file hay restart.

---

## 4. Khởi chạy nhanh bằng Docker

Không cần cài Python/Node. Docker Compose đóng gói toàn bộ: Gateway, Console, Redis, Qdrant, RabbitMQ.

### Bước 1 — Khai báo API key thật
```bash
export OPENAI_API_KEY="sk-proj-xxxx"
export ANTHROPIC_API_KEY="sk-ant-xxxx"
# (tuỳ chọn) khóa mã hóa cho Secret_Store của Console; nếu bỏ trống sẽ tự sinh:
export CLOAK_SECRET_STORE_KEY="$(python -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')"
```

### Bước 2 — Chạy toàn bộ ngăn xếp
```bash
docker compose up -d --build
```

Sau vài giây:
- **Gateway API**: `http://localhost:8000`
- **Console UI**: `http://localhost:5173`

Kiểm tra nhanh:
```bash
curl http://localhost:8000/health
```

---

## 5. Sử dụng Gateway (Drop-in OpenAI)

Chỉ cần đổi `base_url` và `api_key` (Virtual Key do Cloak Gate cấp) — giữ nguyên code.

**Python**
```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8000/v1",
    api_key="your-cloak-gate-virtual-key",
)

resp = client.chat.completions.create(
    model="gpt-4",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(resp.choices[0].message.content)
```

**Node.js**
```javascript
import OpenAI from 'openai';

const openai = new OpenAI({
  baseURL: 'http://localhost:8000/v1',
  apiKey: 'your-cloak-gate-virtual-key',
});

const completion = await openai.chat.completions.create({
  model: 'gpt-4',
  messages: [{ role: 'user', content: 'Hello!' }],
});
console.log(completion.choices[0].message.content);
```

**Chế độ Baseline (tắt mọi tối ưu, để so sánh A/B):** thêm header `X-Cloak-Mode: baseline` hoặc trường `cloak_baseline: true` trong body. Vẫn yêu cầu Virtual Key, vẫn định tuyến tới provider, nhưng bỏ qua cache/collapser/compressor/context/RAG.

---

## 6. Sử dụng Console (hộp kính)

Mở `http://localhost:5173`. Console gọi Console_Backend qua Virtual Key (cấu hình `VITE_CONSOLE_VIRTUAL_KEY` / `VITE_CONSOLE_BACKEND_URL`).

- **Trace** — dán một `Request_Id` (lấy từ header `x-request-id` của mọi phản hồi gateway) để xem toàn bộ đường đi pipeline: stage nào applied/skipped, lý do, và số liệu thật (similarity, ratio, tokens_saved, fallback_attempts, latency...).
- **Playground** — nhập prompt, chạy Comparison_Run; xem hai câu trả lời cạnh nhau, delta (độ trễ/token/chi phí/429) và Quality_Score. Nếu một chế độ lỗi vẫn hiển thị chế độ còn lại.
- **Stress Test** — cấu hình `N` / `duplicate_ratio` / `concurrency`; theo dõi tiến độ `completed/N` theo thời gian; hủy giữa chừng; so sánh success rate, số 429, token tiết kiệm, chi phí giữa 1 key vs nhiều key + fallback.
- **Savings Dashboard** — tổng token/chi phí tiết kiệm theo cửa sổ thời gian, tách theo nguồn (cache hit / nén prompt), luôn kèm Quality_Score; hiển thị 0 kèm lý do khi kỹ thuật không áp dụng (ví dụ `temperature > 0`).
- **Settings** — thêm Provider_Profile + key (Gemini/DeepSeek/Qwen/GLM...). Key hiển thị đầy đủ khi nhập, sau khi lưu chỉ còn dạng che `••••abcd`; Router được nạp lại ngay, không cần restart.

---

## 7. Tham chiếu API

**Endpoint OpenAI-compatible**
| Method | Path | Mô tả |
| --- | --- | --- |
| POST | `/v1/chat/completions` | Chat completions (hỗ trợ `stream`) |
| POST | `/v1/embeddings` | Tạo embedding |
| GET | `/v1/models` | Danh sách model khả dụng |

**Endpoint Console_Backend** (yêu cầu Virtual Key)
| Method | Path | Mô tả |
| --- | --- | --- |
| GET | `/v1/trace/{request_id}` | Decision_Trace của một request (che bí mật, cách ly theo tenant) |
| POST | `/v1/console/comparison` | Chạy Comparison_Run (Baseline vs Optimized) |
| POST | `/v1/console/stress` | Khởi tạo Stress_Test (trả `handle_id`) |
| GET | `/v1/console/stress/{handle_id}` | Tiến độ Stress_Test |
| POST | `/v1/console/stress/{handle_id}/cancel` | Hủy Stress_Test |
| GET | `/v1/console/savings` | Tổng hợp tiết kiệm theo cửa sổ thời gian |
| POST | `/v1/console/settings/providers` | Tạo/lưu Provider_Profile + key |
| GET | `/v1/console/settings/providers/{profile_id}` | Xem profile (key đã che) |

**Endpoint vận hành** (không cần xác thực)
| Method | Path | Mô tả |
| --- | --- | --- |
| GET | `/health` | Trạng thái Gateway, Redis, Vector DB, Message Broker |
| GET | `/metrics` | Prometheus metrics (token tiết kiệm, độ trễ, số 429) |

Mọi phản hồi lỗi tuân theo định dạng lỗi OpenAI và đính kèm `request_id`.

---

## 8. Phát triển & kiểm thử

**Backend (Python 3.11)**
```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

**Frontend Console (Node)**
```bash
cd console
npm install
npm run dev        # dev server http://localhost:5173
npm run build      # kiểm tra type + build vào dist/
```
Chạy dev Console ngoài docker: đặt `VITE_CONSOLE_BACKEND_URL=http://localhost:8000`.

---

## 9. Bảo mật

- **Virtual Key**: client xác thực với Gateway bằng Virtual Key; Provider_Key thật không bao giờ lộ ra client.
- **Provider_Key mã hóa at-rest** (Fernet) trong Secret_Store; giải mã chỉ trong bộ nhớ server khi gọi provider; không nhúng key trong mã nguồn; không ghi key vào log.
- **Trace an toàn**: Decision_Trace chỉ tham chiếu `key_id`, mọi giá trị khớp mẫu key đều bị che trước khi lưu.
- **Console dev-server không tự xác thực** ở tầng dev; kiểm soát truy cập nằm ở tầng API (Virtual Key). Khi phơi cổng `5173` ra mạng, hãy đặt sau reverse proxy có xác thực nếu triển khai ngoài môi trường self-hosted một người dùng.
