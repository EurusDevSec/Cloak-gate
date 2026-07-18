"""Health_Service (R13.5, R14.6).

Cung cấp logic đánh giá trạng thái "sẵn sàng"/"không sẵn sàng" của hệ thống dựa
trên khả năng kết nối của các phụ thuộc bắt buộc. Bám sát:

- R13.5: ``GET /health`` trả về **trong vòng 2 giây** trạng thái "sẵn sàng" nếu
  TẤT CẢ phụ thuộc bắt buộc (API_Gateway, Redis, Vector_DB, message broker) đang
  kết nối được; ngược lại trả về "không sẵn sàng" kèm danh sách phụ thuộc bị lỗi.
- R14.6: khi có phụ thuộc bắt buộc không healthy, ``GET /health`` báo trạng thái
  không sẵn sàng kèm chỉ báo dịch vụ nào bị lỗi.

Thiết kế phụ thuộc:
- Mỗi phụ thuộc được kiểm tra bằng một **probe** bất đồng bộ được TIÊM
  (injectable) và MOCKABLE: một ``Callable[[], Awaitable[bool]]`` trả về ``True``
  nếu kết nối được, ``False`` hoặc **ném exception** nếu không. Điều này giúp test
  không cần Redis/Qdrant/broker thật.
- Mỗi probe bị giới hạn bởi một timeout NGẮN (mặc định 1s) để tổng thời gian kiểm
  tra không vượt quá ngân sách 2 giây; các probe được chạy ĐỒNG THỜI
  (``asyncio.gather``). Toàn bộ quá trình còn được bao bởi một timeout tổng
  (mặc định 2s) như một lớp bảo vệ thứ hai (R13.5).
- Probe bị timeout, trả ``False`` hoặc ném lỗi đều được coi là phụ thuộc LỖI và
  đưa vào danh sách phụ thuộc bị lỗi (fail-safe: nghi ngờ thì báo không sẵn sàng).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Mapping

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hằng số & kiểu
# ---------------------------------------------------------------------------

# Tên các phụ thuộc bắt buộc theo R13.5/R14.6.
DEP_API_GATEWAY = "API_Gateway"
DEP_REDIS = "Redis"
DEP_VECTOR_DB = "Vector_DB"
DEP_MESSAGE_BROKER = "message broker"

REQUIRED_DEPENDENCIES = (
    DEP_API_GATEWAY,
    DEP_REDIS,
    DEP_VECTOR_DB,
    DEP_MESSAGE_BROKER,
)

# Nhãn trạng thái (song ngữ để rõ ràng cho cả client và log).
STATUS_READY = "sẵn sàng"
STATUS_NOT_READY = "không sẵn sàng"

# Timeout mặc định cho từng probe (giây) — đủ ngắn để tổng < 2s (R13.5).
DEFAULT_PROBE_TIMEOUT_SECONDS = 1.0

# Timeout tổng cho toàn bộ health check (giây) — trần cứng theo R13.5.
DEFAULT_OVERALL_TIMEOUT_SECONDS = 2.0

# Một probe là một async callable không tham số trả về True nếu kết nối được.
DependencyProbe = Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class HealthReport:
    """Kết quả đánh giá sức khỏe hệ thống.

    - ``ready``: True khi tất cả phụ thuộc bắt buộc kết nối được (R13.5).
    - ``status``: nhãn trạng thái ("sẵn sàng"/"không sẵn sàng").
    - ``failed_dependencies``: danh sách phụ thuộc bị lỗi (rỗng nếu sẵn sàng).
    - ``dependencies``: bản đồ tên phụ thuộc -> healthy (bool) đầy đủ để chẩn đoán.
    """

    ready: bool
    status: str
    failed_dependencies: list[str] = field(default_factory=list)
    dependencies: dict[str, bool] = field(default_factory=dict)

    @property
    def http_status(self) -> int:
        """Mã HTTP tương ứng: 200 khi sẵn sàng, 503 khi không sẵn sàng (R14.6)."""
        return 200 if self.ready else 503

    def to_dict(self) -> dict:
        """Chuyển thành payload JSON cho endpoint ``GET /health``."""
        return {
            "status": self.status,
            "ready": self.ready,
            "dependencies": self.dependencies,
            "failed_dependencies": self.failed_dependencies,
        }


# ---------------------------------------------------------------------------
# Health_Service
# ---------------------------------------------------------------------------


class HealthService:
    """Đánh giá trạng thái sẵn sàng dựa trên các probe phụ thuộc được tiêm.

    ``probes`` ánh xạ tên phụ thuộc -> async probe. Nếu không cung cấp probe cho
    một phụ thuộc bắt buộc, mặc định coi API_Gateway là healthy (tiến trình đang
    chạy nên tự nó sẵn sàng) và các phụ thuộc còn lại là LỖI (fail-safe: không
    thể xác nhận kết nối thì không thể coi là sẵn sàng — R13.5/R14.6).
    """

    def __init__(
        self,
        probes: Mapping[str, DependencyProbe] | None = None,
        *,
        probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
        overall_timeout_s: float = DEFAULT_OVERALL_TIMEOUT_SECONDS,
    ) -> None:
        self._probes: dict[str, DependencyProbe] = dict(probes or {})
        self._probe_timeout_s = probe_timeout_s
        self._overall_timeout_s = overall_timeout_s

    def register_probe(self, dependency: str, probe: DependencyProbe) -> None:
        """Đăng ký/ghi đè probe cho một phụ thuộc."""
        self._probes[dependency] = probe

    async def _run_probe(self, dependency: str) -> bool:
        """Chạy probe của một phụ thuộc, giới hạn bởi ``probe_timeout_s``.

        Trả về True chỉ khi probe hoàn tất trong timeout và trả về giá trị truthy.
        Timeout, trả về falsy, hoặc ném exception -> coi là LỖI (False).
        """
        probe = self._probes.get(dependency)
        if probe is None:
            # Không có cách kiểm tra: API_Gateway (tiến trình hiện tại) mặc định
            # healthy; các phụ thuộc ngoài mặc định lỗi vì chưa xác nhận kết nối.
            return dependency == DEP_API_GATEWAY
        try:
            result = await asyncio.wait_for(probe(), timeout=self._probe_timeout_s)
            return bool(result)
        except asyncio.TimeoutError:
            logger.warning("Health probe cho '%s' vượt quá timeout %ss", dependency, self._probe_timeout_s)
            return False
        except Exception:  # noqa: BLE001 - mọi lỗi probe đều nghĩa là không kết nối được
            logger.warning("Health probe cho '%s' ném lỗi", dependency, exc_info=True)
            return False

    async def check(self) -> HealthReport:
        """Kiểm tra toàn bộ phụ thuộc bắt buộc và dựng ``HealthReport`` (R13.5).

        Các probe chạy đồng thời và toàn bộ quá trình bị giới hạn bởi
        ``overall_timeout_s`` (mặc định 2s). Nếu vượt trần tổng, mọi phụ thuộc
        chưa xác nhận được coi là lỗi để phản hồi vẫn trả về đúng hạn (R13.5).
        """
        deps = list(REQUIRED_DEPENDENCIES)

        async def _gather() -> list[bool]:
            return await asyncio.gather(*(self._run_probe(dep) for dep in deps))

        try:
            results = await asyncio.wait_for(_gather(), timeout=self._overall_timeout_s)
        except asyncio.TimeoutError:
            logger.warning(
                "Health check tổng vượt quá timeout %ss; coi các phụ thuộc là lỗi",
                self._overall_timeout_s,
            )
            results = [False] * len(deps)

        dependencies = {dep: healthy for dep, healthy in zip(deps, results)}
        failed = [dep for dep, healthy in dependencies.items() if not healthy]
        ready = len(failed) == 0
        return HealthReport(
            ready=ready,
            status=STATUS_READY if ready else STATUS_NOT_READY,
            failed_dependencies=failed,
            dependencies=dependencies,
        )
