import { useCallback, useMemo, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import ContentLayout from "@cloudscape-design/components/content-layout";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Textarea from "@cloudscape-design/components/textarea";

import { ConsoleApiError, consoleApi } from "../api/client";
import type {
  ComparisonRequest,
  ComparisonResult,
  ModeMetrics,
} from "../api/types";

// ---------------------------------------------------------------------------
// Trang Playground (task 16.2) — gửi một prompt, chạy một Comparison_Run và
// hiển thị câu trả lời Baseline vs Optimized cạnh nhau kèm metric so sánh,
// Quality_Score và số token tiết kiệm (R12.1–R12.5).
//
// Nguyên tắc glassbox (R10.3): trang KHÔNG tự sinh dữ liệu hiển thị. Trong khi
// chờ backend chỉ hiện loading; khi lỗi hiện thông điệp backend (đã che key).
// ---------------------------------------------------------------------------

/**
 * Sentinel dùng chung với backend khi không có Quality_Score (R6/R12.5). Phải
 * khớp chuỗi backend dùng để đảm bảo trải nghiệm nhất quán.
 */
const NO_QUALITY_SCORE = "chưa có điểm chất lượng";

/**
 * Chuẩn hóa chỉ báo chất lượng: khi `quality_score` là null hiển thị sentinel
 * "chưa có điểm chất lượng"; ngược lại hiển thị giá trị số. KHÔNG bao giờ trả
 * chuỗi rỗng để tránh ẩn con số tiết kiệm mà thiếu chỉ báo (R6).
 */
function formatQualityIndicator(qualityScore: number | null): string {
  if (qualityScore === null || Number.isNaN(qualityScore)) {
    return NO_QUALITY_SCORE;
  }
  return qualityScore.toFixed(3);
}

/** Định dạng số an toàn cho hiển thị (không suy diễn khi thiếu). */
function formatNumber(value: number | undefined, digits = 2): string {
  if (value === undefined || value === null || Number.isNaN(value)) {
    return "—";
  }
  return Number.isInteger(value) ? String(value) : value.toFixed(digits);
}

/** Các khóa delta đã biết theo R12.3, kèm nhãn tiếng Việt hiển thị. */
const DELTA_LABELS: Array<{ key: string; label: string; digits?: number }> = [
  { key: "latency_p50_ms", label: "Δ độ trễ p50 (ms)", digits: 1 },
  { key: "latency_p95_ms", label: "Δ độ trễ p95 (ms)", digits: 1 },
  { key: "prompt_tokens", label: "Δ token prompt", digits: 0 },
  { key: "estimated_cost_usd", label: "Δ chi phí (USD)", digits: 6 },
  { key: "provider_calls", label: "Δ số lần gọi Provider", digits: 0 },
  { key: "error_429_count", label: "Δ số lỗi 429", digits: 0 },
];

/** Hiển thị một cặp nhãn/giá trị đơn giản. */
function MetricLine({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      <Box>{value}</Box>
    </div>
  );
}

/** Bảng metric cho một chế độ (Baseline hoặc Optimized). */
function ModeMetricsView({ metrics }: { metrics: ModeMetrics }) {
  return (
    <ColumnLayout columns={2} variant="text-grid">
      <MetricLine
        label="Độ trễ p50 (ms)"
        value={formatNumber(metrics.latency_p50_ms, 1)}
      />
      <MetricLine
        label="Độ trễ p95 (ms)"
        value={formatNumber(metrics.latency_p95_ms, 1)}
      />
      <MetricLine
        label="Token prompt"
        value={formatNumber(metrics.prompt_tokens, 0)}
      />
      <MetricLine
        label="Chi phí ước tính (USD)"
        value={formatNumber(metrics.estimated_cost_usd, 6)}
      />
      <MetricLine
        label="Số lần gọi Provider"
        value={formatNumber(metrics.provider_calls, 0)}
      />
      <MetricLine
        label="Tỷ lệ thành công (%)"
        value={formatNumber(metrics.success_rate_pct, 1)}
      />
      <MetricLine
        label="Số lỗi 429"
        value={formatNumber(metrics.error_429_count, 0)}
      />
    </ColumnLayout>
  );
}

/**
 * Một cột chế độ: hiển thị câu trả lời hoặc lý do thất bại (R12.4). Khi chế độ
 * thất bại vẫn render cột này (với lý do) để cột còn lại tiếp tục hiển thị.
 */
function ModeColumn({
  title,
  metrics,
  answer,
}: {
  title: string;
  metrics: ModeMetrics;
  answer: string | null | undefined;
}) {
  return (
    <Container
      header={
        <Header
          variant="h3"
          actions={
            metrics.failed ? (
              <StatusIndicator type="error">Thất bại</StatusIndicator>
            ) : (
              <StatusIndicator type="success">Hoàn tất</StatusIndicator>
            )
          }
        >
          {title}
        </Header>
      }
    >
      <SpaceBetween size="m">
        {metrics.failed ? (
          <Alert type="warning" header="Chế độ này thất bại">
            {metrics.failure_reason ?? "Không có lý do thất bại từ backend."}
          </Alert>
        ) : (
          <Box variant="p">
            {answer != null && answer !== ""
              ? answer
              : "Backend không trả về câu trả lời cho chế độ này."}
          </Box>
        )}
        <ModeMetricsView metrics={metrics} />
      </SpaceBetween>
    </Container>
  );
}

/** Khối kết quả so sánh (answers, delta, quality, token tiết kiệm). */
function ComparisonResultView({ result }: { result: ComparisonResult }) {
  const qualityText = formatQualityIndicator(result.quality_score);

  // Token tiết kiệm = giảm token prompt của optimized so với baseline. delta là
  // (optimized - baseline); giá trị âm nghĩa là tiết kiệm. Hiển thị đúng con số
  // backend cung cấp, KÈM chỉ báo chất lượng (R12.5, R6). Không ẩn con số.
  const promptTokenDelta = result.delta?.prompt_tokens;
  const tokensSaved =
    promptTokenDelta === undefined ? undefined : -promptTokenDelta;

  return (
    <SpaceBetween size="l">
      {/* Câu trả lời cạnh nhau (R12.2, R12.4). */}
      <ColumnLayout columns={2}>
        <ModeColumn
          title="Baseline"
          metrics={result.baseline}
          answer={result.baseline_answer}
        />
        <ModeColumn
          title="Optimized"
          metrics={result.optimized}
          answer={result.optimized_answer}
        />
      </ColumnLayout>

      {/* Token tiết kiệm KÈM chỉ báo chất lượng (R12.5, R6). */}
      <Container header={<Header variant="h3">Token tiết kiệm & chất lượng</Header>}>
        <ColumnLayout columns={2} variant="text-grid">
          <MetricLine
            label="Token tiết kiệm (optimized so với baseline)"
            value={formatNumber(tokensSaved, 0)}
          />
          <div>
            <Box variant="awsui-key-label">Chỉ báo chất lượng (Quality_Score)</Box>
            <Box>
              {result.quality_score === null ? (
                <Badge color="grey">{qualityText}</Badge>
              ) : (
                <Badge color="green">{qualityText}</Badge>
              )}
            </Box>
          </div>
        </ColumnLayout>
      </Container>

      {/* Metric so sánh (delta) — R12.3. */}
      <Container header={<Header variant="h3">Metric so sánh (delta)</Header>}>
        <ColumnLayout columns={3} variant="text-grid">
          {DELTA_LABELS.map(({ key, label, digits }) => (
            <MetricLine
              key={key}
              label={label}
              value={formatNumber(result.delta?.[key], digits ?? 2)}
            />
          ))}
        </ColumnLayout>
      </Container>

      {/* Request_Id nguồn để truy vết về Decision_Trace thật (R14.5). */}
      {((result.baseline_request_ids?.length ?? 0) > 0 ||
        (result.optimized_request_ids?.length ?? 0) > 0) && (
        <Container
          header={<Header variant="h3">Request_Id nguồn (truy vết trace)</Header>}
        >
          <ColumnLayout columns={2} variant="text-grid">
            <MetricLine
              label="Baseline Request_Id"
              value={
                result.baseline_request_ids?.join(", ") ?? "—"
              }
            />
            <MetricLine
              label="Optimized Request_Id"
              value={
                result.optimized_request_ids?.join(", ") ?? "—"
              }
            />
          </ColumnLayout>
        </Container>
      )}
    </SpaceBetween>
  );
}

/**
 * Trang Playground. Component được task 16.1 import theo đúng đường dẫn
 * `./pages/PlaygroundPage` và default export tên `PlaygroundPage`.
 */
export default function PlaygroundPage() {
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("gemini-pro");
  const [temperature, setTemperature] = useState("");
  const [iterations, setIterations] = useState("1");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ComparisonResult | null>(null);

  const canRun = useMemo(
    () => prompt.trim().length > 0 && model.trim().length > 0 && !loading,
    [prompt, model, loading],
  );

  const runComparison = useCallback(async () => {
    // Dựng ComparisonRequest từ input. Chỉ thêm temperature khi người dùng nhập
    // một số hợp lệ; iterations mặc định 1 khi để trống/không hợp lệ.
    const requestBody: Record<string, unknown> = {
      model: model.trim(),
      messages: [{ role: "user", content: prompt }],
    };
    const temperatureValue = Number.parseFloat(temperature);
    if (temperature.trim() !== "" && !Number.isNaN(temperatureValue)) {
      requestBody.temperature = temperatureValue;
    }

    const iterationsValue = Number.parseInt(iterations, 10);
    const body: ComparisonRequest = {
      request_body: requestBody,
      iterations:
        !Number.isNaN(iterationsValue) && iterationsValue > 0
          ? iterationsValue
          : 1,
    };

    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const comparison = await consoleApi.runComparison(body);
      setResult(comparison);
    } catch (err) {
      // Chỉ pass-through thông điệp backend (đã che key). KHÔNG hiện giá trị key.
      if (err instanceof ConsoleApiError) {
        setError(err.message);
      } else {
        setError(
          err instanceof Error
            ? err.message
            : "Đã xảy ra lỗi không xác định khi chạy Comparison_Run.",
        );
      }
    } finally {
      setLoading(false);
    }
  }, [model, prompt, temperature, iterations]);

  return (
    <ContentLayout header={<Header variant="h1">Playground</Header>}>
      <SpaceBetween size="l">
        <Container header={<Header variant="h2">Chạy so sánh</Header>}>
          <SpaceBetween size="m">
            <FormField
              label="Prompt"
              description="Nội dung gửi cho cả Baseline_Mode và Optimized_Mode."
            >
              <Textarea
                value={prompt}
                onChange={({ detail }) => setPrompt(detail.value)}
                placeholder="Nhập prompt của bạn..."
                rows={5}
              />
            </FormField>

            <ColumnLayout columns={3}>
              <FormField label="Model">
                <Input
                  value={model}
                  onChange={({ detail }) => setModel(detail.value)}
                  placeholder="gemini-pro"
                />
              </FormField>
              <FormField
                label="Temperature (tùy chọn)"
                description="Để trống để dùng mặc định của Provider."
              >
                <Input
                  type="number"
                  value={temperature}
                  onChange={({ detail }) => setTemperature(detail.value)}
                  placeholder="vd 0.7"
                />
              </FormField>
              <FormField
                label="Số lần lặp (iterations)"
                description="Số lần chạy mỗi chế độ (mặc định 1)."
              >
                <Input
                  type="number"
                  value={iterations}
                  onChange={({ detail }) => setIterations(detail.value)}
                  placeholder="1"
                />
              </FormField>
            </ColumnLayout>

            <Button
              variant="primary"
              onClick={() => void runComparison()}
              disabled={!canRun}
              loading={loading}
            >
              Chạy so sánh
            </Button>
          </SpaceBetween>
        </Container>

        {/* Trong khi chờ backend: chỉ hiện loading, không dựng dữ liệu (R10.3). */}
        {loading && (
          <Container>
            <Box textAlign="center" padding="l">
              <SpaceBetween size="s">
                <Spinner size="large" />
                <Box variant="p">Đang chạy Comparison_Run...</Box>
              </SpaceBetween>
            </Box>
          </Container>
        )}

        {/* Lỗi backend (đã che key) — không bao giờ hiện giá trị key. */}
        {error !== null && !loading && (
          <Alert type="error" header="Không thể chạy Comparison_Run">
            {error}
          </Alert>
        )}

        {/* Kết quả thật từ backend. */}
        {result !== null && !loading && (
          <ComparisonResultView result={result} />
        )}
      </SpaceBetween>
    </ContentLayout>
  );
}
