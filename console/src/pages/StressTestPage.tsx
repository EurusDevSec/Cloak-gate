import { useEffect, useRef, useState } from "react";
import ContentLayout from "@cloudscape-design/components/content-layout";
import Header from "@cloudscape-design/components/header";
import Container from "@cloudscape-design/components/container";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Textarea from "@cloudscape-design/components/textarea";
import Button from "@cloudscape-design/components/button";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import Alert from "@cloudscape-design/components/alert";
import Spinner from "@cloudscape-design/components/spinner";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Box from "@cloudscape-design/components/box";
import StatusIndicator from "@cloudscape-design/components/status-indicator";

import { consoleApi, ConsoleApiError } from "../api/client";
import type {
  StressModeSummary,
  StressProgress,
  StressTestConfig,
  StressTestReport,
} from "../api/types";

// ---------------------------------------------------------------------------
// Stress_Test page (task 16.3).
//
// Cấu hình N / duplicate_ratio / concurrency + prompt/model để dựng
// request_body. Bấm Start -> gọi startStressTest, sau đó POLL getStressProgress
// mỗi 1000ms để cập nhật ProgressBar completed/N (R7.5). Bấm Cancel -> gọi
// cancelStressTest, hiển thị báo cáo và dừng poll (R7.6).
//
// Nguyên tắc dữ liệu: CHỈ hiển thị dữ liệu thật từ backend (R10.3); lỗi hiển
// thị qua Alert với message backend (đã che key) — không lộ giá trị key (R10.5).
//
// LƯU Ý ĐỒNG BỘ: endpoint start của backend (task 13.1) trả payload có
// `handle_id`, trong khi `StressProgress` (types.ts) dùng `handle`. Trang này
// đọc handle phòng thủ: `progress.handle ?? (progress as any).handle_id`. KHÔNG
// sửa client/types trong task này.
// ---------------------------------------------------------------------------

const POLL_INTERVAL_MS = 1000;

/** Đọc handle id phòng thủ (client: `handle`, backend task 13.1: `handle_id`). */
function readHandleId(progress: StressProgress): string | undefined {
  return progress.handle ?? (progress as unknown as { handle_id?: string }).handle_id;
}

/** Một Stress_Test được coi là kết thúc khi bị hủy hoặc đã có báo cáo cuối. */
function isProgressDone(progress: StressProgress): boolean {
  if (progress.cancelled) return true;
  if (progress.report) return true;
  const done = (progress as unknown as { done?: boolean }).done;
  if (done === true) return true;
  return progress.total > 0 && progress.completed >= progress.total;
}

