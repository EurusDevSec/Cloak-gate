/// <reference types="vite/client" />

// ---------------------------------------------------------------------------
// Khai báo kiểu cho biến môi trường build của Vite (import.meta.env).
// Chỉ khai báo các biến VITE_* mà Console sử dụng.
// ---------------------------------------------------------------------------

interface ImportMetaEnv {
  /** Base URL của Console_Backend (dùng bởi vite.config.ts cho proxy `/v1`). */
  readonly VITE_CONSOLE_BACKEND_URL?: string;
  /** Virtual_Key gắn vào header Authorization khi gọi Console_Backend. */
  readonly VITE_CONSOLE_VIRTUAL_KEY?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
