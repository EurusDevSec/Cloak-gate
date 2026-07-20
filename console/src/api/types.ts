// ---------------------------------------------------------------------------
// Các interface TypeScript phản chiếu (mirror) data model của Console_Backend.
//
// Nguồn tham chiếu: `.kiro/specs/cloak-gate-console/design.md` (phần Data
// Models). Các model này chỉ mô tả HÌNH DẠNG dữ liệu do backend trả về —
// Console KHÔNG tự sinh dữ liệu, chỉ hiển thị đúng những gì backend gửi (R10.3).
//
// LƯU Ý ĐỒNG BỘ: Cấu trúc phải khớp với dataclass phía backend (task 1.1) và
// endpoint (task 13.1). Nếu backend đổi schema, cập nhật ở đây cho khớp.
// ---------------------------------------------------------------------------

// --- Decision_Trace (R1, R2, R3) ------------------------------------------

/** Các stage trong pipeline, theo đúng thứ tự xử lý. */
export type StageName =
  | "request_collapser"
  | "semantic_cache"
  | "rag_plugin"
  | "context_worker"
  | "prompt_compressor"
  | "router";

/**
 * Trạng thái một stage. Backend dùng chuỗi tự do gồm các giá trị phổ biến
 * "applied" | "skipped" | "hit" | "miss"; giữ kiểu string để không loại bỏ
 * các trạng thái backend có thể bổ sung, đồng thời gợi ý các giá trị đã biết.
 */
export type StageStatus = "applied" | "skipped" | "hit" | "miss" | (string & {});

/**
 * Số liệu thật của một stage. Backend trả một object tự do; các trường dưới
 * đây là những khóa đã biết (xem bảng metrics trong design). Console chỉ đọc,
 * không suy diễn giá trị thiếu.
 */
export interface StageMetrics {
  // semantic_cache
  similarity?: number;
  threshold?: number;
  tokens_saved?: number; // >= 0
  // rag_plugin
  chunks_retrieved?: number; // >= 0
  // context_worker
  summarized?: boolean;
  tokens_trimmed?: number; // >= 0
  // prompt_compressor
  tokens_before?: number;
  tokens_after?: number;
  ratio?: number; // (0.0, 1.0], 0.0 khi nén thất bại
  fell_back?: boolean;
  // router
  key_id?: string; // CHỈ định danh key, KHÔNG bao giờ là giá trị key
  reason?: string;
  fallback_attempts?: number; // >= 0
  // cho phép các khóa khác backend bổ sung
  [extra: string]: unknown;
}

export interface StageRecord {
  stage: StageName;
  status: StageStatus;
  /** Lý do khi stage bị bỏ qua (skipped). */
  reason?: string | null;
  metrics: StageMetrics;
}

export interface TraceSummary {
  provider_calls: number; // >= 0
  estimated_cost_usd: number; // >= 0.0
  latency_ms: number; // >= 0.0
}

export type TraceMode = "baseline" | "optimized";

export interface DecisionTrace {
  request_id: string;
  tenant_id: string;
  mode: TraceMode;
  /** ISO-8601 timestamp do backend serialize. */
  created_at: string;
  stages: StageRecord[];
  summary: TraceSummary;
}

// --- Comparison_Run (R5, R12) ---------------------------------------------

export interface ModeMetrics {
  latency_p50_ms: number; // >= 0.0
  latency_p95_ms: number; // >= 0.0
  prompt_tokens: number; // >= 0
  estimated_cost_usd: number; // >= 0.0
  provider_calls: number; // >= 0
  success_rate_pct: number; // [0.0, 100.0]
  error_429_count: number; // >= 0
  failed: boolean;
  failure_reason?: string | null;
}

export interface ComparisonResult {
  baseline: ModeMetrics;
  optimized: ModeMetrics;
  /** optimized - baseline theo từng metric. */
  delta: Record<string, number>;
  /** [0.0, 1.0]; null nếu một chế độ thất bại (R5.6). */
  quality_score: number | null;
  /**
   * Câu trả lời của từng chế độ (Playground hiển thị cạnh nhau). Optional vì
   * một số endpoint so sánh có thể chỉ trả metric.
   */
  baseline_answer?: string | null;
  optimized_answer?: string | null;
  /** Request_Id của các lần chạy nguồn, để truy vết về trace thật (R14.5). */
  baseline_request_ids?: string[];
  optimized_request_ids?: string[];
}

