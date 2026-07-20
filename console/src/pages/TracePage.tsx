import { useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import ContentLayout from "@cloudscape-design/components/content-layout";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import type { StatusIndicatorProps } from "@cloudscape-design/components/status-indicator";

import { consoleApi, ConsoleApiError } from "../api/client";
import type {
  DecisionTrace,
  StageMetrics,
  StageName,
  StageRecord,
} from "../api/types";

// ---------------------------------------------------------------------------
// Trace page (task 16.1, R11 + R14.3).
//
// Người dùng nhập một Request_Id -> gọi `GET /v1/trace/{id}` qua ConsoleApiClient
// -> vẽ các stage theo ĐÚNG thứ tự pipeline chuẩn, phân biệt trực quan
// applied vs skipped, luôn hiển thị `reason` (kể cả khi trạng thái mâu thuẫn -
// R11.3), và hiển thị số liệu ĐÚNG BẰNG giá trị lưu trong trace (R11.4, R11.5).
//
// Nguyên tắc trung thực (R10.3, R14.3): Console CHỈ hiển thị dữ liệu backend
// trả về. Không suy diễn, không tính thêm metric, không sinh dữ liệu giả trong
// lúc loading. Skipped kèm lý do liên quan `temperature` chỉ hiển thị reason
// đã lưu, không bịa thêm.
// ---------------------------------------------------------------------------

/**
 * Thứ tự xử lý chuẩn (canonical) của pipeline. Các stage trong trace được vẽ
 * theo đúng thứ tự này (R11.1). Stage không có mặt trong trace sẽ bị bỏ qua.
 */
const STAGE_ORDER: StageName[] = [
  "request_collapser",
  "semantic_cache",
  "rag_plugin",
  "context_worker",
  "prompt_compressor",
  "router",
];

/** Nhãn hiển thị thân thiện cho từng stage. */
const STAGE_LABELS: Record<StageName, string> = {
  request_collapser: "Request Collapser",
  semantic_cache: "Semantic Cache",
  rag_plugin: "RAG Plugin",
  context_worker: "Context Worker",
  prompt_compressor: "Prompt Compressor",
  router: "Router",
};

/**
 * Sắp xếp các StageRecord của trace theo thứ tự pipeline chuẩn. Chỉ giữ các
 * stage thực sự có trong trace; giữ nguyên các stage backend có thể bổ sung
 * (không nằm trong STAGE_ORDER) ở cuối theo thứ tự backend gửi.
 */
function orderStages(stages: StageRecord[]): StageRecord[] {
  const byName = new Map<string, StageRecord[]>();
  for (const record of stages) {
    const bucket = byName.get(record.stage);
    if (bucket) {
      bucket.push(record);
    } else {
      byName.set(record.stage, [record]);
    }
  }

  const ordered: StageRecord[] = [];
  for (const name of STAGE_ORDER) {
    const bucket = byName.get(name);
    if (bucket) {
      ordered.push(...bucket);
      byName.delete(name);
    }
  }
  // Bất kỳ stage nào backend gửi mà không nằm trong danh sách chuẩn -> giữ lại
  // ở cuối, không loại bỏ (không bao giờ ẩn dữ liệu backend).
  for (const bucket of byName.values()) {
    ordered.push(...bucket);
  }
  return ordered;
}

/**
 * Ánh xạ status của stage sang biểu diễn trực quan applied vs skipped (R11.2).
 * Không suy diễn: chỉ phân loại dựa trên chuỗi status backend trả về.
 */
function statusVisual(status: string): {
  indicator: StatusIndicatorProps.Type;
  applied: boolean | null;
} {
  const normalized = status.toLowerCase();
  if (normalized === "applied" || normalized === "hit") {
    return { indicator: "success", applied: true };
  }
  if (normalized === "skipped" || normalized === "miss") {
    return { indicator: "stopped", applied: false };
  }
  // Trạng thái khác/không rõ: hiển thị trung tính, không kết luận applied.
  return { indicator: "info", applied: null };
}

/** Định dạng một giá trị metric để hiển thị đúng như backend trả về. */
function formatMetricValue(value: unknown): string {
  if (value === null) {
    return "null";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number" || typeof value === "string") {
    return String(value);
  }
  // object/array backend có thể bổ sung -> hiển thị JSON nguyên trạng.
  return JSON.stringify(value);
}

/**
 * Hiển thị các metric ĐÚNG BẰNG giá trị lưu trong trace (R11.4). Chỉ liệt kê
 * đúng các khóa có mặt trong `metrics`; KHÔNG thêm khóa hay tính toán (R11.5).
 */
function StageMetricsView({ metrics }: { metrics: StageMetrics }) {
  const entries = Object.entries(metrics);
  if (entries.length === 0) {
    return (
      <Box color="text-status-inactive" fontSize="body-s">
        Không có số liệu cho giai đoạn này.
      </Box>
    );
  }
  return (
    <ColumnLayout columns={2} variant="text-grid">
      {entries.map(([key, value]) => (
        <div key={key}>
          <Box variant="awsui-key-label">{key}</Box>
          <Box>{formatMetricValue(value)}</Box>
        </div>
      ))}
    </ColumnLayout>
  );
}

/** Một thẻ hiển thị đầy đủ thông tin của một stage. */
function StageCard({ record }: { record: StageRecord }) {
  const label = STAGE_LABELS[record.stage as StageName] ?? record.stage;
  const visual = statusVisual(record.status);
  const appliedBadge =
    visual.applied === true
      ? { color: "green" as const, text: "Đã áp dụng" }
      : visual.applied === false
        ? { color: "grey" as const, text: "Bỏ qua" }
        : null;

  return (
    <Container
      header={
        <Header
          variant="h3"
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              {appliedBadge && (
                <Badge color={appliedBadge.color}>{appliedBadge.text}</Badge>
              )}
              <StatusIndicator type={visual.indicator}>
                {record.status}
              </StatusIndicator>
            </SpaceBetween>
          }
        >
          {label}
        </Header>
      }
    >
      <SpaceBetween size="m">
        {/* R11.3: luôn hiển thị reason nếu có, kể cả khi trạng thái mâu thuẫn. */}
        {record.reason != null && record.reason !== "" && (
          <div>
            <Box variant="awsui-key-label">Lý do</Box>
            <Box>{record.reason}</Box>
          </div>
        )}
        <StageMetricsView metrics={record.metrics} />
      </SpaceBetween>
    </Container>
  );
}

