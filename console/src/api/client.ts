// ---------------------------------------------------------------------------
// Lớp API client gọi Console_Backend (task 15.2).
//
// Nguyên tắc:
// - Client CHỈ phơi bày dữ liệu backend. Không sinh dữ liệu giả, không suy diễn
//   (R10.3). Trạng thái loading/error là trách nhiệm của caller: client chỉ
//   resolve (dữ liệu thật) hoặc throw (ConsoleApiError).
// - Lỗi non-2xx được ném dưới dạng `ConsoleApiError` mang theo đối tượng lỗi
//   định dạng OpenAI (message/type/code) do backend trả về. Backend đã che
//   Provider_Key; client CHỈ pass-through message và KHÔNG bao giờ tự thêm/khôi
//   phục giá trị key (R10.5, R15.4).
// - KHÔNG log toàn bộ request body (có thể chứa Provider_Key khi nhập mới ở
//   Settings). Xem `logSafe()` bên dưới.
//
// ĐỒNG BỘ ĐƯỜNG DẪN: Các path dưới đây phải khớp với route thật của
// Console_Backend định nghĩa ở task 13.1. Chúng được tập trung trong `ENDPOINTS`
// để dễ căn chỉnh khi backend chốt route cuối cùng.
// ---------------------------------------------------------------------------

import type {
  ComparisonRequest,
  ComparisonResult,
  DecisionTrace,
  OpenAIErrorBody,
  ProviderProfile,
  ProviderProfileView,
  SaveResult,
  SavingsParams,
  SavingsSummary,
  StressProgress,
  StressTestConfig,
  StressTestHandle,
  StressTestReport,
} from "./types";

// --- Cấu hình endpoint (giữ đồng bộ với backend task 13.1) ----------------

/**
 * Đường dẫn tương đối tới Console_Backend. Dùng đường dẫn tương đối `/v1/...`
 * để tận dụng proxy `/v1` của Vite (xem `vite.config.ts`) và tránh CORS.
 *
 * CẢNH BÁO ĐỒNG BỘ: các path này là tên tạm rõ ràng; task 13.1 chốt route
 * backend cuối cùng — cập nhật tại đây khi cần, KHÔNG rải rác trong code.
 */
export const ENDPOINTS = {
  /** GET /v1/trace/{request_id} — Decision_Trace theo Request_Id (R2.2). */
  trace: (requestId: string) => `/v1/trace/${encodeURIComponent(requestId)}`,
  /** POST — khởi tạo một Comparison_Run (Playground). */
  comparison: "/v1/console/comparison",
  /** POST — khởi tạo Stress_Test. */
  stress: "/v1/console/stress",
  /** GET {handle} — tiến độ Stress_Test; POST {handle}/cancel — hủy. */
  stressProgress: (handle: string) =>
    `/v1/console/stress/${encodeURIComponent(handle)}`,
  stressCancel: (handle: string) =>
    `/v1/console/stress/${encodeURIComponent(handle)}/cancel`,
  /** GET/POST — Provider_Profile & key. */
  settingsProviders: "/v1/console/settings/providers",
  settingsProviderMasked: (profileId: string) =>
    `/v1/console/settings/providers/${encodeURIComponent(profileId)}`,
  /** GET — tổng hợp tiết kiệm theo cửa sổ thời gian. */
  savings: "/v1/console/savings",
} as const;

// --- Lỗi có kiểu (typed error) --------------------------------------------

/**
 * Lỗi ném ra khi Console_Backend trả về non-2xx. Mang theo đối tượng lỗi định
 * dạng OpenAI đã được backend che bí mật. KHÔNG chứa giá trị Provider_Key.
 */
export class ConsoleApiError extends Error {
  readonly status: number;
  readonly type: string;
  readonly code: string | null;
  readonly param: string | null;

  constructor(status: number, body: OpenAIErrorBody) {
    super(body.message);
    this.name = "ConsoleApiError";
    this.status = status;
    this.type = body.type;
    this.code = body.code ?? null;
    this.param = body.param ?? null;
  }
}

// --- Nguồn Virtual_Key (cấu hình được) ------------------------------------

/**
 * Nguồn cung cấp Virtual_Key cho header Authorization. Cấu hình được để sau này
 * có thể lấy key từ input người dùng, session store, v.v.
 */
export type VirtualKeyProvider = () => string | undefined;

/** Nguồn Virtual_Key mặc định: đọc từ biến môi trường build của Vite. */
const defaultVirtualKeyProvider: VirtualKeyProvider = () =>
  import.meta.env.VITE_CONSOLE_VIRTUAL_KEY;

// --- Cấu hình client ------------------------------------------------------

export interface ConsoleApiClientOptions {
  /**
   * Base URL. Mặc định để trống (đường dẫn tương đối) để dùng proxy `/v1` của
   * Vite. Có thể đặt URL tuyệt đối khi triển khai tách rời backend.
   */
  baseUrl?: string;
  /** Nguồn Virtual_Key cho header Authorization. */
  virtualKeyProvider?: VirtualKeyProvider;
  /** Cho phép inject fetch (test/SSR). Mặc định `globalThis.fetch`. */
  fetchImpl?: typeof fetch;
}

/**
 * Log an toàn: KHÔNG bao giờ ghi request body (có thể chứa key khi nhập mới).
 * Chỉ ghi method + path + status.
 */
function logSafe(method: string, path: string, status?: number): void {
  const suffix = status === undefined ? "" : ` -> ${status}`;
  // eslint-disable-next-line no-console
  console.debug(`[ConsoleApi] ${method} ${path}${suffix}`);
}

