"""Reviewer-gated fixed models: never import the application/native/Qt runtime."""
import ast
import asyncio
from collections import deque
from datetime import datetime
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.service.system_scheduler.base import SystemSchedulerBackend
from app.utils import install_paths

ROOT = Path(__file__).resolve().parents[1]
SERVICE = "app/core/service/Schedule_Service.py"
BACKENDS = "app/core/service/system_scheduler/"
NOW = datetime(2026, 10, 20, 12, 0)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


def load_model(monkeypatch, relative, injected):
    """Only stdlib imports and declarations from an explicitly named file."""
    injected = {key: value for key, value in injected.items() if not key.startswith("__")}
    source = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    allowed = {"__future__", "asyncio", "collections", "dataclasses", "datetime",
               "calendar", "pathlib", "typing", "re", "shlex", "subprocess", "sys",
               "tempfile", "xml.etree.ElementTree", "xml.dom"}
    replaced = {"jsonc", "PySide6.QtCore", "app.common.signal_bus", "app.utils.logger",
                "app.core.service.Schedule_Service", "app.core.service.system_scheduler.base",
                "app.utils.install_paths", "base", "unix_common"}
    body = []
    for node in source.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module]
            assert all(name in allowed | replaced for name in names), names
            if all(name in allowed for name in names):
                body.append(node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)):
            body.append(node)
        # TYPE_CHECKING blocks and module-level calls (e.g. ET registration)
        # are deliberately excluded.
    module = ModuleType("_s1_fixed_" + relative.replace("/", "_").replace(".", "_"))
    module.__package__ = relative.rsplit("/", 1)[0].replace("/", ".")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    module.__dict__.update(injected)
    exec(compile(ast.Module(body=body, type_ignores=[]), relative, "exec"), module.__dict__)
    module.__dict__.update(injected)
    return module


@pytest.fixture
def model(monkeypatch):
    signal = SimpleNamespace(emit=Mock())
    return load_model(monkeypatch, SERVICE, {
        "QObject": object, "Signal": lambda *a: signal, "datetime": Clock,
        "logger": Mock(), "jsonc": json,
        "signalBus": SimpleNamespace(info_bar_requested=signal, config_changed=signal, log_clear_requested=signal),
    })


def entry(model, kind="daily", **changes):
    values = dict(entry_id="sched_a", config_id="a", name="Example", schedule_type=kind,
                  params={"start_at": "2026-10-20T12:00:00", "hour": 12, "minute": 0},
                  force_start=False, enabled=True, created_at=NOW)
    if kind == "single":
        values["params"] = {"run_at": NOW.isoformat()}
    values.update(changes)
    return model.ScheduleEntry(**values)


def service(model, entries=()):
    state = model.ScheduleService.__new__(model.ScheduleService)
    state.backend = SimpleNamespace(is_supported=True, install=Mock(return_value=True), remove=Mock(return_value=True))
    state.dispatcher = None
    state.last_error = ""
    state._storage_valid = True
    state._closed = False
    state._stop_generation = 0
    state._schedules = list(entries)
    state._pending_queue = deque()
    state._current_task = state._queue_task = state._force_task = state._scheduler_task = None
    state._check_interval = 15
    state._persist = Mock(return_value=True)
    state._notify_schedules_changed = Mock()
    coordinator = SimpleNamespace(
        config=SimpleNamespace(current_config_id="a", get_config=lambda key: object() if key in ("a", "b") else None),
        run_manager=SimpleNamespace(is_running=False), task_runner=SimpleNamespace(_execution_task=None),
        run_tasks_flow=AsyncMock(), stop_task=AsyncMock(),
    )
    def select(key):
        coordinator.config.current_config_id = key
        return True
    coordinator.select_config = Mock(side_effect=select)
    state.service_coordinator = coordinator
    return state