/** Chuẩn hóa message lỗi để hiển thị (không lộ giá trị key — R10.5). */
function toErrorMessage(err: unknown): string {
  if (err instanceof ConsoleApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Đã xảy ra lỗi không xác định.";
}

/** Parse số nguyên dương từ chuỗi input; trả null nếu không hợp lệ. */
function parsePositiveInt(raw: string): number | null {
  const value = Number(raw);
  if (!Number.isFinite(value)) return null;
  if (!Number.isInteger(value)) return null;
  if (value <= 0) return null;
  return value;
}

/** Parse duplicate_ratio trong [0, 1]; trả null nếu không hợp lệ. */
function parseRatio(raw: string): number | null {
  const value = Number(raw);
  if (!Number.isFinite(value)) return null;
  if (value < 0 || value > 1) return null;
  return value;
}

function formatMs(ms: number): string {
  return `${ms.toLocaleString("vi-VN")} ms`;
}

function formatCost(usd: number): string {
  return `$${usd.toFixed(4)}`;
}

function formatQuality(score: number | null): string {
  if (score === null || score === undefined) {
    return "chưa có điểm chất lượng";
  }
  return score.toFixed(3);
}

/** Hiển thị số liệu tổng hợp của một chế độ (baseline hoặc optimized). */
function ModeSummaryView({ summary }: { summary: StressModeSummary }) {
  return (
    <SpaceBetween size="s">
      <div>
        <Box variant="awsui-key-label">Tỷ lệ thành công</Box>
        <div>{summary.success_rate_pct.toFixed(1)}%</div>
      </div>
      <div>
        <Box variant="awsui-key-label">Số lỗi 429</Box>
        <div>{summary.error_429_count.toLocaleString("vi-VN")}</div>
      </div>
      <div>
        <Box variant="awsui-key-label">Thời gian hoàn tất</Box>
        <div>{formatMs(summary.completion_time_ms)}</div>
      </div>
      <div>
        <Box variant="awsui-key-label">Token tiết kiệm</Box>
        <div>{summary.tokens_saved.toLocaleString("vi-VN")}</div>
      </div>
      <div>
        <Box variant="awsui-key-label">Chi phí ước tính</Box>
        <div>{formatCost(summary.estimated_cost_usd)}</div>
      </div>
      <div>
        <Box variant="awsui-key-label">Quality_Score</Box>
        {summary.quality_score === null || summary.quality_score === undefined ? (
          <StatusIndicator type="info">
            {formatQuality(summary.quality_score)}
          </StatusIndicator>
        ) : (
          <div>{formatQuality(summary.quality_score)}</div>
        )}
      </div>
    </SpaceBetween>
  );
}

/**
 * So sánh hai chế độ cạnh nhau. Token tiết kiệm được hiển thị cùng chỉ báo
 * chất lượng trong mỗi cột (Requirement 6).
 */
function ReportView({ report }: { report: StressTestReport }) {
  return (
    <Container
      header={
        <Header
          variant="h2"
          description={`Đã hoàn tất ${report.completed.toLocaleString(
            "vi-VN",
          )}/${report.total.toLocaleString("vi-VN")} request${
            report.cancelled ? " (đã hủy)" : ""
          }`}
        >
          Kết quả Stress_Test
        </Header>
      }
    >
      <ColumnLayout columns={2} variant="text-grid">
        <div>
          <Box variant="h3">Baseline</Box>
          <ModeSummaryView summary={report.baseline} />
        </div>
        <div>
          <Box variant="h3">Optimized</Box>
          <ModeSummaryView summary={report.optimized} />
        </div>
      </ColumnLayout>
    </Container>
  );
}

export default function StressTestPage() {
  // --- Cấu hình đầu vào ---------------------------------------------------
  const [nText, setNText] = useState("50");
  const [ratioText, setRatioText] = useState("0.3");
  const [concurrencyText, setConcurrencyText] = useState("10");
  const [model, setModel] = useState("gpt-4o-mini");
  const [prompt, setPrompt] = useState("");

  // --- Trạng thái chạy ----------------------------------------------------
  const [handle, setHandle] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [progress, setProgress] = useState<StressProgress | null>(null);
  const [report, setReport] = useState<StressTestReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Giữ handle mới nhất cho callback polling (tránh stale closure).
  const handleRef = useRef<string | null>(null);
  handleRef.current = handle;

  // --- Vòng lặp polling tiến độ (R7.5) ------------------------------------
  useEffect(() => {
    if (!running || !handle) {
      return;
    }
    let stopped = false;
    const intervalId = setInterval(() => {
      const currentHandle = handleRef.current;
      if (!currentHandle) return;
      consoleApi
        .getStressProgress(currentHandle)
        .then((next) => {
          if (stopped) return;
          setProgress(next);
          if (isProgressDone(next)) {
            if (next.report) {
              setReport(next.report);
            }
            setRunning(false);
          }
        })
        .catch((err) => {
          if (stopped) return;
          setError(toErrorMessage(err));
          setRunning(false);
        });
    }, POLL_INTERVAL_MS);

    // Dọn dẹp interval khi unmount hoặc khi dừng chạy.
    return () => {
      stopped = true;
      clearInterval(intervalId);
    };
  }, [running, handle]);

  // --- Xác thực cấu hình --------------------------------------------------
  const n = parsePositiveInt(nText);
  const duplicateRatio = parseRatio(ratioText);
  const concurrency = parsePositiveInt(concurrencyText);
  const promptTrimmed = prompt.trim();
  const configValid =
    n !== null &&
    duplicateRatio !== null &&
    concurrency !== null &&
    model.trim().length > 0 &&
    promptTrimmed.length > 0;

  async function handleStart() {
    if (!configValid || n === null || duplicateRatio === null || concurrency === null) {
      return;
    }
    setError(null);
    setReport(null);
    setProgress(null);
    setStarting(true);

    const config: StressTestConfig = {
      request_body: {
        model: model.trim(),
        messages: [{ role: "user", content: promptTrimmed }],
      },
      n,
      duplicate_ratio: duplicateRatio,
      concurrency,
    };

    try {
      const initial = await consoleApi.startStressTest(config);
      setProgress(initial);
      const id = readHandleId(initial);
      if (!id) {
        // Backend không trả handle -> không thể poll; hiển thị lỗi rõ ràng.
        setError("Không nhận được handle từ backend để theo dõi tiến độ.");
        return;
      }
      setHandle(id);
      if (initial.report) {
        setReport(initial.report);
      }
      if (isProgressDone(initial)) {
        setRunning(false);
      } else {
        setRunning(true);
      }
    } catch (err) {
      setError(toErrorMessage(err));
    } finally {
      setStarting(false);
    }
  }

  async function handleCancel() {
    const id = handleRef.current;
    if (!id) return;
    setCancelling(true);
    try {
      const finalReport = await consoleApi.cancelStressTest(id);
      setReport(finalReport);
      setRunning(false);
    } catch (err) {
      setError(toErrorMessage(err));
    } finally {
      setCancelling(false);
    }
  }

  const showInitialLoading = starting && !progress;

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Cấu hình và chạy Stress_Test; theo dõi tiến độ và so sánh baseline vs optimized."
        >
          Stress Test
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" header="Lỗi" dismissible onDismiss={() => setError(null)}>
            {error}
          </Alert>
        )}

        <Container header={<Header variant="h2">Cấu hình</Header>}>
          <Form
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button
                  variant="primary"
                  onClick={handleStart}
                  loading={starting}
                  disabled={!configValid || running || starting}
                >
                  Start
                </Button>
                <Button
                  onClick={handleCancel}
                  loading={cancelling}
                  disabled={!running || cancelling}
                >
                  Cancel
                </Button>
              </SpaceBetween>
            }
          >
            <SpaceBetween size="l">
              <FormField
                label="N (tổng số request)"
                description="Số nguyên dương."
                errorText={
                  nText.length > 0 && n === null
                    ? "Nhập một số nguyên dương."
                    : undefined
                }
              >
                <Input
                  type="number"
                  value={nText}
                  onChange={(e) => setNText(e.detail.value)}
                  disabled={running}
                />
              </FormField>

              <FormField
                label="duplicate_ratio"
                description="Tỷ lệ trùng lặp trong khoảng 0..1."
                errorText={
                  ratioText.length > 0 && duplicateRatio === null
                    ? "Nhập một số trong khoảng 0 đến 1."
                    : undefined
                }
              >
                <Input
                  type="number"
                  value={ratioText}
                  onChange={(e) => setRatioText(e.detail.value)}
                  disabled={running}
                />
              </FormField>

              <FormField
                label="concurrency"
                description="Mức đồng thời (số nguyên dương)."
                errorText={
                  concurrencyText.length > 0 && concurrency === null
                    ? "Nhập một số nguyên dương."
                    : undefined
                }
              >
                <Input
                  type="number"
                  value={concurrencyText}
                  onChange={(e) => setConcurrencyText(e.detail.value)}
                  disabled={running}
                />
              </FormField>

              <FormField label="Model">
                <Input
                  value={model}
                  onChange={(e) => setModel(e.detail.value)}
                  disabled={running}
                />
              </FormField>

              <FormField
                label="Prompt"
                description="Nội dung message người dùng để dựng request_body."
              >
                <Textarea
                  value={prompt}
                  onChange={(e) => setPrompt(e.detail.value)}
                  disabled={running}
                  rows={4}
                />
              </FormField>
            </SpaceBetween>
          </Form>
        </Container>

        {showInitialLoading && (
          <Container>
            <Box textAlign="center" padding="l">
              <SpaceBetween size="s" alignItems="center">
                <Spinner size="large" />
                <Box variant="p">Đang khởi tạo Stress_Test…</Box>
              </SpaceBetween>
            </Box>
          </Container>
        )}

        {progress && (
          <Container header={<Header variant="h2">Tiến độ</Header>}>
            <ProgressBar
              value={
                progress.total > 0
                  ? Math.round((progress.completed / progress.total) * 100)
                  : 0
              }
              additionalInfo={`${progress.completed.toLocaleString(
                "vi-VN",
              )}/${progress.total.toLocaleString("vi-VN")} request`}
              description={
                progress.cancelled
                  ? "Đã hủy"
                  : running
                    ? "Đang chạy…"
                    : "Đã hoàn tất"
              }
              label="Hoàn tất / N"
              status={running ? "in-progress" : "success"}
            />
          </Container>
        )}

        {report && <ReportView report={report} />}
      </SpaceBetween>
    </ContentLayout>
  );
}
