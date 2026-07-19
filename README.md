# Cloak Gate - Hướng Dẫn Sử Dụng & Vận Hành

**Cloak Gate** là một API Gateway thông minh, hiệu năng cao, tương thích hoàn toàn với chuẩn OpenAI API. Hệ thống cung cấp các tính năng nâng cao: xác thực tích hợp Tenant, giới hạn tần suất (Rate Limiting), Gộp Request trùng lặp (Collapser), Cache ngữ nghĩa (Semantic Cache), làm giàu ngữ cảnh (RAG Plugin), tóm tắt lịch sử (Context Worker), nén prompt (Prompt Compressor) và định tuyến động có fallback (Stateful Router).

---

## 1. Yêu Cầu Hệ Thống & Cài Đặt

### Cài đặt thư viện (Chạy cục bộ)
Ứng dụng yêu cầu Python 3.11+. Hãy cài đặt các dependencies từ `requirements.txt`:
```bash
pip install -r requirements.txt
```

### Hạ tầng phụ thuộc
Để ứng dụng hoạt động đầy đủ, bạn cần có:
* **Redis**: Bộ lưu trữ cache ngữ nghĩa và đếm rate limit.
* **Qdrant**: Vector Database lưu trữ embeddings cho RAG.
* **RabbitMQ**: Message broker quản lý hàng đợi tác vụ tóm tắt hội thoại của Celery.

Các dịch vụ này được cấu hình chạy tự động và cắm sẵn healthcheck trong tệp `docker-compose.yml`.

---

## 2. Cấu Hình Ứng Dụng (`config.yaml`)

Tạo một tệp cấu hình `config.yaml` tại thư mục gốc của dự án. File này chứa cấu hình nhà cung cấp (Providers), định tuyến model và các tham số kỹ thuật.

### Ví dụ tệp `config.yaml`:
```yaml
# Định cấu hình các nhà cung cấp dịch vụ LLM thượng nguồn (Upstream Providers)
providers:
  - name: "openai"
    base_url: "https://api.openai.com/v1"
    keys:
      - key_id: "key-openai-primary"
        provider: "openai"
        api_key_env: "OPENAI_API_KEY"      # Nạp từ biến môi trường
        models: ["gpt-4", "text-embedding-3-small"]
        max_requests: 100                 # Hạn mức request/phút
        max_tokens: 80000                 # Hạn mức token/phút
        registration_order: 1             # Độ ưu tiên (nhỏ nhất trước)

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

# Định tuyến Model và Fallback Chain (R4)
model_routes:
  gpt-4:
    fallback_chain:
      - provider: "anthropic"
        model: "claude-3-opus"

# Ngưỡng cấu hình hệ thống
cache_threshold: 0.85          # Độ tương đồng cosine tối thiểu để hit Semantic Cache
cache_ttl_s: 3600             # Thời gian sống của cache (giây)
compression_min_ratio: 0.5    # Tỷ lệ nén tối thiểu an toàn (nén không được < 50% token gốc)
context_token_threshold: 2000 # Ngưỡng kích hoạt tóm tắt lịch sử hội thoại
context_k_recent: 5           # Số tin nhắn gần nhất được giữ lại nguyên vẹn không tóm tắt
summary_timeout_s: 5          # Timeout cho tác vụ tóm tắt / nén sâu (giây)
max_fallback_retries: 3       # Số lần thử fallback tối đa
```

### Bảo mật API Keys:
Đúng như đặc tả **R13.2**, tuyệt đối **không** ghi đè API Key thật vào tệp `config.yaml`. Thay vào đó, hãy khai báo biến môi trường tương ứng:
```bash
# Thiết lập API Keys thực tế trên môi trường chạy của bạn:
export OPENAI_API_KEY="sk-proj-xxxx"
export ANTHROPIC_API_KEY="sk-ant-xxxx"
```

---

## 3. Khởi Chạy Ứng Dụng

### Cách 1: Chạy cục bộ bằng Uvicorn
```bash
# Thiết lập tệp cấu hình
export CONFIG_PATH="config.yaml"
# Khởi chạy cổng API Gateway lắng nghe ở cổng 8000
uvicorn app.gateway:app --host 0.0.0.0 --port 8000
```

### Cách 2: Đóng gói và chạy bằng Docker Compose (Khuyên dùng)
Docker Compose tự động thiết lập đầy đủ Gateway cùng với các dịch vụ bổ trợ (Redis, Qdrant, RabbitMQ):
```bash
docker compose up --build
```
Ứng dụng sẽ sẵn sàng nhận request tại cổng `8000`.

---

## 4. Cách Sử Dụng API (Endpoints & Payloads)

Mọi lời gọi API qua cổng Cloak Gate đều cần được xác thực bằng mã **Virtual Key** thông qua Header `Authorization: Bearer <key>`.

### 4.1 Chat Completions (`POST /v1/chat/completions`)

Tương thích hoàn toàn với thư viện OpenAI SDK.

**Request mẫu (Không Stream):**
```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer test-active-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4",
    "messages": [
      {"role": "user", "content": "Xin chào, bạn là ai?"}
    ],
    "compress": true
  }'
```
*Lưu ý:* Cờ `"compress": true` sẽ kích hoạt tầng nén heuristic thu gọn khoảng trắng thừa để tiết kiệm token.