def test_old_json_defaults_and_cold_single_remains_enabled(model):
    item = entry(model, "single")
    payload = item.to_dict()
    for key in ("run_elevated", "reuse_existing", "sync_error"):
        payload.pop(key)
    migrated = model.ScheduleEntry.from_dict(payload)
    assert migrated.reuse_existing and not migrated.run_elevated
    state = service(model)
    # Loading uses a fixed in-memory stream, including the file-open boundary.
    import io
    state.storage_path = SimpleNamespace(open=lambda *a, **kw: io.StringIO(json.dumps([payload])))
    state._load_schedules()
    loaded = state.get_schedules()[0]
    assert loaded.enabled and loaded.next_run == NOW
    state._persist.assert_not_called()


def test_sync_partial_failure_retries_known_entries_including_disabled(model):
    first, second = entry(model), entry(model, entry_id="sched_b", enabled=False)
    state = service(model, [first, second])
    state.backend.install.side_effect = [True, False]
    assert not state.retry_system_sync()
    assert second.sync_error and not second.enabled
    state.backend.remove.assert_not_called()
    state.backend.install.side_effect = None
    assert state.retry_system_sync()
    assert not second.sync_error and not second.enabled


def test_supported_start_never_creates_local_timer(model):
    state = service(model, [entry(model)])
    state.start()
    assert state._scheduler_task is None
    state.backend.install.assert_called_once()


def test_failed_mutations_preserve_json_and_memory(model):
    item = entry(model)
    state = service(model, [item])
    state.backend.install.return_value = False
    assert not state.set_schedule_enabled(item.entry_id, False)
    assert item.enabled
    state._persist.assert_not_called()
    state.backend.remove.return_value = False
    assert not state.remove_schedule(item.entry_id)
    assert state.get_schedules() == [item]
    state._persist.assert_not_called()
    future = entry(model, entry_id="sched_new", params={"run_at": "2026-10-21T12:00:00"}, schedule_type="single")
    assert not state.add_schedule(future)
    assert state.get_schedules() == [item]


def test_save_failure_reinstalls_old_state(model):
    item = entry(model)
    state = service(model, [item])
    state._persist.return_value = False
    assert not state.set_schedule_enabled(item.entry_id, False)
    assert item.enabled
    assert [call.args[0].enabled for call in state.backend.install.call_args_list] == [False, True]


def test_once_is_consumed_only_when_accepted_and_deduplicates(model):
    async def scenario():
        item = entry(model, "single")
        state = service(model, [item])
        state._ensure_queue_worker = Mock()
        state.backend.install.return_value = False
        assert not state.submit_system_trigger(item.entry_id)
        assert item.enabled and item.last_run is None
        state.backend.install.return_value = True
        assert state.submit_system_trigger(item.entry_id)
        assert not item.enabled and item.last_run == NOW
        assert not state.submit_system_trigger(item.entry_id)
        assert len(state._pending_queue) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("kind,params,valid,invalid", [
    ("daily", {"start_at": "2026-01-30T12:00:00", "interval_days": 3},
     datetime(2026, 2, 2, 12), datetime(2026, 2, 1, 12)),
    ("weekly", {"start_at": "2026-01-05T12:00:00", "weekdays": [0], "interval_weeks": 2},
     datetime(2026, 1, 19, 12), datetime(2026, 1, 12, 12)),
    ("monthly", {"start_at": "2026-01-01T12:00:00", "ordinal": 1, "weekday": 1, "month": 0},
     datetime(2026, 2, 10, 12), datetime(2026, 2, 1, 12)),
    ("single", {"run_at": "2026-01-02T12:00:00"},
     datetime(2026, 1, 2, 12), datetime(2027, 1, 2, 12)),
])
def test_exact_calendar_rules(model, kind, params, valid, invalid):
    from datetime import timedelta
    item = entry(model, kind, params=params)
    assert item.compute_next_run(valid - timedelta(minutes=1)) == valid
    assert item.compute_next_run(invalid - timedelta(minutes=1)) != invalid


def test_stale_next_run_does_not_accept_off_interval_and_disabled_rejects(model):
    item = entry(model, params={"start_at": "2026-10-18T12:00:00", "interval_days": 3}, next_run=datetime(2026, 10, 18, 12))
    state = service(model, [item])
    assert not state.submit_system_trigger(item.entry_id)
    item.enabled = False
    assert not state.submit_system_trigger(item.entry_id)
    assert not state.submit_system_trigger("unknown")


