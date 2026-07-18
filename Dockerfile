# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Dockerfile cho API_Gateway của Cloak Gate (R14).
#
# Đóng gói ứng dụng FastAPI (entrypoint ``app.gateway:app``) trên nền Python
# 3.11 slim. Ứng dụng chạy bằng uvicorn và lắng nghe trên cổng được cấu hình
# qua biến môi trường ``APP_PORT`` (mặc định 8000) — đây là "cổng được cấu
# hình" mà API_Gateway sẵn sàng nhận request (R14.2).
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

# Thiết lập môi trường Python ổn định trong container:
# - không ghi file .pyc, log không bị đệm để dễ theo dõi khi chạy container.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_PORT=8000

# Cài các gói hệ thống cần cho healthcheck (curl) và biên dịch một số phụ thuộc.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Cài dependencies trước (tận dụng cache layer) rồi mới copy mã nguồn.
COPY requirements.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

# Copy mã nguồn ứng dụng.
COPY app ./app

# Tạo user không đặc quyền để chạy tiến trình (an toàn hơn root).
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

# Cổng lắng nghe mặc định (tài liệu hóa; giá trị thực do APP_PORT quyết định).
EXPOSE 8000

# Healthcheck ở cấp container: gọi endpoint /health của API_Gateway (R14.6).
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://localhost:${APP_PORT}/health" || exit 1

# Chạy bằng shell form để ${APP_PORT} được nội suy tại runtime.
CMD uvicorn app.gateway:app --host 0.0.0.0 --port ${APP_PORT}
