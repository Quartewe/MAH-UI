"""Execute complete cleanup methods with explicit in-memory collaborators."""
import ast
import asyncio
import builtins
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
WINDOW = "app/view/main_window/main_window.py"
MONITORS = {
    "MonitorWidget": "app/view/task_interface/components/MonitorWidget.py",
    "MonitorInterface": "app/view/monitor_interface/monitor_interface.py",
}


def source_class(path, name):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)


class FixedWindowBase:
    def closeEvent(self, event):
        self.base_close(event)


def isolated_class(path, name, methods):
    """Preserve whole method bodies, replacing imports and the base at the seam."""
    selected = [
        copy.deepcopy(node) for node in source_class(path, name).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in methods
    ]
    assert {node.name for node in selected} == set(methods)
    node = ast.ClassDef(
        name=name, bases=[ast.Name(id="FixedWindowBase", ctx=ast.Load())],
        keywords=[], body=selected, decorator_list=[],
    )
    fixed_monitor_widget, fixed_monitor_interface, fixed_notice = object(), object(), object()
    modules = {
        "app.view.task_interface.components.MonitorWidget": SimpleNamespace(MonitorWidget=fixed_monitor_widget),
        "app.utils.notice": SimpleNamespace(send_thread=fixed_notice),
    }

    def fixed_import(module, globals=None, locals=None, fromlist=(), level=0):
        assert level == 0 and module in modules, f"Unexpected import: {module}"
        return modules[module]

    async def inline_thread_call(function, *args):
        return function(*args)

    scope = {
        "__builtins__": {**vars(builtins), "__import__": fixed_import},
        "__name__": __name__, "FixedWindowBase": FixedWindowBase,
        "MonitorInterface": fixed_monitor_interface, "logger": Mock(),
        "asyncio": SimpleNamespace(
            create_task=asyncio.create_task, gather=asyncio.gather, to_thread=inline_thread_call,
        ),
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), path, "exec"), scope)
    return scope[name], fixed_notice


@pytest.mark.parametrize("with_dispatcher", [False, True])
def test_close_waits_for_runtime_and_monitor_cleanup_before_closing(with_dispatcher):
    Window, _ = isolated_class(WINDOW, "MainWindow", {"clear_thread_async"})

    async def scenario():
        events = []

        async def stop_monitor():
            await asyncio.sleep(0)
            events.append("monitor")

        async def stop_runner():
            await asyncio.sleep(0)
            events.append("runner")

        scheduler = SimpleNamespace(
            begin_close=Mock(side_effect=lambda: events.append("scheduler-begin")),
            close=AsyncMock(side_effect=lambda: events.append("scheduler-close")),
        )
        dispatcher = SimpleNamespace(
            begin_close=Mock(side_effect=lambda: events.append("dispatcher-begin")),
            close=AsyncMock(side_effect=lambda: events.append("dispatcher-close")),
        )
        monitor = SimpleNamespace(shutdown=stop_monitor)
        runner = SimpleNamespace(close_runtime=stop_runner, send_thread=object())
        window = Window()
        window.__dict__.update(
            service_coordinator=SimpleNamespace(task_runner=runner, schedule_service=scheduler),
            findChildren=Mock(side_effect=[[monitor], []]),
            _clear_maafw_sync=lambda: events.append("native"),
            _stop_notice_thread=lambda _: events.append("notice"),
            _stop_update_workers=lambda: events.append("workers"),
            _terminate_child_processes=lambda: events.append("children"),
            close=lambda: events.append("close"),
            setEnabled=Mock(),
        )
        if with_dispatcher:
            window.command_dispatcher = dispatcher
        await window.clear_thread_async()
        beginning = ["scheduler-begin"] + (["dispatcher-begin"] if with_dispatcher else [])
        assert events[:len(beginning)] == beginning
        assert set(events[len(beginning):len(beginning) + 2]) == {"monitor", "runner"}
        tail = ["scheduler-close"] + (["dispatcher-close"] if with_dispatcher else [])
        assert events[len(beginning) + 2:] == tail + ["native", "notice", "workers", "children", "close"]
        assert window._shutdown_cleanup_completed

    asyncio.run(scenario())


