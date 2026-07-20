import { useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import ContentLayout from "@cloudscape-design/components/content-layout";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import { ConsoleApiError, consoleApi } from "../api/client";
import type { SavingsBySource, SavingsSummary } from "../api/types";

// ---------------------------------------------------------------------------
// Savings_Dashboard (task 16.4, R13/R14).
//
// Trang tổng hợp lượng token/chi phí TIẾT KIỆM THẬT theo cửa sổ thời gian, tách
// theo nguồn (cache hit / nén prompt), luôn kèm chỉ báo Quality_Score, và truy
// vết được về Request_Id nguồn.
//
// NGUYÊN TẮC (R10.3, R13.5, R13.6): Console CHỈ hiển thị dữ liệu backend trả về.
// - Trong lúc chờ: chỉ hiện loading, KHÔNG render số liệu.
// - Khi lỗi (ConsoleApiError): hiện Alert với message backend (đã che key) —
//   KHÔNG hiển thị giá trị nhạy cảm.
// - Khi backend không có dữ liệu thật (by_source rỗng + tổng bằng 0 + không có
//   source_request_ids): hiện EMPTY STATE tường minh, TUYỆT ĐỐI không bịa số.
//
// TIÊU THỤ PHÒNG THỦ: endpoint backend (task 13.1) trả SavingsView có thêm
// `quality_display`, `quality_score` và cờ `applicable` trên từng nguồn. Các
// trường này KHÔNG có trong `SavingsSummary` (api/types.ts) nên ta đọc chúng
// một cách phòng thủ qua kiểu mở rộng, KHÔNG sửa client/types.
// ---------------------------------------------------------------------------

/** Trường mở rộng view-model mà backend có thể trả kèm (đọc phòng thủ). */
interface SavingsSummaryExtra {
  quality_display?: string | null;
  quality_score?: number | null;
}

/** Cờ khả năng áp dụng backend có thể gắn trên từng nguồn (R14.4). */
interface SavingsBySourceExtra {
  applicable?: boolean;
}

/**
 * Xác định chuỗi hiển thị Quality_Score luôn đi kèm giá trị tiết kiệm (R13.3,
 * Requirement 6). Ưu tiên `quality_display` do backend cung cấp; nếu không có,
 * suy ra từ `aggregate_quality_score` (null -> "chưa có điểm chất lượng").
 */
function resolveQualityDisplay(data: SavingsSummary): string {
  const extra = data as SavingsSummary & SavingsSummaryExtra;
  if (
    typeof extra.quality_display === "string" &&
    extra.quality_display.trim() !== ""
  ) {
    return extra.quality_display;
  }
  const score =
    data.aggregate_quality_score ??
    (typeof extra.quality_score === "number" ? extra.quality_score : null);
  if (score === null) {
    return "chưa có điểm chất lượng";
  }
  return score.toFixed(2);
}

/**
 * Coi phản hồi là "không có dữ liệu thật" khi không có nguồn nào, tổng bằng 0
 * VÀ không có Request_Id nguồn — khi đó phải hiện empty state (R13.6).
 */
function isEmptySavings(data: SavingsSummary): boolean {
  const noSources = !data.by_source || data.by_source.length === 0;
  const zeroTotals =
    (data.total_tokens_saved ?? 0) === 0 &&
    (data.total_cost_saved_usd ?? 0) === 0;
  const noIds =
    !data.source_request_ids || data.source_request_ids.length === 0;
  return noSources && zeroTotals && noIds;
}

/** Định dạng token dạng số nguyên có phân tách hàng nghìn. */
function formatTokens(value: number): string {
  return (value ?? 0).toLocaleString("vi-VN");
}

/** Định dạng chi phí USD (giữ nhiều chữ số vì tiết kiệm/1 request thường nhỏ). */
function formatUsd(value: number): string {
  return `$${(value ?? 0).toFixed(4)}`;
}

/**
 * Lý do không áp dụng cho một nguồn: hiển thị khi nguồn KHÔNG tạo ra tiết kiệm
 * (tokens_saved == 0 hoặc backend đánh dấu applicable === false) — R13.4/R14.4.
 * Trả chuỗi rỗng khi nguồn có tiết kiệm hợp lệ.
 */
function reasonFor(row: SavingsBySource): string {
  const extra = row as SavingsBySource & SavingsBySourceExtra;
  const notApplicable = extra.applicable === false || (row.tokens_saved ?? 0) === 0;
  if (!notApplicable) {
    return "";
  }
  return row.not_applicable_reason?.trim() || "Không áp dụng trong cửa sổ này.";
}

export default function SavingsDashboardPage() {
  const [windowStart, setWindowStart] = useState("");
  const [windowEnd, setWindowEnd] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<SavingsSummary | null>(null);
  const [loaded, setLoaded] = useState(false);

  async function loadSavings() {
    setLoading(true);
    setError(null);
    try {
      const result = await consoleApi.getSavings({
        window_start: windowStart.trim() || undefined,
        window_end: windowEnd.trim() || undefined,
      });
      setData(result);
    } catch (err) {
      // KHÔNG lộ giá trị nhạy cảm: chỉ dùng message đã được backend che.
      if (err instanceof ConsoleApiError) {
        setError(err.message);
      } else {
        setError("Không tải được dữ liệu tiết kiệm. Vui lòng thử lại.");
      }
      setData(null);
    } finally {
      setLoading(false);
      setLoaded(true);
    }
  }

  const showEmpty = loaded && !loading && !error && data !== null && isEmptySavings(data);
  const showData = !loading && !error && data !== null && !isEmptySavings(data);

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Tổng hợp token và chi phí TIẾT KIỆM THẬT từ Decision_Trace / Observability_Service theo cửa sổ thời gian."
        >
          Savings Dashboard
        </Header>
      }
    >
      <SpaceBetween size="l">
        {/* Dẫn dắt giá trị: với workload sáng tạo (temperature > 0) nơi cache/nén
            không áp dụng, giá trị đến từ ĐỊNH TUYẾN nhận biết rate-limit + FALLBACK
            (R14.3). */}
        <Alert type="info" header="Giá trị cốt lõi cho workload sáng tạo">
          Với các workload sinh nội dung sáng tạo (temperature &gt; 0), Semantic_Cache
          và Request_Collapser bị bỏ qua theo thiết kế vì kết quả không xác định. Ở
          những trường hợp này, giá trị của Cloak Gate đến từ định tuyến nhận biết
          rate-limit và cơ chế fallback giữa các key/provider — chứ không phải từ
          cache. Các con số dưới đây luôn đi kèm chỉ báo chất lượng để bạn tin vào
          giá trị thật, không bị thổi phồng.
        </Alert>

        <Container
          header={
            <Header variant="h2" description="Cửa sổ thời gian là tùy chọn; để trống để dùng mặc định của backend.">
              Cửa sổ thời gian
            </Header>
          }
        >
          <SpaceBetween size="m">
            <ColumnLayout columns={2}>
              <FormField
                label="Bắt đầu (window_start)"
                description="ISO-8601, ví dụ 2024-01-01T00:00:00Z. Tùy chọn."
              >
                <Input
                  value={windowStart}
                  placeholder="2024-01-01T00:00:00Z"
                  onChange={(event) => setWindowStart(event.detail.value)}
                  disabled={loading}
                />
              </FormField>
              <FormField
                label="Kết thúc (window_end)"
                description="ISO-8601, ví dụ 2024-01-31T23:59:59Z. Tùy chọn."
              >
                <Input
                  value={windowEnd}
                  placeholder="2024-01-31T23:59:59Z"
                  onChange={(event) => setWindowEnd(event.detail.value)}
                  disabled={loading}
                />
              </FormField>
            </ColumnLayout>
            <Button variant="primary" onClick={loadSavings} loading={loading}>
              Tải dữ liệu tiết kiệm
            </Button>
          </SpaceBetween>
        </Container>

        {/* Trong lúc chờ: CHỈ hiện loading, không render số liệu (R10.3). */}
        {loading && (
          <Container>
            <Box textAlign="center" padding="l">
              <SpaceBetween size="s" alignItems="center">
                <Spinner size="large" />
                <Box variant="p" color="text-status-inactive">
                  Đang tải dữ liệu tiết kiệm thật từ backend...
                </Box>
              </SpaceBetween>
            </Box>
          </Container>
        )}

        {/* Lỗi backend: Alert với message đã che key, KHÔNG lộ giá trị nhạy cảm. */}
        {error && !loading && (
          <Alert type="error" header="Không tải được dữ liệu tiết kiệm">
            {error}
          </Alert>
        )}

        {/* Empty state tường minh khi không có dữ liệu thật (R13.6). */}
        {showEmpty && (
          <Container>
            <Box textAlign="center" color="inherit" padding="l">
              <SpaceBetween size="s">
                <Box variant="strong" color="inherit">
                  Chưa có dữ liệu tiết kiệm thật cho cửa sổ này
                </Box>
                <Box variant="p" color="inherit">
                  Không có Decision_Trace hoặc metric Observability_Service nào tạo ra
                  tiết kiệm trong khoảng thời gian được chọn. Dashboard không hiển thị
                  số liệu mô phỏng — hãy thử một cửa sổ thời gian khác hoặc chạy thêm
                  request qua gateway.
                </Box>
              </SpaceBetween>
            </Box>
          </Container>
        )}

        {/* Dữ liệu thật. */}
        {showData && data !== null && (
          <SpaceBetween size="l">
            <Container
              header={
                <Header
                  variant="h2"
                  description={`Cửa sổ: ${data.window_start} → ${data.window_end}`}
                >
                  Tổng quan tiết kiệm
                </Header>
              }
            >
              <ColumnLayout columns={3} variant="text-grid">
                <div>
                  <Box variant="awsui-key-label">Tổng token tiết kiệm</Box>
                  <Box variant="awsui-value-large">
                    {formatTokens(data.total_tokens_saved)}
                  </Box>
                </div>
                <div>
                  <Box variant="awsui-key-label">Tổng chi phí tiết kiệm (ước tính)</Box>
                  <Box variant="awsui-value-large">
                    {formatUsd(data.total_cost_saved_usd)}
                  </Box>
                </div>
                <div>
                  {/* Quality_Score LUÔN đi kèm giá trị tiết kiệm (R13.3, Req 6). */}
                  <Box variant="awsui-key-label">Quality_Score tổng hợp</Box>
                  <Box variant="awsui-value-large">
                    {resolveQualityDisplay(data)}
                  </Box>
                </div>
              </ColumnLayout>
            </Container>

            <Table<SavingsBySource>
              header={
                <Header
                  variant="h2"
                  description="Nguồn không tạo tiết kiệm hiển thị 0 kèm lý do không áp dụng (R13.4/R14.4)."
                >
                  Phân tách theo nguồn
                </Header>
              }
              items={data.by_source}
              trackBy="source"
              variant="container"
              empty={
                <Box textAlign="center" color="inherit" padding="m">
                  Không có nguồn tiết kiệm nào trong cửa sổ này.
                </Box>
              }
              columnDefinitions={[
                {
                  id: "source",
                  header: "Nguồn",
                  cell: (row) => row.source,
                },
                {
                  id: "tokens_saved",
                  header: "Token tiết kiệm",
                  cell: (row) => formatTokens(row.tokens_saved),
                },
                {
                  id: "cost_saved_usd",
                  header: "Chi phí tiết kiệm",
                  cell: (row) => formatUsd(row.cost_saved_usd),
                },
                {
                  id: "reason",
                  header: "Ghi chú / lý do không áp dụng",
                  cell: (row) => {
                    const reason = reasonFor(row);
                    if (!reason) {
                      return (
                        <StatusIndicator type="success">Có tiết kiệm</StatusIndicator>
                      );
                    }
                    return (
                      <StatusIndicator type="info" colorOverride="grey">
                        {reason}
                      </StatusIndicator>
                    );
                  },
                },
              ]}
            />

            {/* Truy vết về trace thật: mỗi giá trị gắn với tập Request_Id nguồn (R14.5). */}
            <Container
              header={
                <Header
                  variant="h2"
                  counter={`(${data.source_request_ids.length})`}
                  description="Mọi giá trị tiết kiệm ở trên truy vết được về các Decision_Trace thật qua Request_Id."
                >
                  Request_Id nguồn
                </Header>
              }
            >
              {data.source_request_ids.length === 0 ? (
                <Box color="text-status-inactive">
                  Không có Request_Id nguồn cho cửa sổ này.
                </Box>
              ) : (
                <ExpandableSection
                  headerText={`Xem ${data.source_request_ids.length} Request_Id nguồn`}
                >
                  <SpaceBetween size="xxs">
                    {data.source_request_ids.map((id) => (
                      <Box key={id} variant="samp">
                        {id}
                      </Box>
                    ))}
                  </SpaceBetween>
                </ExpandableSection>
              )}
            </Container>
          </SpaceBetween>
        )}

        {/* Bổ trợ Grafana, không lặp lại (R10.6). */}
        <Box variant="small" color="text-status-inactive">
          Dashboard này bổ trợ cho Grafana: tập trung vào tiết kiệm theo cửa sổ và
          truy vết theo từng request, thay vì lặp lại các biểu đồ tổng hợp thời gian
          thực của Grafana.
        </Box>
      </SpaceBetween>
    </ContentLayout>
  );
}
