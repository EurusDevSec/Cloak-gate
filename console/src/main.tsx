import React from "react";
import ReactDOM from "react-dom/client";

// Global styles bắt buộc của AWS Cloudscape Design System (R10.1).
import "@cloudscape-design/global-styles/index.css";

import App from "./App";

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Không tìm thấy phần tử #root để gắn ứng dụng Console.");
}

ReactDOM.createRoot(rootElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
