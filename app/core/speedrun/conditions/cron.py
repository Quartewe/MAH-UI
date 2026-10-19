from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.core.speedrun.conditions.base import (
    SpeedrunCondition,
    SpeedrunConditionResult,
)
from app.core.speedrun.context import SpeedrunContext

DEFAULT_CRON_EXPRESSION = "0 9 * * *"


def normalize_cron_expression(raw_value: Any) -> str:
    expression = str(raw_value or "").strip()
    return expression or DEFAULT_CRON_EXPRESSION


def cron_matches(expression: str, now: datetime) -> bool:
    """判断当前时间是否处于 cron 表达式当日最近一次触发点之后。"""
    expression = normalize_cron_expression(expression)
    try:
        from croniter import croniter
    except ImportError:
        return False

    try:
        if not croniter.is_valid(expression):
            return False
    except Exception:
        return False

    # Only the latest occurrence matters; second-level expressions must not
    # enumerate every occurrence since midnight. Include an exact trigger time.
    try:
        iterator = croniter(expression, now + timedelta(microseconds=1))
        candidate = iterator.get_prev(datetime)
    except (ValueError, OverflowError):
        # A syntactically valid expression may have no possible calendar date.
        return False
    return candidate.date() == now.date() and candidate <= now


class CronCondition(SpeedrunCondition):
    condition_type = "cron"

    def evaluate(
        self, context: SpeedrunContext, config: dict[str, Any]
    ) -> SpeedrunConditionResult:
        expression = normalize_cron_expression(config.get("expression"))
        matched = cron_matches(expression, context.now)
        reason = (
            f"Cron 表达式 [{expression}] 已命中，最近触发点已到达"
            if matched
            else ""
        )
        return SpeedrunConditionResult(matched=matched, reason=reason)