def test_cold_launch_timestamp_survives_update_delay(monkeypatch, model):
    class LaterClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 20, 12, 5)
    monkeypatch.setattr(model, "datetime", LaterClock)
    item = entry(model, "single")
    state = service(model, [item])
    state._ensure_queue_worker = Mock()
    assert not state.submit_system_trigger(item.entry_id)
    assert state.submit_system_trigger(item.entry_id, NOW.isoformat())
    assert len(state._pending_queue) == 1


def test_config_removed_after_admission_is_skipped(model):
    async def scenario():
        item = entry(model, config_id="b")
        state = service(model, [item])
        assert state.submit_system_trigger(item.entry_id)
        state.service_coordinator.config.get_config = lambda key: None
        await state._queue_task
        state.service_coordinator.run_tasks_flow.assert_not_awaited()
        state.service_coordinator.select_config.assert_not_called()
    asyncio.run(scenario())


def test_stop_before_scheduled_coroutine_starts(model):
    async def scenario():
        state = service(model)
        queued = asyncio.create_task(state._execute_entry(entry(model), state._stop_generation))
        state.prepare_stop()
        await queued
        state.service_coordinator.run_tasks_flow.assert_not_awaited()
    asyncio.run(scenario())


def test_queue_order_and_restore_after_failure(model):
    async def scenario():
        first, second, third = entry(model), entry(model, entry_id="sched_b", config_id="b"), entry(model, entry_id="sched_c", config_id="b")
        state = service(model, [first, second, third])
        seen = []
        async def run():
            seen.append(state.service_coordinator.config.current_config_id)
            if len(seen) == 2:
                raise RuntimeError("fixed failure")
        state.service_coordinator.run_tasks_flow = run
        for item in (first, second, third):
            assert state.submit_system_trigger(item.entry_id)
        await state._queue_task
        assert seen == ["a", "b", "b"]
        assert state.service_coordinator.config.current_config_id == "a"
    asyncio.run(scenario())


def test_force_stops_active_then_runs_first_and_restores_config(model):
    async def scenario():
        forced, queued = entry(model, force_start=True, config_id="b"), entry(model, entry_id="sched_b")
        state = service(model, [forced, queued])
        events = []
        finished = asyncio.Event()
        async def active():
            await finished.wait()
            events.append("finished")
            state.service_coordinator.run_manager.is_running = False
        state.service_coordinator.run_manager.is_running = True
        state.service_coordinator.task_runner._execution_task = asyncio.create_task(active())
        async def stop(**kwargs):
            assert kwargs == {"manual": True}
            events.append("stop")
            finished.set()
        async def run():
            events.append(state.service_coordinator.config.current_config_id)
        state.service_coordinator.stop_task = stop
        state.service_coordinator.run_tasks_flow = run
        assert state.submit_system_trigger(queued.entry_id)
        assert state.submit_system_trigger(forced.entry_id)
        await state._queue_task
        assert events == ["stop", "finished", "b", "a"]
    asyncio.run(scenario())


def test_closed_queue_cannot_start_new_flow(model):
    async def scenario():
        item = entry(model)
        state = service(model, [item])
        assert state.submit_system_trigger(item.entry_id)
        state.begin_close()
        await state.close()
        state.service_coordinator.run_tasks_flow.assert_not_awaited()
    asyncio.run(scenario())


def test_cron_superset_and_targeted_update_preserves_other_content(monkeypatch, model):
    cron = load_model(monkeypatch, BACKENDS + "cron_expr.py", vars(model))
    item = entry(model, params={"start_at": "2026-01-30T12:00:00", "interval_days": 3})
    assert cron.build_cron_schedule_lines(item) == ["0 12 * * *"]
    from app.core.service.system_scheduler import unix_common as unix
    content = "MAILTO=user\n# unrelated\n0 1 * * * keep\n"
    first = unix.replace_managed_entry(content, "12345678", "sched_a", ["0 12 * * * app --schedule-id=sched_a"])
    other = unix.replace_managed_entry(first, "87654321", "sched_b", ["0 12 * * * app --schedule-id=sched_b"])
    updated = unix.replace_managed_entry(other, "12345678", "sched_a", ["# disabled 0 12 * * * app --schedule-id=sched_a"])
    assert updated.startswith(content)
    assert other[other.index("# BEGIN MFW-ChainFlow Assistant schedules (87654321)"):] in updated
    removed = unix.replace_managed_entry(updated, "12345678", "sched_a", None)
    assert "--schedule-id=sched_b" in removed and "--schedule-id=sched_a" not in removed
    with pytest.raises(ValueError):
        unix.replace_managed_entry("# BEGIN MFW-ChainFlow Assistant schedules (12345678)\n", "12345678", "sched_a", [])