/** Chuẩn hóa body lỗi backend về OpenAIErrorBody, không lộ chi tiết nội bộ. */
function normalizeErrorBody(raw: unknown, status: number): OpenAIErrorBody {
  if (
    raw &&
    typeof raw === "object" &&
    "error" in raw &&
    (raw as { error: unknown }).error &&
    typeof (raw as { error: unknown }).error === "object"
  ) {
    const err = (raw as { error: Record<string, unknown> }).error;
    return {
      message:
        typeof err.message === "string"
          ? err.message
          : `Yêu cầu thất bại với mã ${status}.`,
      type: typeof err.type === "string" ? err.type : "api_error",
      code: typeof err.code === "string" ? err.code : null,
      param: typeof err.param === "string" ? err.param : null,
    };
  }
  // Backend luôn dùng định dạng lỗi OpenAI; fallback phòng thủ khi thân lỗi
  // không đúng dạng. KHÔNG chèn nội dung request/body vào đây.
  return {
    message: `Yêu cầu thất bại với mã ${status}.`,
    type: "api_error",
    code: null,
    param: null,
  };
}

export class ConsoleApiClient {
  private readonly baseUrl: string;
  private readonly virtualKeyProvider: VirtualKeyProvider;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ConsoleApiClientOptions = {}) {
    this.baseUrl = options.baseUrl ?? "";
    this.virtualKeyProvider =
      options.virtualKeyProvider ?? defaultVirtualKeyProvider;
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  }

  /**
   * Fetch wrapper cơ bản: gắn Authorization (Virtual_Key), parse JSON, và ném
   * `ConsoleApiError` khi non-2xx. Trả về dữ liệu backend đã parse (kiểu T).
   */
  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (init.body !== undefined && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const virtualKey = this.virtualKeyProvider();
    if (virtualKey) {
      headers.set("Authorization", `Bearer ${virtualKey}`);
    }

    const url = `${this.baseUrl}${path}`;
    logSafe(init.method ?? "GET", path);

    const response = await this.fetchImpl(url, { ...init, headers });

    // Parse JSON nếu có; một số phản hồi (vd 204) có thể rỗng.
    let parsed: unknown = undefined;
    const text = await response.text();
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = undefined;
      }
    }

    logSafe(init.method ?? "GET", path, response.status);

    if (!response.ok) {
      // Pass-through thông điệp lỗi backend (đã che key). KHÔNG log body.
      throw new ConsoleApiError(
        response.status,
        normalizeErrorBody(parsed, response.status),
      );
    }

    return parsed as T;
  }

  private jsonBody(body: unknown): string {
    return JSON.stringify(body);
  }

  // --- Trace (R2, R11) -----------------------------------------------------

  /** GET /v1/trace/{requestId} — trả Decision_Trace thật (404 -> ConsoleApiError). */
  getTrace(requestId: string): Promise<DecisionTrace> {
    return this.request<DecisionTrace>(ENDPOINTS.trace(requestId));
  }

  // --- Comparison / Playground (R5, R12) ----------------------------------

  /** POST — chạy một Comparison_Run và trả kết quả so sánh thật. */
  runComparison(body: ComparisonRequest): Promise<ComparisonResult> {
    return this.request<ComparisonResult>(ENDPOINTS.comparison, {
      method: "POST",
      body: this.jsonBody(body),
    });
  }

  // --- Stress_Test (R7) ----------------------------------------------------

  /** POST — khởi tạo Stress_Test, trả handle để poll tiến độ / hủy. */
  async startStressTest(config: StressTestConfig): Promise<StressProgress> {
    return this.request<StressProgress>(ENDPOINTS.stress, {
      method: "POST",
      body: this.jsonBody(config),
    });
  }

  /** GET — tiến độ hiện tại của một Stress_Test đang chạy (R7.5). */
  getStressProgress(handle: StressTestHandle): Promise<StressProgress> {
    return this.request<StressProgress>(ENDPOINTS.stressProgress(handle));
  }

  /** POST — hủy Stress_Test; backend dừng phát request mới và trả báo cáo (R7.6). */
  cancelStressTest(handle: StressTestHandle): Promise<StressTestReport> {
    return this.request<StressTestReport>(ENDPOINTS.stressCancel(handle), {
      method: "POST",
    });
  }

  // --- Savings_Dashboard (R13) --------------------------------------------

  /** GET — tổng hợp tiết kiệm thật theo cửa sổ thời gian. */
  getSavings(params: SavingsParams = {}): Promise<SavingsSummary> {
    const query = new URLSearchParams();
    if (params.window_start) query.set("window_start", params.window_start);
    if (params.window_end) query.set("window_end", params.window_end);
    const qs = query.toString();
    const path = qs ? `${ENDPOINTS.savings}?${qs}` : ENDPOINTS.savings;
    return this.request<SavingsSummary>(path);
  }

  // --- Settings / Provider_Profile (R8, R9) -------------------------------

  /**
   * POST — lưu một Provider_Profile. Body có thể chứa giá trị key đầy đủ khi
   * người dùng nhập mới (R9.3); vì vậy KHÔNG log body ở bất kỳ đâu.
   */
  saveProviderProfile(profile: ProviderProfile): Promise<SaveResult> {
    return this.request<SaveResult>(ENDPOINTS.settingsProviders, {
      method: "POST",
      body: this.jsonBody(profile),
    });
  }

  /**
   * GET — profile ở dạng che (`••••abcd`). Backend KHÔNG bao giờ trả giá trị
   * key đầy đủ về client (R9.2).
   */
  getProviderProfileMasked(profileId: string): Promise<ProviderProfileView> {
    return this.request<ProviderProfileView>(
      ENDPOINTS.settingsProviderMasked(profileId),
    );
  }
}

/** Instance dùng chung mặc định (đường dẫn tương đối + proxy Vite). */
export const consoleApi = new ConsoleApiClient();
