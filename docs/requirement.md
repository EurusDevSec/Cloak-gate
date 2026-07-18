1. Bài toán thực tế (Problem Statement)Khi các lập trình viên tích hợp AI vào dự án của họ (ứng dụng web, hệ thống nội bộ, tool tự động hóa), họ thường gặp phải 3 "nỗi đau" cực lớn nếu sử dụng Free API hoặc tài khoản có ngân sách thấp:Chết vì Rate Limit (Lỗi 429): Các nhà cung cấp miễn phí (như Google Gemini Free, Groq Llama) thường giới hạn số request trên mỗi phút (RPM) rất khắt khe. Chỉ cần 10 người dùng nhấn nút cùng lúc, hệ thống sẽ sập.Cạn kiệt Token (Lỗi 400): Gửi nguyên một đoạn chat dài hoặc tài liệu lớn lên API gây lãng phí token và nhanh chóng chạm ngưỡng giới hạn.Code bị "chết cứng" (Vendor Lock-in): Khi một nhà cung cấp đổi chính sách hoặc sập server, lập trình viên phải sửa lại toàn bộ mã nguồn của họ để chuyển sang API khác.Thực trạng: Lập trình viên hiện tại phải tự viết các đoạn code chắp vá trong ứng dụng của họ để catch lỗi, tự viết hàm sleep/retry, tự lo quản lý mảng API keys. Việc này vi phạm nguyên tắc thiết kế phần mềm sạch (Clean Architecture).2. Giải pháp và Lý do (Solution & Rationale)Giải pháp: Xây dựng một Middleware (Phần mềm trung gian) hoạt động như một Trạm kiểm soát độc lập.Dự án của bạn sẽ đứng giữa Ứng dụng của người dùng và các Nhà cung cấp LLM. Nó sẽ hứng toàn bộ "đạn" (traffic) và xử lý mọi vấn đề về tối ưu trước khi thực sự gọi API ngoài.Lý do giải pháp này mang lại giá trị tuyệt đối (Developer Experience - DX):Zero Code Change (Không cần sửa code): Dự án của bạn sẽ giả lập chuẩn giao tiếp của OpenAI. Người dùng chỉ cần đổi base_url trong code cũ của họ trỏ về máy chủ của bạn (ví dụ: http://localhost:8000/v1).Drop-in Infrastructure: Họ có thể chạy dự án của bạn bằng một lệnh docker compose up và lập tức sở hữu một hệ thống chịu tải chuẩn Enterprise.3. Ngăn xếp Công nghệ (Tech Stack)Để hệ thống hoạt động ổn định và dễ đóng gói, hãy sử dụng các công nghệ tiêu chuẩn của dân DevOps:Thành phầnCông nghệ được chọnVai tròCore APIPython (FastAPI)Ngôn ngữ phổ biến nhất cho AI, bất đồng bộ (async), tốc độ cao.Load BalancerLiteLLMLõi xoay vòng (Round-robin) API Key và chuẩn hóa giao tiếp về định dạng OpenAI.Caching DBRedisLưu trữ cache siêu tốc và xử lý Queue. Phù hợp cho hạ tầng phân tán.Nén PromptLLMLinguaLọc bỏ từ vô nghĩa, giảm token đầu vào.Đóng góiDocker & Docker ComposeGom tất cả vào một khối thống nhất để người dùng khác dễ dàng triển khai.


---

## TỔNG QUAN DỰ ÁN: CLOAK GATE 🛡️

**Định vị:** High-Performance, Rate-Limit-Aware LLM API Middleware.
**Mục tiêu:** Đứng giữa User Application và Free/Paid LLM Providers. Bảo vệ API Key khỏi cạn kiệt, giảm thiểu tối đa độ trễ, tự động hóa quản trị Context và RAG với chi phí vận hành bằng $0 (chỉ tốn tiền thuê server).

### Ngăn xếp Công nghệ Định hình lại (Tech Stack v2.0)

Được chuẩn hóa cho kiến trúc Microservices, chịu tải cao và không phụ thuộc vào GPU.

| Lớp (Layer) | Công nghệ SOTA | Lý do chọn (Theo đề xuất mới) |
| --- | --- | --- |
| **API Gateway Core** | FastAPI + LiteLLM | Xử lý bất đồng bộ, tính toán Token-Bucket bằng Header trả về, hỗ trợ Streaming. |
| **Semantic Cache** | Redis + **FastEmbed** | FastEmbed chạy Local bằng CPU, nhúng Vector siêu tốc mà không tốn 1 token API nào. |
| **Vector DB (RAG)** | **Qdrant** (gRPC) | Container độc lập, scale tốt cho Microservices, vượt trội hoàn toàn so với ChromaDB. |
| **Context/Worker** | RabbitMQ / Celery | Tách luồng (Decoupling) tác vụ tóm tắt hội thoại, không làm block Main Thread. |
| **Compression** | Heuristic Rules (CPU) | Dùng quy tắc Stop-words/Regex thay vì LLMLingua để tránh nghẽn cổ chai trên server thường. |
| **Observability** | Prometheus/Grafana | Trực quan hóa số tiền tiết kiệm được, theo dõi Health Check của từng API Key. |

---

## LỘ TRÌNH TRIỂN KHAI (6 GIAI ĐOẠN)

* Giai đoạn 1: Core Gateway & Rate-Limit Router
Xây dựng "Tấm áo choàng" bảo vệ với khả năng định tuyến thông minh và gộp request.

* **Rate-Limit-Aware Routing:** Cấu hình LiteLLM đọc Header của nhà cung cấp (`x-ratelimit-remaining`). Gateway sẽ ưu tiên Key có lượng token/request khả dụng cao nhất, khai tử hoàn toàn kiểu Round-robin mù quáng.
* **Dynamic Fallback:** Cấu hình mảng model ánh xạ: Nếu `Llama-3-70b (Groq)` sập -> tự động stream `Gemini-1.5-Flash (Google)` thế chỗ.
* **Request Collapsing:** Viết middleware băm (Hash) các request đang in-flight (đang chờ xử lý). Nếu 10 user gửi trùng 1 câu hỏi cùng một mili-giây, chỉ 1 request được đi ra ngoài, 9 kết nối còn lại sẽ subscribe vào stream trả về.


* Giai đoạn 2: Zero-Cost Semantic Cache
Xây dựng bộ nhớ đệm ngữ nghĩa tốc độ ánh sáng mà không phụ thuộc API bên ngoài.

* **Local Embedding:** Tích hợp thư viện `fastembed` hoặc `SentenceTransformers` (dùng model siêu nhẹ `all-MiniLM-L6-v2`) để biến Prompt thành Vector trực tiếp trên CPU của Gateway.
* **Redis Store:** Lưu Vector và Mapping kết quả vào Redis. Đặt ngưỡng Cosine Similarity > 92% để kích hoạt Cache Hit, nhả kết quả tức thì không tốn 1 đồng token.


* Giai đoạn 3: Adaptive Prompt Compression
Nén dữ liệu đầu vào linh hoạt dựa trên sức mạnh phần cứng.

* **CPU-Bound Filter:** Áp dụng thuật toán Heuristic, loại bỏ stopwords, regex khoảng trắng thừa, rút gọn các định dạng JSON/Markdown bị phình to.
* **GPU-Bound (Tùy chọn):** Nếu người dùng deploy Cloak Gate trên máy có GPU, cho phép họ bật cờ (flag) để kích hoạt LLMLingua, nén sâu hơn dựa trên Perplexity.


* Giai đoạn 4: Hybrid Context Worker (Chống ngáo ngữ cảnh)
Quản lý cửa sổ ngữ cảnh (Context Window) thông minh, giữ được mạch truyện dài.

* Thiết lập RabbitMQ làm Message Broker.
* Viết thuật toán **Summary + K-Recent**: Khi hội thoại > 2000 tokens, Worker ngầm gọi Llama-3-8b (miễn phí) để tóm tắt các tin nhắn cũ.
* Lúc gửi lên model chính, Prompt = `[Tóm tắt quá khứ] + [3 đến 5 câu thoại gốc gần nhất] + [Câu hỏi mới]`. Tránh hoàn toàn việc AI bị mất trí nhớ ngắn hạn.


* Giai đoạn 5: Enterprise RAG Plugin (Qdrant & Local Re-ranker)
Xử lý tài liệu chuyên nghiệp, dễ dàng scale up.

* Triển khai container **Qdrant** độc lập thay cho ChromaDB.
* Tích hợp LlamaIndex: Khi User tải file lên, hệ thống dùng FastEmbed (Local) để nhúng vector vào Qdrant.
* Áp dụng mô hình chấm điểm **Local Re-ranker** (như `bge-reranker-base` chạy qua ONNX Runtime) để lọc ra top 3 đoạn văn tinh túy nhất gửi vào Context, triệt tiêu nhiễu dữ liệu.


* Giai đoạn 6: Guardrails, Observability & Docker Packaging
Mặc giáp cho dự án để sẵn sàng Production.

* **Observability:** Xuất metrics (số token tiết kiệm, tỷ lệ cache hit, lỗi 429) chuẩn Prometheus. Cung cấp sẵn một file config Grafana Dashboard tuyệt đẹp.
* **Alerting:** Viết script đẩy cảnh báo qua Telegram/Discord Webhook nếu một nhà cung cấp có tỷ lệ lỗi > 50% trong 5 phút.
* **Docker Compose:** Gom tất cả FastAPI, Redis, Qdrant, RabbitMQ vào một file `docker-compose.yml` tối ưu network và volume.


---
