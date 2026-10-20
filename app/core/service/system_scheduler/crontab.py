from __future__ import annotations

from .base import SystemSchedulerBackend
from .unix_common import (
    build_managed_lines, read_user_crontab, replace_managed_entry,
    resolve_schedule_instance_id, write_user_crontab,
)
from app.utils.logger import logger


class CrontabSchedulerBackend(SystemSchedulerBackend):
    def _update(self, entry_id, lines):
        try:
            original = read_user_crontab()
            updated = replace_managed_entry(original, resolve_schedule_instance_id(), entry_id, lines)
            return original == updated or write_user_crontab(updated)
        except Exception as exc:
            logger.exception("更新 crontab 计划失败 [%s]: %s", entry_id, exc)
            return False

    def install(self, entry):
        try:
            return self._update(entry.entry_id, build_managed_lines(entry))
        except Exception as exc:
            logger.exception("生成 crontab 计划失败 [%s]: %s", entry.entry_id, exc)
            return False

    def remove(self, entry_id):
        return self._update(entry_id, None)
