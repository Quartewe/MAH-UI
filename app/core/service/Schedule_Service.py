from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, time
import calendar
from pathlib import Path
from typing import Any, Callable, Deque, List, Optional, TYPE_CHECKING

import jsonc
from PySide6.QtCore import QObject, Signal

from app.common.signal_bus import signalBus
from app.utils.logger import logger

if TYPE_CHECKING:
    from app.core.core import ServiceCoordinator


SCHEDULE_SINGLE = "single"
SCHEDULE_DAILY = "daily"
SCHEDULE_WEEKLY = "weekly"
SCHEDULE_MONTHLY = "monthly"
WEEKDAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]
MONTH_NAMES = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass
class ScheduleEntry:
    entry_id: str
    config_id: str
    name: str
    schedule_type: str
    params: dict[str, Any]
    force_start: bool
    enabled: bool
    created_at: datetime
    run_elevated: bool = False
    reuse_existing: bool = True
    sync_error: str = ""
    last_run: Optional[datetime] = None
    next_run: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "config_id": self.config_id,
            "name": self.name,
            "schedule_type": self.schedule_type,
            "params": self.params,
            "force_start": self.force_start,
            "run_elevated": self.run_elevated,
            "reuse_existing": self.reuse_existing,
            "sync_error": self.sync_error,
            "enabled": self.enabled,
            "created_at": self.created_at.isoformat(),
            "last_run": self.last_run.isoformat() if self.last_run else None,
            "next_run": self.next_run.isoformat() if self.next_run else None,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ScheduleEntry":
        return cls(
            entry_id=payload["entry_id"],
            config_id=payload.get("config_id", ""),
            name=payload.get("name", ""),
            schedule_type=payload.get("schedule_type", SCHEDULE_SINGLE),
            params=payload.get("params", {}),
            force_start=bool(payload.get("force_start", False)),
            run_elevated=bool(payload.get("run_elevated", False)),
            reuse_existing=bool(payload.get("reuse_existing", True)),
            sync_error=str(payload.get("sync_error", "")),
            enabled=bool(payload.get("enabled", True)),
            created_at=_parse_iso(payload.get("created_at")) or datetime.now(),
            last_run=_parse_iso(payload.get("last_run")),
            next_run=_parse_iso(payload.get("next_run")),
        )

    def describe(self, tr_func: Optional[Callable[[str], str]] = None) -> str:
        tr = tr_func or (lambda text: text)
        if self.schedule_type == SCHEDULE_SINGLE:
            return tr("Single at {time}").format(
                time=self._format_datetime(self.params.get("run_at"))
            )
        if self.schedule_type == SCHEDULE_DAILY:
            interval = max(1, int(self.params.get("interval_days", 1)))
            return tr("Daily every {n} day(s) at {time}").format(
                n=interval,
                time=self._format_time(
                    (self.params.get("hour", 0), self.params.get("minute", 0))
                ),
            )
        if self.schedule_type == SCHEDULE_WEEKLY:
            interval = max(
                1, int(self.params.get("interval_weeks", 1) or 1)
            )
            return tr("Weekly every {n} week(s) at {time}").format(
                n=interval,
                time=self._format_time(
                    (self.params.get("hour", 0), self.params.get("minute", 0))
                ),
            )
        if self.schedule_type == SCHEDULE_MONTHLY:
            month_value = int(self.params.get("month", 0))
            month_label = (
                tr("Every month")
                if month_value == 0
                else tr(MONTH_NAMES[(month_value - 1) % 12])
            )
            hour_minute = self._format_time(
                (self.params.get("hour", 0), self.params.get("minute", 0))
            )
            ordinal = self.params.get("ordinal")
            weekday = self.params.get("weekday")
            if ordinal is not None and weekday is not None:
                ordinal_label = (
                    tr("Last")
                    if int(ordinal) >= 4
                    else tr(("First", "Second", "Third", "Fourth")[int(ordinal)])
                )
                weekday_label = tr(WEEKDAY_NAMES[int(weekday) % 7])
                return tr("Monthly ({month}) on the {ordinal} {weekday} at {time}").format(
                    month=month_label, ordinal=ordinal_label, weekday=weekday_label, time=hour_minute
                )
            day = int(self.params.get("month_day", 1))
            return tr("Monthly ({month}) on day {day} at {time}").format(
                month=month_label, day=day, time=hour_minute
            )
        return tr("Custom")

    def _format_datetime(self, value: Optional[str]) -> str:
        parsed = _parse_iso(value) if isinstance(value, str) else None
        if parsed:
            return parsed.strftime("%Y-%m-%d %H:%M")
        return self.created_at.strftime("%Y-%m-%d %H:%M")

    def _format_time(self, value: tuple[Any, Any]) -> str:
        hour = int(value[0]) if value[0] is not None else 0
        minute = int(value[1]) if value[1] is not None else 0
        return f"{hour:02d}:{minute:02d}"

    def compute_next_run(
        self, reference: Optional[datetime] = None
    ) -> Optional[datetime]:
        now = reference or datetime.now()
        now = now.replace(second=0, microsecond=0)

        if self.schedule_type == SCHEDULE_SINGLE:
            run_at = _parse_iso(self.params.get("run_at"))
            if run_at and run_at > now:
                return run_at
            return None

        if self.schedule_type == SCHEDULE_DAILY:
            start_at = _parse_iso(self.params.get("start_at")) or now
            interval = max(1, int(self.params.get("interval_days", 1)))
            hour, minute = self._time_from_params(start_at)
            candidate = datetime.combine(start_at.date(), time(hour, minute))
            while candidate <= now:
                candidate += timedelta(days=interval)
            return candidate

        if self.schedule_type == SCHEDULE_WEEKLY:
            start_at = _parse_iso(self.params.get("start_at")) or now
            interval = max(1, int(self.params.get("interval_weeks", 0) or 1))
            weekdays = sorted({int(w) % 7 for w in self.params.get("weekdays", [])})
            if not weekdays:
                weekdays = [start_at.weekday()]
            hour, minute = self._time_from_params(start_at)
            week_start = start_at.date() - timedelta(days=start_at.weekday())
            max_weeks = 520
            week_index = 0
            while week_index < max_weeks:
                if week_index % interval == 0:
                    for weekday in weekdays:
                        candidate_date = week_start + timedelta(
                            weeks=week_index, days=weekday
                        )
                        candidate = datetime.combine(candidate_date, time(hour, minute))
                        if candidate > now and candidate >= start_at:
                            return candidate
                week_index += 1
            return None

        if self.schedule_type == SCHEDULE_MONTHLY:
            start_at = _parse_iso(self.params.get("start_at")) or now
            hour, minute = self._time_from_params(start_at)
            month_value = int(self.params.get("month", 0))
            months = list(range(1, 13)) if month_value == 0 else [month_value]
            month_day = self.params.get("month_day")
            ordinal = self.params.get("ordinal")
            weekday = self.params.get("weekday")
            month_days = []
            if isinstance(month_day, int):
                month_days = [month_day]
            elif month_day is None and ordinal is None:
                month_days = [start_at.day]
            return self._find_next_monthly_candidate(
                now,
                start_at,
                months,
                month_days,
                int(ordinal) if ordinal is not None else None,
                int(weekday) if weekday is not None else None,
                hour,
                minute,
            )

        return None

    def _monthly_candidate(
        self, year: int, month: int, day: int, hour: int, minute: int
    ) -> Optional[datetime]:
        try:
            return datetime(year=year, month=month, day=day, hour=hour, minute=minute)
        except ValueError:
            return None

    def _time_from_params(self, fallback: datetime) -> tuple[int, int]:
        hour = int(self.params.get("hour", fallback.hour))
        minute = int(self.params.get("minute", fallback.minute))
        return hour, minute

    def _find_next_monthly_candidate(
        self,
        now: datetime,
        start_at: datetime,
        months: list[int],
        month_days: list[int],
        ordinal: Optional[int],
        weekday: Optional[int],
        hour: int,
        minute: int,
    ) -> Optional[datetime]:
        base_date = max(now, start_at)
        month_index = base_date.month - 1
        year_base = base_date.year
        months_set = sorted(set(months))
        for offset in range(0, 36):
            current_month = ((month_index + offset) % 12) + 1
            current_year = year_base + (month_index + offset) // 12
            if current_month not in months_set:
                continue
            candidates: list[datetime] = []
            for day in month_days:
                candidate = self._monthly_candidate(
                    current_year, current_month, day, hour, minute
                )
                if candidate and candidate > now and candidate >= start_at:
                    candidates.append(candidate)
            if ordinal is not None and weekday is not None:
                candidate = self._nth_weekday(
                    current_year,
                    current_month,
                    ordinal,
                    weekday,
                    hour,
                    minute,
                )
                if candidate and candidate > now and candidate >= start_at:
                    candidates.append(candidate)
            if candidates:
                return min(candidates)
        return None

    def _nth_weekday(
        self,
        year: int,
        month: int,
        ordinal: int,
        weekday: int,
        hour: int,
        minute: int,
    ) -> Optional[datetime]:
        if ordinal < 0 or weekday < 0 or weekday > 6:
            return None
        if ordinal < 4:
            first_day = datetime(year, month, 1)
            first_weekday = first_day.weekday()
            day = 1 + ((weekday - first_weekday) % 7) + ordinal * 7
            if day > calendar.monthrange(year, month)[1]:
                return None
            return datetime(year, month, day, hour, minute)
        last_day = calendar.monthrange(year, month)[1]
        for delta in range(0, last_day):
            candidate_day = last_day - delta
            candidate = datetime(year, month, candidate_day, hour, minute)
            if candidate.weekday() == weekday:
                return candidate
        return None



