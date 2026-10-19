import asyncio
import inspect
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.view.main_window.main_window import MainWindow


_APP = QApplication.instance() or QApplication([])


def test_close_waits_for_runtime_and_monitor_cleanup_before_closing():
    async def scenario():
        events = []

        async def stop_monitor():
            await asyncio.sleep(0)
            events.append("monitor")

        async def stop_runner():
            await asyncio.sleep(0)
            events.append("runner")

        monitor = SimpleNamespace(shutdown=stop_monitor)
        runner = SimpleNamespace(close_runtime=stop_runner, send_thread=object())
        window = SimpleNamespace(
            service_coordinator=SimpleNamespace(task_runner=runner),
            findChildren=Mock(side_effect=[[monitor], []]),
            _clear_maafw_sync=lambda: events.append("native"),
            _stop_notice_thread=lambda _: events.append("notice"),
            _stop_update_workers=lambda: events.append("workers"),
            _terminate_child_processes=lambda: events.append("children"),
            close=lambda: events.append("close"),
            setEnabled=Mock(),
        )
        await MainWindow.clear_thread_async(window)
        assert set(events[:2]) == {"monitor", "runner"}
        assert events[2:] == ["native", "notice", "workers", "children", "close"]
        assert window._shutdown_cleanup_completed

    asyncio.run(scenario())


def test_cleanup_failure_keeps_window_open_for_retry():
    async def scenario():
        window = SimpleNamespace(
            service_coordinator=SimpleNamespace(
                task_runner=SimpleNamespace(close_runtime=AsyncMock(side_effect=TimeoutError("busy")), send_thread=None)
            ),
            findChildren=Mock(return_value=[]),
            _clear_maafw_sync=Mock(),
            close=Mock(),
            setEnabled=Mock(),
        )
        await MainWindow.clear_thread_async(window)
        window.close.assert_not_called()
        window._clear_maafw_sync.assert_not_called()
        window.setEnabled.assert_called_once_with(True)
        assert not window._shutdown_cleanup_started

    asyncio.run(scenario())


def test_repeated_close_requests_start_only_one_cleanup():
    async def scenario():
        release = asyncio.Event()
        window = SimpleNamespace(
            setEnabled=Mock(), clear_thread_async=AsyncMock(side_effect=release.wait)
        )
        first, second = Mock(), Mock()
        MainWindow.closeEvent(window, first)
        MainWindow.closeEvent(window, second)
        await asyncio.sleep(0)
        first.ignore.assert_called_once_with()
        second.ignore.assert_called_once_with()
        window.clear_thread_async.assert_awaited_once_with()
        release.set()
        await window._shutdown_task

    asyncio.run(scenario())


@pytest.mark.parametrize("monitor_type", ["widget", "interface"])
def test_monitor_shutdown_calls_runtime_cleanup_not_inherited_system_shutdown(monitor_type):
    from app.view.task_interface.components.MonitorWidget import MonitorWidget
    from app.view.monitor_interface.monitor_interface import MonitorInterface

    async def scenario():
        runtime = SimpleNamespace(
            close_runtime=AsyncMock(),
            shutdown=Mock(side_effect=AssertionError("system shutdown must not be called")),
        )
        monitor = SimpleNamespace(
            monitor_task=runtime,
            _stop_debounce_timer=SimpleNamespace(stop=Mock()),
            _stop_low_power_monitoring=Mock(),
            _stop_monitor_loop=Mock(),
        )
        method = MonitorWidget.shutdown if monitor_type == "widget" else MonitorInterface.shutdown
        await method(monitor)
        runtime.close_runtime.assert_awaited_once_with()
        runtime.shutdown.assert_not_called()
        assert monitor._shutting_down

    asyncio.run(scenario())


def test_monitor_inherits_the_async_runtime_cleanup_entry():
    from app.core.runner.task_flow import TaskFlowRunner
    from app.core.runner.monitor_task import MonitorTask

    assert MonitorTask.close_runtime is TaskFlowRunner.close_runtime
    assert inspect.iscoroutinefunction(MonitorTask.close_runtime)
    assert MonitorTask.close_runtime is not MonitorTask.shutdown
