"""截图使用原片全局时间轴；无法核实时保留缺图，不猜测替代时间。"""

import math


def valid_duration(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def timestamp_failure(timestamp, duration):
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return "screenshot_time_invalid"
    if not math.isfinite(timestamp) or timestamp < 0:
        return "screenshot_time_invalid"
    duration = valid_duration(duration)
    if duration is None:
        return "screenshot_duration_unverified"
    if timestamp >= duration:
        return "screenshot_time_out_of_range"
    return None


UNREPAIRABLE_TIMES = frozenset({
    "screenshot_time_invalid", "screenshot_time_out_of_range", "screenshot_duration_unverified",
})
