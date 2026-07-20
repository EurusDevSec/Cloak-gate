# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Dockerfile cho Console (frontend React + TypeScript + Cloudscape) của Cloak
# Gate (R10.1, R10.4).
#
# Build đa tầng:
#   1) builder  — cài dependencies và build sản phẩm tĩnh (Vite -> /app/dist).
#   2) runtime  — image node gọn, phục vụ sản phẩm build qua `vite preview`.
#
# Console lắng nghe trên 0.0.0.0:5173 để `docker compose up` truy cập được và
# kết nối tới Console_Backend (service api_gateway) qua proxy `/v1`.
# ---------------------------------------------------------------------------

# --- Tầng build -----------------------------------------------------------
FROM node:20-alpine AS builder

WORKDIR /app

# Cài dependencies trước (tận dụng cache layer) rồi mới copy mã nguồn.
COPY package.json ./
# Dùng `npm install` vì scaffold chưa cam kết package-lock.json.
RUN npm install

# Copy phần còn lại của mã nguồn và build.
COPY . .
RUN npm run build

# --- Tầng runtime ---------------------------------------------------------
FROM node:20-alpine AS runtime

ENV NODE_ENV=production

WORKDIR /app

# Chỉ mang theo những thứ cần để phục vụ sản phẩm build qua `vite preview`.
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/dist ./dist
COPY --from=builder /app/package.json ./package.json
COPY --from=builder /app/vite.config.ts ./vite.config.ts

# Chạy bằng user không đặc quyền (an toàn hơn root).
USER node

# Cổng dev/preview của Console.
EXPOSE 5173

# Phục vụ sản phẩm build tĩnh; host 0.0.0.0 để truy cập từ ngoài container.
CMD ["npm", "run", "preview"]