def test_cleanup_failure_keeps_window_open_for_retry():
    Window, fixed_notice = isolated_class(WINDOW, "MainWindow", {"clear_thread_async"})

    async def scenario():
        scheduler = SimpleNamespace(begin_close=Mock(), close=AsyncMock())
        runner = SimpleNamespace(close_runtime=AsyncMock(side_effect=TimeoutError("busy")), send_thread=None)
        window = Window()
        window.__dict__.update(
            service_coordinator=SimpleNamespace(task_runner=runner, schedule_service=scheduler),
            findChildren=Mock(return_value=[]), _clear_maafw_sync=Mock(),
            _stop_notice_thread=Mock(), _stop_update_workers=Mock(),
            _terminate_child_processes=Mock(), close=Mock(), setEnabled=Mock(),
        )
        await window.clear_thread_async()
        window.close.assert_not_called()
        window._clear_maafw_sync.assert_not_called()
        scheduler.close.assert_not_awaited()
        window.setEnabled.assert_called_once_with(True)
        assert not window._shutdown_cleanup_started
        # A second close uses the same fixed notice fallback and can finish.
        runner.close_runtime = AsyncMock()
        await window.clear_thread_async()
        scheduler.close.assert_awaited_once_with()
        window._stop_notice_thread.assert_called_once_with(fixed_notice)
        window.close.assert_called_once_with()

    asyncio.run(scenario())


def test_repeated_close_requests_start_only_one_cleanup():
    Window, _ = isolated_class(WINDOW, "MainWindow", {"closeEvent"})

    async def scenario():
        release = asyncio.Event()
        window = Window()
        window.setEnabled = Mock()
        window.clear_thread_async = AsyncMock(side_effect=release.wait)
        first, second = Mock(), Mock()
        window.closeEvent(first)
        window.closeEvent(second)
        await asyncio.sleep(0)
        first.ignore.assert_called_once_with()
        second.ignore.assert_called_once_with()
        window.clear_thread_async.assert_awaited_once_with()
        release.set()
        await window._shutdown_task

    asyncio.run(scenario())


def test_completed_cleanup_closes_through_fixed_window_base():
    Window, _ = isolated_class(WINDOW, "MainWindow", {"closeEvent"})
    window = Window()
    window.__dict__.update(
        _shutdown_cleanup_completed=True, _title_rgb_timer=Mock(),
        _save_window_geometry_if_needed=Mock(), _save_last_active_page=Mock(),
        TaskInterface=SimpleNamespace(save_panel_layout=Mock()),
        _dispose_tray_icon=Mock(), _hotkey_manager=Mock(), themeListener=Mock(), base_close=Mock(),
    )
    event = Mock()
    window.closeEvent(event)
    event.accept.assert_called_once_with()
    event.ignore.assert_not_called()
    window.base_close.assert_called_once_with(event)
    window.TaskInterface.save_panel_layout.assert_called_once_with()
    window._hotkey_manager.shutdown.assert_called_once_with()


@pytest.mark.parametrize("monitor_type", list(MONITORS))
def test_monitor_shutdown_calls_runtime_cleanup_not_inherited_system_shutdown(monitor_type):
    Monitor, _ = isolated_class(MONITORS[monitor_type], monitor_type, {"shutdown"})

    async def scenario():
        runtime = SimpleNamespace(
            close_runtime=AsyncMock(),
            shutdown=Mock(side_effect=AssertionError("system shutdown must not be called")),
        )
        monitor = Monitor()
        monitor.__dict__.update(
            monitor_task=runtime, _stop_debounce_timer=SimpleNamespace(stop=Mock()),
            _stop_low_power_monitoring=Mock(), _stop_monitor_loop=Mock(),
        )
        await monitor.shutdown()
        runtime.close_runtime.assert_awaited_once_with()
        runtime.shutdown.assert_not_called()
        assert monitor._shutting_down

    asyncio.run(scenario())


def test_monitor_inherits_the_async_runtime_cleanup_entry():
    monitor = source_class("app/core/runner/monitor_task.py", "MonitorTask")
    runner = source_class("app/core/runner/task_flow.py", "TaskFlowRunner")
    assert len(monitor.bases) == 1
    assert isinstance(monitor.bases[0], ast.Name) and monitor.bases[0].id == "TaskFlowRunner"
    assert not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {"close_runtime", "shutdown"}
                   for node in monitor.body)
    cleanup = next(node for node in runner.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "close_runtime")
    assert cleanup.name != "shutdown"
