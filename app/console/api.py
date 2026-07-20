"""Console_Backend FastAPI routers (R2, R11, R15).

Module này sẽ đăng ký các endpoint FastAPI cho Console: Trace_API
(`GET /v1/trace/{request_id}`), Comparison_API, StressTest_API, Settings_API.
Mọi phản hồi lỗi đi qua Error_Mapper để dùng đúng định dạng lỗi OpenAI. Hiện là
stub — logic được bổ sung ở các task sau.
"""

from __future__ import annotations

__all__: list[str] = []
