"""Cấu hình pytest + Hypothesis dùng chung cho toàn bộ bộ kiểm thử.

Đăng ký profile Hypothesis "cloak_gate" chạy tối thiểu 100 iterations cho mỗi
property test (theo yêu cầu trong tasks.md) và kích hoạt nó làm mặc định.
"""

from hypothesis import HealthCheck, settings

# Profile chuẩn cho property-based tests của Cloak Gate.
settings.register_profile(
    "cloak_gate",
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

settings.load_profile("cloak_gate")