/** Body khởi tạo một Comparison_Run. */
export interface ComparisonRequest {
  /** Body request tương thích OpenAI (messages, model, temperature, ...). */
  request_body: Record<string, unknown>;
  /** Số lần lặp mỗi chế độ (số nguyên dương, mặc định 1). */
  iterations?: number;
  /** Thời gian chờ mỗi chế độ tính bằng giây (mặc định 60). */
  timeout_s?: number;
}

// --- Stress_Test (R7) ------------------------------------------------------

export interface StressModeSummary {
  success_rate_pct: number; // [0.0, 100.0]
  error_429_count: number; // >= 0
  completion_time_ms: number; // >= 0.0
  tokens_saved: number; // >= 0
  estimated_cost_usd: number; // >= 0.0
  quality_score: number | null; // [0.0, 1.0], null nếu không tính được
}

export interface StressTestReport {
  baseline: StressModeSummary;
  optimized: StressModeSummary;
  completed: number; // số request đã hoàn tất
  total: number; // N
  cancelled: boolean;
}

/** Tiến độ Stress_Test cập nhật theo thời gian (R7.5). */
export interface StressProgress {
  /** Định danh phiên chạy để poll tiến độ / hủy. */
  handle: string;
  completed: number;
  total: number;
  cancelled: boolean;
  /** Có báo cáo cuối cùng khi đã hoàn tất/hủy. */
  report?: StressTestReport | null;
}

/** Tham số cấu hình Stress_Test. */
export interface StressTestConfig {
  request_body: Record<string, unknown>;
  /** Tổng số request N (số nguyên dương). */
  n: number;
  /** Tỷ lệ trùng lặp trong [0.0, 1.0]. */
  duplicate_ratio: number;
  /** Mức đồng thời (số nguyên dương). */
  concurrency: number;
}

/** Định danh phiên Stress_Test (dùng để poll tiến độ / hủy). */
export type StressTestHandle = string;

// --- Settings / Provider_Profile (R8, R9) ---------------------------------

export interface ProviderKeyEntry {
  key_id: string;
  quota: number; // hạn mức mỗi key, >= 0
  fallback_order: number; // thứ tự fallback trong profile
  /**
   * Giá trị key đầy đủ — CHỈ dùng khi người dùng NHẬP MỚI để gửi lên backend
   * lưu (R9.3). KHÔNG bao giờ có mặt trong dữ liệu backend trả về.
   */
  value?: string;
}

export interface ProviderProfile {
  profile_id: string;
  provider_type: string; // gemini | deepseek | qwen | glm | ...
  base_url: string; // OpenAI-compatible (backend không validate định dạng - R8.6)
  keys: ProviderKeyEntry[];
}

/** Key ở dạng che, không bao giờ chứa giá trị đầy đủ (R9.2). */
export interface MaskedKeyView {
  key_id: string;
  masked_value: string; // dạng "••••abcd", tối đa 4 ký tự cuối
}

export interface ProviderProfileView {
  profile_id: string;
  provider_type: string;
  base_url: string;
  keys: MaskedKeyView[]; // KHÔNG bao giờ chứa giá trị key đầy đủ
}

/** Kết quả lưu một Provider_Profile. */
export interface SaveResult {
  profile_id: string;
  saved: boolean;
}

// --- Savings_Dashboard (R13) ----------------------------------------------

export type SavingsSource = "cache hit" | "nén prompt";

export interface SavingsBySource {
  source: SavingsSource;
  tokens_saved: number; // >= 0 (0 kèm reason khi không áp dụng)
  cost_saved_usd: number; // >= 0.0
  not_applicable_reason?: string | null;
}

export interface SavingsSummary {
  /** ISO-8601 timestamps. */
  window_start: string;
  window_end: string;
  by_source: SavingsBySource[];
  total_tokens_saved: number;
  total_cost_saved_usd: number;
  aggregate_quality_score: number | null;
  /** Truy vết về trace thật (R14.5). */
  source_request_ids: string[];
}

/** Tham số truy vấn Savings theo cửa sổ thời gian. */
export interface SavingsParams {
  /** ISO-8601 timestamp bắt đầu cửa sổ. */
  window_start?: string;
  /** ISO-8601 timestamp kết thúc cửa sổ. */
  window_end?: string;
}

// --- Error (định dạng lỗi OpenAI, R15.4) ----------------------------------

/**
 * Đối tượng lỗi định dạng OpenAI do Console_Backend trả về (qua Error_Mapper).
 * KHÔNG bao giờ chứa giá trị Provider_Key — backend đã che sẵn.
 */
export interface OpenAIErrorBody {
  message: string;
  type: string;
  code?: string | null;
  param?: string | null;
}

export interface OpenAIErrorResponse {
  error: OpenAIErrorBody;
}