def test_unix_read_failure_never_writes(monkeypatch):
    backend = load_model(monkeypatch, BACKENDS + "crontab.py", {
        "SystemSchedulerBackend": SystemSchedulerBackend, "logger": Mock(),
        "read_user_crontab": Mock(side_effect=RuntimeError("fixed read failure")),
        "write_user_crontab": Mock(), "resolve_schedule_instance_id": lambda: "12345678",
    })
    assert not backend.CrontabSchedulerBackend().remove("sched_a")
    backend.write_user_crontab.assert_not_called()


def test_unix_shell_quoting_and_disabled_entries(monkeypatch, model):
    from app.core.service.system_scheduler import unix_common as unix
    cron = load_model(monkeypatch, BACKENDS + "cron_expr.py", vars(model))
    monkeypatch.setitem(sys.modules, "app.core.service.system_scheduler.cron_expr", cron)
    monkeypatch.setattr(unix, "resolve_schedule_launch_argv",
                        lambda *a, **kw: ("/fixed app/main", ["--config-id=a';%x", "--schedule-id=sched_a"]))
    lines = unix.build_managed_lines(entry(model, enabled=False, run_elevated=True))
    assert len(lines) == 1 and lines[0].startswith("# disabled 0 12 * * * sudo -n ")
    assert "'/fixed app/main'" in lines[0] and r"\%" in lines[0]
    assert "--schedule-id=sched_a" in lines[0]


def test_windows_xml_and_process_boundary_are_fixed(monkeypatch, model):
    from app.core.service.system_scheduler.base import validate_entry_id
    injected = {**vars(model), "SystemSchedulerBackend": SystemSchedulerBackend,
                "validate_entry_id": validate_entry_id, "resolve_schedule_task_folder": lambda: "fixed-install",
                "resolve_schedule_launch_command": lambda *a, **kw: ("C:/fixed/app.exe", "--schedule-id=" + kw["schedule_id"])}
    win = load_model(monkeypatch, BACKENDS + "windows.py", injected)
    monkeypatch.setattr(install_paths, "resolve_install_anchor", lambda: Path("C:/fixed/app.exe"))
    item = entry(model, run_elevated=True, enabled=False)
    xml = win.build_task_xml(item)
    assert "HighestAvailable" in xml and "--schedule-id=sched_a" in xml and ">false<" in xml
    task_xml = win.ET.fromstring(xml)
    policy = task_xml.find(".//{" + win._TASK_NS + "}MultipleInstancesPolicy")
    assert policy is not None and policy.text == "Parallel"
    # No temporary file, process, or scheduler is real in this test.
    handle = SimpleNamespace(name="fixed.xml", write=Mock())
    context = Mock()
    context.__enter__ = Mock(return_value=handle)
    context.__exit__ = Mock(return_value=False)
    win.tempfile = SimpleNamespace(NamedTemporaryFile=Mock(return_value=context))
    path = Mock()
    path.__str__ = Mock(return_value="fixed.xml")
    win.Path = Mock(return_value=path)
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="fixed failure"))
    win.subprocess = SimpleNamespace(run=run, CREATE_NO_WINDOW=0x08000000)
    assert not win.WindowsTaskSchedulerBackend().install(item)
    assert run.call_args.args[0][0] == "schtasks"
    assert run.call_args.args[0][3] == "\\fixed-install\\sched_a"
    assert not win.WindowsTaskSchedulerBackend().remove(item.entry_id)
    path.unlink.assert_called_once()