class ScheduleService(QObject):
    schedules_changed = Signal(list)

    def __init__(self, service_coordinator: "ServiceCoordinator", storage_path: Path):
        super().__init__()
        from .system_scheduler import create_system_scheduler
        self.service_coordinator = service_coordinator
        self.storage_path = storage_path
        self.backend = create_system_scheduler()
        self.dispatcher = None
        self.last_error = ""
        self._storage_valid = True
        self._closed = False
        self._stop_generation = 0
        self._schedules: List[ScheduleEntry] = []
        self._pending_queue: Deque[ScheduleEntry] = deque()
        self._current_task = None
        self._queue_task = None
        self._force_task = None
        self._scheduler_task = None
        self._check_interval = 15
        self._ensure_storage()
        self._load_schedules()

    @property
    def busy(self):
        return bool(self._pending_queue) or any(
            task is not None and not task.done()
            for task in (self._current_task, self._force_task)
        )

    def _ensure_storage(self):
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.storage_path.exists():
            self.storage_path.write_text("[]", encoding="utf-8")

    def _load_schedules(self):
        try:
            with self.storage_path.open("r", encoding="utf-8") as handle:
                payload = jsonc.load(handle)
            if not isinstance(payload, list):
                raise ValueError("Expected a schedule list")
            entries = [ScheduleEntry.from_dict(raw) for raw in payload]
            if len({e.entry_id for e in entries}) != len(entries):
                raise ValueError("Duplicate schedule identifier")
            for entry in entries:
                if entry.schedule_type == SCHEDULE_SINGLE:
                    # Loading a cold-started task must not consume its occurrence.
                    entry.next_run = _parse_iso(entry.params.get("run_at")) if entry.enabled else None
                elif entry.next_run is None:
                    entry.next_run = entry.compute_next_run(datetime.now() - timedelta(minutes=1))
            self._schedules = entries
            self._sort_schedules()
        except Exception as exc:
            self._storage_valid = False
            self.last_error = str(exc)
            logger.exception("无法加载计划任务文件: %s", exc)
        self._notify_schedules_changed()

    def _persist(self) -> bool:
        if not self._storage_valid:
            return self._error("Schedule storage could not be loaded")
        temporary = self.storage_path.with_suffix(self.storage_path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                jsonc.dump([entry.to_dict() for entry in self._schedules], handle, indent=4, ensure_ascii=False)
            temporary.replace(self.storage_path)
            return True
        except Exception as exc:
            return self._error(str(exc))

    def _error(self, message):
        self.last_error = message
        logger.warning("计划任务: %s", message)
        signalBus.info_bar_requested.emit("ERROR", message)
        return False

    def _install(self, entry):
        try:
            success = self.backend.install(entry)
        except Exception as exc:
            entry.sync_error = str(exc)
            return self._error(entry.sync_error)
        entry.sync_error = "" if success else "System schedule synchronization failed"
        return success or self._error(entry.sync_error)

    def retry_system_sync(self):
        """Reinstall only known JSON entries. Never enumerate or prune OS jobs."""
        if not self._storage_valid or self._closed:
            return False
        results = [self._install(entry) for entry in self._schedules]
        saved = self._persist()
        self._notify_schedules_changed()
        return all(results) and saved

    def _notify_schedules_changed(self):
        self.schedules_changed.emit(self.get_schedules())

    def get_schedules(self):
        return list(self._schedules)

    def find_schedule(self, entry_id):
        return next((entry for entry in self._schedules if entry.entry_id == entry_id), None)

    def add_schedule(self, entry):
        from .system_scheduler.base import validate_entry_id
        if not self._storage_valid or self._closed or self.find_schedule(entry.entry_id):
            return False
        try:
            validate_entry_id(entry.entry_id)
            entry.next_run = entry.compute_next_run()
        except (ValueError, TypeError) as exc:
            return self._error(str(exc))
        if entry.next_run is None:
            return self._error("Schedule has no future occurrence")
        if not self._install(entry):
            return False
        self._schedules.append(entry)
        if not self._persist():
            self._schedules.remove(entry)
            if not self.backend.remove(entry.entry_id):
                self._error("Saving failed; removing the newly installed OS trigger also failed")
            return False
        self._sort_schedules()
        self._notify_schedules_changed()
        return True

    def remove_schedule(self, entry_id):
        entry = self.find_schedule(entry_id)
        if entry is None or not self._storage_valid or self._closed:
            return False
        try:
            if not self.backend.remove(entry_id):
                return self._error("System schedule removal failed")
        except Exception as exc:
            return self._error(str(exc))
        self._schedules.remove(entry)
        if not self._persist():
            self._schedules.append(entry)
            self._install(entry)
            return False
        self._pending_queue = deque(item for item in self._pending_queue if item.entry_id != entry_id)
        self._sort_schedules()
        self._notify_schedules_changed()
        return True

    def set_schedule_enabled(self, entry_id, enabled):
        entry = self.find_schedule(entry_id)
        if entry is None or not self._storage_valid or self._closed:
            return False
        proposed = replace(entry, enabled=enabled)
        if enabled:
            proposed.next_run = proposed.compute_next_run()
            if proposed.next_run is None:
                return self._error("Schedule has no future occurrence")
        if not self._install(proposed):
            return False
        old = replace(entry)
        entry.__dict__.update(proposed.__dict__)
        if not self._persist():
            entry.__dict__.update(old.__dict__)
            self._install(entry)
            return False
        if not enabled:
            self._pending_queue = deque(item for item in self._pending_queue if item.entry_id != entry_id)
        self._sort_schedules()
        self._notify_schedules_changed()
        return True

    def _sort_schedules(self):
        self._schedules.sort(key=lambda entry: (entry.next_run is None, entry.next_run))

    def start(self):
        if self._closed:
            return
        if self.backend.is_supported:
            self.retry_system_sync()
            return
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.get_running_loop().create_task(self._scheduler_loop())

    async def _scheduler_loop(self):
        while not self._closed:
            try:
                await self._check_due_entries()
                await asyncio.sleep(self._check_interval)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("计划任务调度异常: %s", exc)
                await asyncio.sleep(self._check_interval)

    async def _check_due_entries(self):
        now = datetime.now().replace(second=0, microsecond=0)
        for entry in self._schedules:
            if entry.enabled and entry.next_run and entry.next_run <= now:
                await self._trigger_entry(entry, now)

    def submit_system_trigger(self, entry_id, triggered_at=None):
        self.last_error = ""
        entry = self.find_schedule(entry_id)
        if entry is None or not entry.enabled or self._closed or not self._storage_valid:
            return False
        now = datetime.now().replace(second=0, microsecond=0)
        occurred = _parse_iso(triggered_at) if triggered_at else now
        if occurred is None or occurred.tzinfo is not None:
            return False
        occurred = occurred.replace(second=0, microsecond=0)
        if occurred > now or (entry.last_run is not None and entry.last_run >= occurred):
            return False
        # Cron is only a trigger superset. Recompute from the original anchor,
        # not stale next_run, to preserve N-day, N-week, ordinal and year rules.
        expected = entry.compute_next_run(occurred - timedelta(minutes=1))
        if expected != occurred:
            return False
        return self._accept_entry(entry, occurred)

    def _accept_entry(self, entry, occurred):
        if self._closed or not entry.enabled or (entry.last_run and entry.last_run >= occurred):
            return False
        if self.service_coordinator.config.get_config(entry.config_id) is None:
            return self._error("Schedule configuration does not exist")
        old = replace(entry)
        entry.last_run = occurred
        entry.next_run = entry.compute_next_run(occurred)
        if entry.schedule_type == SCHEDULE_SINGLE:
            entry.enabled = False
            entry.next_run = None
            if not self._install(entry):
                entry.__dict__.update(old.__dict__)
                return False
        if not self._persist():
            entry.__dict__.update(old.__dict__)
            if entry.schedule_type == SCHEDULE_SINGLE:
                self._install(entry)
            return False
        # Copy accepted jobs: disabling a one-off must not remove its queued run.
        queued = replace(entry)
        if entry.force_start:
            self._pending_queue.appendleft(queued)
            if self._force_task is None or self._force_task.done():
                self._force_task = asyncio.get_running_loop().create_task(self._force_start())
        else:
            self._pending_queue.append(queued)
        self._ensure_queue_worker()
        self._notify_schedules_changed()
        return True

    async def _trigger_entry(self, entry, now):
        return self._accept_entry(entry, now)

    def _ensure_queue_worker(self):
        if self._queue_task is None or self._queue_task.done():
            self._queue_task = asyncio.get_running_loop().create_task(self._drain_queue())

    def prepare_stop(self):
        # Invalidate a queued execution coroutine before it has entered the runner.
        self._stop_generation += 1

    async def _force_start(self):
        if self.dispatcher is not None:
            await self.dispatcher._stop()
            return
        self.prepare_stop()
        coordinator = self.service_coordinator
        execution = getattr(coordinator.task_runner, "_execution_task", None)
        scheduled = self._current_task
        manual = self.dispatcher._run_task if self.dispatcher else None
        await coordinator.stop_task(manual=True)
        for active in (execution, scheduled, manual):
            if active is not None and active is not asyncio.current_task() and not active.done():
                await asyncio.shield(active)

    def _runner_busy(self):
        execution = getattr(self.service_coordinator.task_runner, "_execution_task", None)
        return (self.service_coordinator.run_manager.is_running
                or (execution is not None and not execution.done())
                or bool(self.dispatcher and (not self.dispatcher.ready or self.dispatcher.run_reserved)))

    async def _try_start_next(self):
        self._ensure_queue_worker()

    async def _drain_queue(self):
        while self._pending_queue and not self._closed:
            if self._force_task is not None:
                try:
                    await asyncio.shield(self._force_task)
                except Exception as exc:
                    self._error(str(exc))
                    self._pending_queue.clear()
                    return
                self._force_task = None
            if self._runner_busy():
                await asyncio.sleep(0.1)
                continue
            entry = self._pending_queue.popleft()
            self._current_task = asyncio.create_task(self._execute_entry(entry, self._stop_generation))
            try:
                await self._current_task
            finally:
                self._current_task = None

    async def _execute_entry(self, entry, generation=None):
        if self._closed or (generation is not None and generation != self._stop_generation):
            return
        coordinator = self.service_coordinator
        original_config = coordinator.config.current_config_id
        switched = False
        try:
            if coordinator.config.get_config(entry.config_id) is None:
                self._error("Schedule configuration no longer exists")
                return
            if entry.config_id != original_config:
                switched = coordinator.select_config(entry.config_id)
                if not switched:
                    return
                signalBus.config_changed.emit(entry.config_id)
            signalBus.log_clear_requested.emit()
            await coordinator.run_tasks_flow()
        except Exception as exc:
            logger.exception("计划任务执行失败: %s", exc)
            self._error(str(exc))
        finally:
            if switched:
                coordinator.select_config(original_config)
                signalBus.config_changed.emit(original_config)

    def begin_close(self):
        self._closed = True
        self._pending_queue.clear()

    async def close(self):
        self.begin_close()
        if self._scheduler_task is not None:
            self._scheduler_task.cancel()
        # The window's existing close_runtime performs the normal stop first.
        tasks = [t for t in (self._scheduler_task, self._queue_task, self._force_task)
                 if t is not None and t is not asyncio.current_task()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _log_info(self, message):
        logger.info(message)
        signalBus.info_bar_requested.emit("INFO", message)