/** Tóm tắt trace: provider_calls, estimated_cost_usd, latency_ms. */
function TraceSummaryView({ trace }: { trace: DecisionTrace }) {
  return (
    <Container header={<Header variant="h2">Tóm tắt</Header>}>
      <ColumnLayout columns={3} variant="text-grid">
        <div>
          <Box variant="awsui-key-label">Request Id</Box>
          <Box>{trace.request_id}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">Tenant Id</Box>
          <Box>{trace.tenant_id}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">Mode</Box>
          <Box>{trace.mode}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">provider_calls</Box>
          <Box>{trace.summary.provider_calls}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">estimated_cost_usd</Box>
          <Box>{trace.summary.estimated_cost_usd}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">latency_ms</Box>
          <Box>{trace.summary.latency_ms}</Box>
        </div>
      </ColumnLayout>
    </Container>
  );
}

export default function TracePage() {
  const [requestId, setRequestId] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [trace, setTrace] = useState<DecisionTrace | null>(null);

  const trimmedId = requestId.trim();

  async function loadTrace() {
    if (!trimmedId || loading) {
      return;
    }
    setLoading(true);
    setError(null);
    // Không giữ dữ liệu cũ khi đang tải bản mới để tránh hiển thị lẫn lộn.
    setTrace(null);
    try {
      const result = await consoleApi.getTrace(trimmedId);
      setTrace(result);
    } catch (err) {
      // Chỉ pass-through thông điệp lỗi backend (đã che key). KHÔNG lộ chi tiết
      // nội bộ, KHÔNG hiển thị giá trị key.
      if (err instanceof ConsoleApiError) {
        setError(err.message);
      } else {
        setError("Không thể tải trace. Vui lòng thử lại.");
      }
    } finally {
      setLoading(false);
    }
  }

  const orderedStages = trace ? orderStages(trace.stages) : [];

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Chọn một Request Id để xem Decision Trace thật của pipeline."
        >
          Trace
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Container>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void loadTrace();
            }}
          >
            <Form
              actions={
                <Button
                  variant="primary"
                  formAction="submit"
                  loading={loading}
                  disabled={!trimmedId}
                >
                  Tải trace
                </Button>
              }
            >
              <FormField
                label="Request Id"
                description="Nhập Request Id của yêu cầu cần xem trace."
              >
                <Input
                  value={requestId}
                  placeholder="vd: req_01H..."
                  onChange={(event) => setRequestId(event.detail.value)}
                  disabled={loading}
                />
              </FormField>
            </Form>
          </form>
        </Container>

        {/* Trạng thái loading: chỉ hiển thị spinner, KHÔNG vẽ dữ liệu giả (R10.3). */}
        {loading && (
          <Container>
            <Box textAlign="center" padding="l">
              <SpaceBetween size="s" alignItems="center">
                <Spinner size="large" />
                <Box color="text-status-inactive">Đang tải trace…</Box>
              </SpaceBetween>
            </Box>
          </Container>
        )}

        {/* Lỗi backend: hiển thị đúng thông điệp lỗi (không bao giờ có key). */}
        {!loading && error && (
          <Alert type="error" header="Không thể tải trace">
            {error}
          </Alert>
        )}

        {!loading && !error && trace && (
          <SpaceBetween size="l">
            <TraceSummaryView trace={trace} />
            <Header
              variant="h2"
              description="Các giai đoạn hiển thị theo đúng thứ tự xử lý của pipeline."
            >
              Các giai đoạn pipeline
            </Header>
            {orderedStages.length === 0 ? (
              <Box color="text-status-inactive">
                Trace không chứa giai đoạn nào.
              </Box>
            ) : (
              orderedStages.map((record, index) => (
                <StageCard key={`${record.stage}-${index}`} record={record} />
              ))
            )}
          </SpaceBetween>
        )}
      </SpaceBetween>
    </ContentLayout>
  );
}
