# Cloak Gate - API Gateway Tự Động Tránh Rate Limit cho LLM

**Cloak Gate** là một API Gateway thông minh, hiệu năng cao, tương thích 100% với chuẩn OpenAI API. 

Hệ thống được thiết kế để giải quyết triệt để vấn đề bị **Rate Limit (HTTP 429)** khi gọi API LLM bằng cách tự động quản lý một pool nhiều API keys, tự động đưa key bị lỗi vào trạng thái chờ (cooldown) và định tuyến sang key/provider dự phòng (fallback) khác một cách hoàn toàn tự động. Ngoài ra, Gateway còn hỗ trợ cache ngữ nghĩa (Semantic Cache) giúp phản hồi nhanh và giảm số lượt gọi API thực tế.

---

## 1. Cấu Hình Ứng Dụng (`config.yaml`)

Tạo một tệp cấu hình `config.yaml` tại thư mục gốc của dự án để khai báo danh sách API keys và định tuyến dự phòng:

```yaml
# Cấu hình các nhà cung cấp dịch vụ LLM (Upstream Providers)
providers:
  - name: "openai"
    base_url: "https://api.openai.com/v1"
    keys:
      - key_id: "key-openai-primary"
        provider: "openai"
        api_key_env: "OPENAI_API_KEY"      # Nạp từ biến môi trường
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

# Định tuyến dự phòng (R4)
model_routes:
  gpt-4:
    fallback_chain:
      - provider: "anthropic"
        model: "claude-3-opus"

# Cấu hình hệ thống mặc định
cache_threshold: 0.85          # Độ tương đồng tối thiểu để hit cache
cache_ttl_s: 3600             # Thời gian lưu cache (giây)
compression_min_ratio: 0.5    # Tỷ lệ nén prompt tối thiểu
context_token_threshold: 2000 # Ngưỡng tóm tắt lịch sử hội thoại
context_k_recent: 5           # Giữ lại 5 tin nhắn gần nhất khi tóm tắt
summary_timeout_s: 5          # Timeout tóm tắt
max_fallback_retries: 3       # Thử lại tối đa 3 lần khi lỗi
```

---

## 2. Khởi Chạy Nhanh Bằng Docker (Khuyên Dùng)

Bạn không cần cài đặt Python hay bất kỳ thư viện nào khác trên máy. Hệ thống đã được đóng gói sẵn toàn bộ các dịch vụ bổ trợ (FastAPI, Redis, Qdrant, RabbitMQ) qua Docker Compose.

### Bước 1: Khai báo API Keys thực tế
```bash
export OPENAI_API_KEY="sk-proj-xxxx"
export ANTHROPIC_API_KEY="sk-ant-xxxx"
```

### Bước 2: Chạy Docker Compose
```bash
docker compose up -d --build
```
Hệ thống sẽ khởi động hoàn toàn trong vài giây. Cổng API Gateway sẽ lắng nghe tại địa chỉ: `http://localhost:8000`.

---

## 3. Tích Hợp Vào Dự Án Khác (Drop-in Replacement)

Các dự án khác có thể sử dụng thư viện OpenAI SDK tiêu chuẩn để gọi Cloak Gate mà **không cần sửa đổi logic code**, chỉ cần đổi 2 tham số cấu hình:

### 1. Dự án Python (OpenAI SDK)
```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8000/v1",       # Trỏ sang Cloak Gate
    api_key="your-cloak-gate-virtual-key"      # Virtual Key được cấp
)

response = client.chat.completions.create(
    model="gpt-4",
    messages=[{"role": "user", "content": "Hello!"}]
)
print(response.choices[0].message.content)
```

### 2. Dự án Node.js (OpenAI SDK)
```javascript
import OpenAI from 'openai';

const openai = new OpenAI({
  baseURL: 'http://localhost:8000/v1',       # Trỏ sang Cloak Gate
  apiKey: 'your-cloak-gate-virtual-key',     # Virtual Key được cấp
});

const completion = await openai.chat.completions.create({
  model: 'gpt-4',
  messages: [{ role: 'user', content: 'Hello!' }],
});
console.log(completion.choices[0].message.content);
```

---

## 4. Các Endpoint Bổ Trợ Khác

* **Kiểm tra trạng thái hệ thống**:
  ```bash
  curl http://localhost:8000/health
  ```
  *(Trả về danh sách trạng thái của API Gateway, Redis, Vector Database, Message Broker)*

* **Thu thập metrics hiệu năng**:
  ```bash
  curl http://localhost:8000/metrics
  ```
  *(Trả về Prometheus metrics về số lượng token tiết kiệm, độ trễ và số lỗi 429)*