**Request mẫu (Streaming SSE):**
```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer test-active-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4",
    "messages": [
      {"role": "user", "content": "Kể cho tôi nghe một câu chuyện dài"}
    ],
    "stream": true
  }'
```
Gateway sẽ trả về dữ liệu streaming chuẩn Server-Sent Events (SSE). Nếu Provider bị đứt kết nối hoặc chậm chunk > 60s, Gateway sẽ tự động trả về lỗi dạng JSON OpenAI và đóng kết nối an toàn.

---

### 4.2 Embeddings (`POST /v1/embeddings`)

**Request mẫu:**
```bash
curl -X POST http://localhost:8000/v1/embeddings \
  -H "Authorization: Bearer test-active-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "text-embedding-3-small",
    "input": "Nội dung cần nhúng vector"
  }'
```

---

### 4.3 Danh sách Models (`GET /v1/models`)

Lấy danh sách các models đang được hỗ trợ và định tuyến trong hệ thống.
```bash
curl -X GET http://localhost:8000/v1/models \
  -H "Authorization: Bearer test-active-key"
```

---

### 4.4 Health Check (`GET /health`)

Kiểm tra trạng thái sẵn sàng của Gateway cùng tất cả các dịch vụ phụ thuộc (Redis, Vector DB, Message Broker) trong tối đa 2 giây. Không yêu cầu token xác thực.

```bash
curl -X GET http://localhost:8000/health
```

**Response thành công (HTTP 200):**
```json
{
  "status": "sẵn sàng",
  "ready": true,
  "dependencies": {
    "API_Gateway": true,
    "Redis": true,
    "Vector_DB": true,
    "message broker": true
  },
  "failed_dependencies": []
}
```

**Response lỗi khi có dịch vụ chết (HTTP 503):**
```json
{
  "status": "không sẵn sàng",
  "ready": false,
  "dependencies": {
    "API_Gateway": true,
    "Redis": false,
    "Vector_DB": true,
    "message broker": true
  },
  "failed_dependencies": ["Redis"]
}
```

---

### 4.5 Metrics Prometheus (`GET /metrics`)

Cung cấp metrics hiệu năng để tích hợp với Prometheus & Grafana. Không yêu cầu xác thực.
```bash
curl -X GET http://localhost:8000/metrics
```
Các thông số đo lường bao gồm:
* Số lượng request thành công/lỗi theo Provider và Model.
* Độ trễ trung bình của các lời gọi API thượng nguồn.
* Tổng số token tiết kiệm được nhờ Cache Hit và Prompt Compressor.
* Thống kê các lỗi Rate Limit (HTTP 429) từ Provider để phân tích tải.

---

## 5. Tích Hợp Làm Drop-in Replacement Trong Các Dự Án

Vì Cloak Gate tương thích 100% với chuẩn OpenAI API, các lập trình viên của các dự án khác có thể sử dụng trực tiếp thư viện SDK chính thức của OpenAI hoặc các thư viện gọi LLM tiêu chuẩn (LangChain, LlamaIndex, v.v.) mà **không cần sửa đổi logic code**.

Họ chỉ cần thực hiện 2 thay đổi nhỏ khi khởi tạo client:
1. **`base_url` / `baseURL`**: Chuyển hướng từ `https://api.openai.com/v1` sang địa chỉ của Cloak Gate (ví dụ: `http://localhost:8000/v1`).
2. **`api_key` / `apiKey`**: Điền Virtual Key được Cloak Gate cấp (thay cho OpenAI API Key thật).

### Ví dụ tích hợp:

#### 1. Python (OpenAI SDK)
```python
from openai import OpenAI

# Khởi tạo client trỏ tới Cloak Gate
client = OpenAI(
    base_url="http://localhost:8000/v1",       # Địa chỉ Cloak Gate
    api_key="your-cloak-gate-virtual-key"      # Virtual Key được cấp
)

response = client.chat.completions.create(
    model="gpt-4",
    messages=[{"role": "user", "content": "Hello!"}]
)
print(response.choices[0].message.content)
```

#### 2. Node.js / JavaScript (OpenAI SDK)
```javascript
import OpenAI from 'openai';

// Khởi tạo client trỏ tới Cloak Gate
const openai = new OpenAI({
  baseURL: 'http://localhost:8000/v1',       // Địa chỉ Cloak Gate
  apiKey: 'your-cloak-gate-virtual-key',     // Virtual Key được cấp
});

const completion = await openai.chat.completions.create({
  model: 'gpt-4',
  messages: [{ role: 'user', content: 'Hello!' }],
});
console.log(completion.choices[0].message.content);
```

### Tại sao cách này giải quyết triệt để vấn đề Rate Limit?
- **Tự động Cooldown & Fallback**: Khi một Key bất kỳ trong pool bị rate limit (lỗi 429), Cloak Gate tự động đưa key đó vào cooldown trong 60 giây và chuyển tiếp yêu cầu sang các key/provider dự phòng khác (ví dụ: gpt-4 lỗi sẽ tự động chuyển sang Claude 3). Phía Client sẽ nhận về kết quả thành công mà không hề biết có lỗi 429 xảy ra ở phía sau.
- **Semantic Caching**: Nhờ tầng Semantic Cache, các câu hỏi tương tự nhau sẽ được trả về ngay từ Redis Cache mà không cần gọi đến LLM Provider, giúp bảo toàn số lượng request giới hạn của API Key.

