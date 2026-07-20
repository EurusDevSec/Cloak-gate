# Cloak Gate Console

Ứng dụng web (React + TypeScript + Vite + [AWS Cloudscape Design System](https://cloudscape.design/))
biến middleware Cloak Gate từ "hộp đen" thành "hộp kính": trực quan hóa
Decision_Trace, Playground so sánh Baseline vs Optimized, Stress Test, Savings
Dashboard và Settings.

> Task 15.1 mới chỉ **scaffold** khung ứng dụng và tích hợp docker compose. Lớp
> API client (15.2) và các trang (16.x) sẽ được bổ sung sau.

## Cấu trúc

```
console/
├── index.html            # HTML gốc + module script -> /src/main.tsx
├── package.json          # scripts (dev/build/preview) + dependencies
├── vite.config.ts        # plugin React, host 0.0.0.0:5173, proxy /v1 -> backend
├── tsconfig.json         # cấu hình TypeScript cho mã nguồn ứng dụng
├── tsconfig.node.json    # cấu hình TypeScript cho file cấu hình build
├── Dockerfile            # build đa tầng (node build -> vite preview)
├── .dockerignore
├── .gitignore
├── .env.example          # tài liệu hóa biến môi trường
└── src/
    ├── main.tsx          # React root + import global styles Cloudscape
    └── App.tsx           # AppLayout shell + điều hướng 5 trang (placeholder)
```

## Biến môi trường

| Biến | Mô tả | Mặc định |
| --- | --- | --- |
| `VITE_CONSOLE_BACKEND_URL` | Base URL của Console_Backend (các endpoint `/v1/*`). Dùng bởi proxy dev-server và lớp API client (task 15.2). | `http://api_gateway:8000` (tên service trong docker compose) |

Khi chạy dev cục bộ ngoài docker, đặt `VITE_CONSOLE_BACKEND_URL=http://localhost:8000`.

## Chạy cục bộ (khi đã cài Node)

```bash
cd console
npm install       # cài dependencies
npm run dev       # dev server tại http://localhost:5173
npm run build     # kiểm tra type + build sản phẩm tĩnh vào dist/
npm run preview   # phục vụ sản phẩm build tại http://localhost:5173
```

## Chạy cùng ngăn xếp (docker compose)

Từ thư mục gốc dự án:

```bash
docker compose up
```

Service `console` sẽ build từ `./console`, phơi cổng `5173`, khởi động sau
`api_gateway` và trỏ `VITE_CONSOLE_BACKEND_URL` tới Console_Backend.

## Lưu ý bảo mật

Dev-server / preview-server của Console **không có xác thực ở tầng dev-server**.
Việc kiểm soát truy cập được thực thi ở tầng API của Console_Backend qua
`Virtual_Key`. Khi phơi cổng `5173` ra mạng, hãy cân nhắc đặt sau một reverse
proxy có xác thực nếu triển khai ngoài môi trường self-hosted một người dùng.
