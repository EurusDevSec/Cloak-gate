import { useCallback, useMemo, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Autosuggest from "@cloudscape-design/components/autosuggest";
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
import Table from "@cloudscape-design/components/table";

import { ConsoleApiError, consoleApi } from "../api/client";
import type {
  MaskedKeyView,
  ProviderKeyEntry,
  ProviderProfile,
  ProviderProfileView,
} from "../api/types";

// ---------------------------------------------------------------------------
// Settings page (task 16.5) — quản lý Provider_Profile và Provider_Key.
//
// Nguyên tắc bảo mật (R9):
// - Khi NHẬP MỚI, giá trị key đầy đủ ĐƯỢC PHÉP hiển thị trong lúc gõ (R9.3).
// - Sau khi LƯU thành công, trang CHỈ hiển thị bản đã che `••••abcd` lấy từ
//   backend (R9.2) và xóa mọi giá trị key đầy đủ khỏi state.
// - Lỗi hiển thị qua Alert với thông điệp backend đã che key; KHÔNG bao giờ
//   echo lại giá trị key người dùng nhập vào UI lỗi (R10.5, R8.5).
//
// Trang này CHỈ hiển thị dữ liệu backend trả về; không tự sinh dữ liệu (R10.3).
// ---------------------------------------------------------------------------

/** Các loại Provider tương thích OpenAI hỗ trợ sẵn (R8.2); vẫn cho nhập tự do. */
const PROVIDER_TYPE_SUGGESTIONS = [
  { value: "gemini" },
  { value: "deepseek" },
  { value: "qwen" },
  { value: "glm" },
];

/** State cho một dòng key trong form nhập (gồm giá trị đầy đủ khi nhập mới). */
interface KeyDraft {
  key_id: string;
  quota: string; // giữ dạng chuỗi cho Input; parse khi submit
  fallback_order: string; // giữ dạng chuỗi cho Input; parse khi submit
  value: string; // giá trị key đầy đủ (chỉ tồn tại trước khi lưu)
}

function emptyKeyDraft(): KeyDraft {
  return { key_id: "", quota: "0", fallback_order: "0", value: "" };
}

/**
 * Type guard phòng thủ: backend (task 13.1) có thể trả về ProviderProfileView
 * đã che ngay khi lưu thành công. Nhận biết bằng sự hiện diện của mảng `keys`
 * mà mỗi phần tử có `masked_value`.
 */
function isMaskedView(value: unknown): value is ProviderProfileView {
  if (!value || typeof value !== "object") return false;
  const keys = (value as { keys?: unknown }).keys;
  if (!Array.isArray(keys)) return false;
  return keys.every(
    (k) =>
      k &&
      typeof k === "object" &&
      typeof (k as { masked_value?: unknown }).masked_value === "string",
  );
}

export default function SettingsPage() {
  // --- State form nhập/sửa profile ----------------------------------------
  const [profileId, setProfileId] = useState("");
  const [providerType, setProviderType] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [keys, setKeys] = useState<KeyDraft[]>([emptyKeyDraft()]);

  // --- State kết quả/hiển thị ----------------------------------------------
  const [saving, setSaving] = useState(false);
  const [loadingProfile, setLoadingProfile] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [maskedProfile, setMaskedProfile] = useState<ProviderProfileView | null>(
    null,
  );

  // --- State "Load profile" ------------------------------------------------
  const [loadProfileId, setLoadProfileId] = useState("");

  const canSave = useMemo(
    () => profileId.trim() !== "" && !saving,
    [profileId, saving],
  );

  // --- Thao tác trên danh sách key ----------------------------------------
  const updateKey = useCallback(
    (index: number, patch: Partial<KeyDraft>) => {
      setKeys((prev) =>
        prev.map((k, i) => (i === index ? { ...k, ...patch } : k)),
      );
    },
    [],
  );

  const addKey = useCallback(() => {
    setKeys((prev) => [...prev, emptyKeyDraft()]);
  }, []);

  const removeKey = useCallback((index: number) => {
    setKeys((prev) => prev.filter((_, i) => i !== index));
  }, []);

  /** Xóa mọi giá trị key đầy đủ khỏi state sau khi đã lưu (R9.2). */
  const clearKeyValues = useCallback(() => {
    setKeys([emptyKeyDraft()]);
  }, []);

  // --- Lưu Provider_Profile ------------------------------------------------
  const handleSave = useCallback(async () => {
    setErrorMessage(null);
    setSuccessMessage(null);
    setSaving(true);

    // Dựng danh sách key entry (KHÔNG kèm giá trị đầy đủ ở đây) và bản đồ
    // key_values (key_id -> giá trị đầy đủ) theo hợp đồng backend (task 13.1).
    const keyEntries: ProviderKeyEntry[] = keys.map((k) => ({
      key_id: k.key_id,
      quota: Number.parseInt(k.quota, 10) || 0,
      fallback_order: Number.parseInt(k.fallback_order, 10) || 0,
      // Đính kèm value trên entry để tương thích cả trường hợp backend đọc từ
      // đây; đồng thời gửi key_values bên dưới cho hợp đồng chính thức.
      value: k.value,
    }));

    const keyValues: Record<string, string> = {};
    for (const k of keys) {
      if (k.key_id) {
        keyValues[k.key_id] = k.value;
      }
    }

    const profile: ProviderProfile = {
      profile_id: profileId.trim(),
      provider_type: providerType.trim(),
      base_url: baseUrl.trim(),
      keys: keyEntries,
    };

    try {
      // Hợp đồng backend (task 13.1) mong đợi body kèm `key_values` (map
      // key_id -> giá trị đầy đủ) NGOÀI danh sách keys. Client được kiểu hóa
      // theo ProviderProfile nên đính `key_values` và ép kiểu tại điểm gọi
      // (không sửa client/types).
      const result = await consoleApi.saveProviderProfile({
        ...profile,
        key_values: keyValues,
      } as unknown as ProviderProfile);

      // Tiêu thụ phản hồi phòng thủ: nếu backend trả về ProviderProfileView đã
      // che thì dùng luôn; ngược lại (SaveResult) thì fetch bản che.
      if (isMaskedView(result)) {
        setMaskedProfile(result);
      } else {
        const masked = await consoleApi.getProviderProfileMasked(
          profile.profile_id,
        );
        setMaskedProfile(masked);
      }

      setSuccessMessage(
        `Đã lưu Provider_Profile "${profile.profile_id}". Key chỉ hiển thị dạng đã che.`,
      );
      // R9.2: sau khi lưu, xóa giá trị key đầy đủ khỏi state trình duyệt.
      clearKeyValues();
    } catch (err) {
      // R10.5/R8.5: chỉ hiển thị thông điệp backend (đã che key). KHÔNG echo
      // bất kỳ giá trị key nào người dùng đã nhập.
      if (err instanceof ConsoleApiError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Lưu Provider_Profile thất bại. Vui lòng thử lại.");
      }
      setMaskedProfile(null);
    } finally {
      setSaving(false);
    }
  }, [baseUrl, clearKeyValues, keys, profileId, providerType]);

  // --- Tải một profile đã lưu (dạng che) ----------------------------------
  const handleLoadProfile = useCallback(async () => {
    const id = loadProfileId.trim();
    if (id === "") return;
    setErrorMessage(null);
    setSuccessMessage(null);
    setLoadingProfile(true);
    try {
      const masked = await consoleApi.getProviderProfileMasked(id);
      setMaskedProfile(masked);
    } catch (err) {
      if (err instanceof ConsoleApiError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Tải Provider_Profile thất bại. Vui lòng thử lại.");
      }
      setMaskedProfile(null);
    } finally {
      setLoadingProfile(false);
    }
  }, [loadProfileId]);

  return (
    <ContentLayout header={<Header variant="h1">Settings</Header>}>
      <SpaceBetween size="l">
        {errorMessage && (
          <Alert type="error" header="Lỗi" dismissible onDismiss={() => setErrorMessage(null)}>
            {/* Thông điệp do backend cung cấp, đã che Provider_Key (R10.5). */}
            {errorMessage}
          </Alert>
        )}
        {successMessage && (
          <Alert
            type="success"
            dismissible
            onDismiss={() => setSuccessMessage(null)}
          >
            {successMessage}
          </Alert>
        )}

        {/* --- Form tạo/cập nhật Provider_Profile ------------------------- */}
        <Container
          header={
            <Header
              variant="h2"
              description="Khai báo Provider tương thích OpenAI và các Provider_Key."
            >
              Provider_Profile
            </Header>
          }
        >
          <Form
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button
                  variant="primary"
                  onClick={handleSave}
                  disabled={!canSave}
                  loading={saving}
                >
                  Lưu profile
                </Button>
              </SpaceBetween>
            }
          >
            <SpaceBetween size="l">
              <ColumnLayout columns={2}>
                <FormField
                  label="Profile ID"
                  description="Định danh Provider_Profile (bắt buộc)."
                >
                  <Input
                    value={profileId}
                    onChange={(e) => setProfileId(e.detail.value)}
                    placeholder="vd: gemini-free-pool"
                  />
                </FormField>

                <FormField
                  label="Provider type"
                  description="Chọn gợi ý hoặc nhập tự do (gemini/deepseek/qwen/glm...)."
                >
                  <Autosuggest
                    value={providerType}
                    onChange={(e) => setProviderType(e.detail.value)}
                    options={PROVIDER_TYPE_SUGGESTIONS}
                    enteredTextLabel={(v) => `Dùng: "${v}"`}
                    placeholder="gemini"
                  />
                </FormField>
              </ColumnLayout>

              <FormField
                label="Base URL"
                description="Endpoint tương thích OpenAI (không validate định dạng)."
              >
                <Input
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.detail.value)}
                  placeholder="https://generativelanguage.googleapis.com/v1beta/openai"
                />
              </FormField>

              {/* --- Danh sách key nhập mới ------------------------------- */}
              <FormField
                label="Provider keys"
                description="Giá trị key hiển thị đầy đủ trong lúc nhập; sau khi lưu chỉ còn bản đã che."
              >
                <SpaceBetween size="m">
                  {keys.map((k, index) => (
                    <Container key={index}>
                      <SpaceBetween size="s">
                        <ColumnLayout columns={3}>
                          <FormField label="Key ID">
                            <Input
                              value={k.key_id}
                              onChange={(e) =>
                                updateKey(index, { key_id: e.detail.value })
                              }
                              placeholder="vd: key-1"
                            />
                          </FormField>
                          <FormField label="Quota">
                            <Input
                              type="number"
                              value={k.quota}
                              onChange={(e) =>
                                updateKey(index, { quota: e.detail.value })
                              }
                            />
                          </FormField>
                          <FormField label="Fallback order">
                            <Input
                              type="number"
                              value={k.fallback_order}
                              onChange={(e) =>
                                updateKey(index, {
                                  fallback_order: e.detail.value,
                                })
                              }
                            />
                          </FormField>
                        </ColumnLayout>
                        <FormField
                          label="Key value"
                          description="Dán API key đầy đủ. Chỉ tồn tại trong trình duyệt cho tới khi lưu (R9.3)."
                        >
                          <Input
                            value={k.value}
                            onChange={(e) =>
                              updateKey(index, { value: e.detail.value })
                            }
                            placeholder="Dán giá trị key đầy đủ"
                          />
                        </FormField>
                        <Box textAlign="right">
                          <Button
                            variant="link"
                            onClick={() => removeKey(index)}
                            disabled={keys.length <= 1}
                          >
                            Xóa key
                          </Button>
                        </Box>
                      </SpaceBetween>
                    </Container>
                  ))}
                  <Button iconName="add-plus" onClick={addKey}>
                    Thêm key
                  </Button>
                </SpaceBetween>
              </FormField>
            </SpaceBetween>
          </Form>
        </Container>

        {/* --- Tải profile đã lưu (dạng che) ------------------------------ */}
        <Container
          header={
            <Header
              variant="h2"
              description="Tải một Provider_Profile đã lưu và xem key ở dạng đã che."
            >
              Load profile
            </Header>
          }
        >
          <SpaceBetween size="m">
            <ColumnLayout columns={2}>
              <FormField label="Profile ID">
                <Input
                  value={loadProfileId}
                  onChange={(e) => setLoadProfileId(e.detail.value)}
                  placeholder="vd: gemini-free-pool"
                />
              </FormField>
              <Box padding={{ top: "l" }}>
                <Button
                  onClick={handleLoadProfile}
                  loading={loadingProfile}
                  disabled={loadProfileId.trim() === "" || loadingProfile}
                >
                  Tải profile
                </Button>
              </Box>
            </ColumnLayout>
          </SpaceBetween>
        </Container>

        {/* --- Hiển thị profile đã che ------------------------------------ */}
        {(saving || loadingProfile) && !maskedProfile ? (
          <Container>
            <Box textAlign="center" padding="l">
              <Spinner size="large" />
            </Box>
          </Container>
        ) : maskedProfile ? (
          <Container
            header={
              <Header
                variant="h2"
                description="Key luôn hiển thị dạng che — không bao giờ lộ giá trị đầy đủ (R9.2)."
              >
                Profile đã lưu (đã che)
              </Header>
            }
          >
            <SpaceBetween size="m">
              <ColumnLayout columns={3} variant="text-grid">
                <div>
                  <Box variant="awsui-key-label">Profile ID</Box>
                  <div>{maskedProfile.profile_id}</div>
                </div>
                <div>
                  <Box variant="awsui-key-label">Provider type</Box>
                  <div>{maskedProfile.provider_type}</div>
                </div>
                <div>
                  <Box variant="awsui-key-label">Base URL</Box>
                  <div>{maskedProfile.base_url}</div>
                </div>
              </ColumnLayout>
              <Table<MaskedKeyView>
                columnDefinitions={[
                  {
                    id: "key_id",
                    header: "Key ID",
                    cell: (item) => item.key_id,
                  },
                  {
                    id: "masked_value",
                    header: "Giá trị (đã che)",
                    cell: (item) => item.masked_value,
                  },
                ]}
                items={maskedProfile.keys}
                variant="embedded"
                empty={<Box textAlign="center">Không có key.</Box>}
              />
            </SpaceBetween>
          </Container>
        ) : null}
      </SpaceBetween>
    </ContentLayout>
  );
}
