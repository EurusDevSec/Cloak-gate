import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// ---------------------------------------------------------------------------
// Cấu hình Vite cho Cloak Gate Console.
//
// - Plugin React (JSX + Fast Refresh).
// - Dev/preview server lắng nghe trên 0.0.0.0:5173 để truy cập được từ ngoài
//   container khi chạy `docker compose up` (R10.4).
// - Proxy `/v1` tới Console_Backend để tránh CORS trong lúc phát triển. Base
//   URL của backend đọc từ biến môi trường VITE_CONSOLE_BACKEND_URL (mặc định
//   trỏ tới service api_gateway trong docker-compose). Lớp API client thật sự
//   thuộc task 15.2 — ở đây chỉ khai báo quy ước.
// ---------------------------------------------------------------------------
const backendUrl =
  process.env.VITE_CONSOLE_BACKEND_URL ?? "http://api_gateway:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/v1": {
        target: backendUrl,
        changeOrigin: true,
      },
    },
  },
  preview: {
    host: "0.0.0.0",
    port: 5173,
  },
});
