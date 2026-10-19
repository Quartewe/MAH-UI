import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.runner.task_flow import TaskFlowRunner


_APP = QApplication.instance() or QApplication([])


def runner():
    maafw = Mock()
    maafw.stop_task = AsyncMock()
    maafw.screencap_test = AsyncMock()
    maafw.run_task = AsyncMock(return_value=True)
    maafw.has_active_runtime.return_value = False
    service = Mock()
    service.interface = {}
    service.current_tasks = []
    service.get_tasks.return_value = []
    service.get_task.return_value = SimpleNamespace(task_option={})
    with patch("app.core.runner.task_flow.MaaFW", return_value=maafw):
        result = TaskFlowRunner(service, Mock())
    result._confirm_resource_run_if_needed = AsyncMock(return_value=True)
    result._save_stop_screenshot = AsyncMock()
    result._acquire_sleep = Mock()
    result._restore_sleep = Mock()
    result._update_bundle_path_from_current_config = Mock()
    result._validate_base_controller_and_resource = Mock(return_value=None)
    result._build_default_pipeline_override = Mock()
    result._apply_agent_and_custom_components = Mock(return_value=True)
    result.load_resources = AsyncMock(return_value=True)
    result.connect_device = AsyncMock(return_value=True)
    result._get_notice_screenshot_bytes = AsyncMock(return_value=None)
    result._collect_tasks_to_run = Mock(return_value=[])
    result._handle_post_action = AsyncMock()
    result._close_controller = Mock()
    result._run_program_from_post_action = AsyncMock()
    result._shutdown_system = Mock()
    result._wait_for_notice_delivery = AsyncMock()
    result._start_process = Mock(side_effect=AssertionError("unexpected process launch"))
    return result


def test_finished_flow_releases_runtime_without_extra_stop_request():
    async def scenario():
        flow = runner()
        with patch("app.core.runner.task_flow.send_notice"), patch(
            "app.core.runner.task_flow.QTimer.singleShot"
        ):
            await flow.run_tasks_flow()
        flow.maafw.stop_task.assert_awaited_once_with(post_stop=False)
        assert not flow.is_running
        assert flow._execution_task is None

    asyncio.run(scenario())


def test_plugin_pipeline_preserves_override_and_optional_runtime_retention():
    async def scenario():
        flow = runner()
        flow._default_pipeline_override = {"Node": {"timeout": 100, "next": ["End"]}}
        with patch("app.core.runner.task_flow.cfg.get", return_value=False):
            assert await flow.run_pipeline_entry("Node", {"Node": {"timeout": 200}})
        flow.maafw.run_task.assert_awaited_once_with(
            "Node", {"Node": {"timeout": 200, "next": ["End"]}}, False
        )
        assert flow.maafw.stop_task.await_args_list[-1].kwargs == {"post_stop": False}
        flow.maafw.stop_task.reset_mock()
        with patch("app.core.runner.task_flow.cfg.get", return_value=False):
            assert await flow.run_pipeline_entry("Node", reset_runtime_after_task=False)
        flow.maafw.stop_task.assert_awaited_once_with()
        assert not flow.is_running

    asyncio.run(scenario())


def test_duplicate_runner_stop_waits_and_keeps_execution_busy_until_finally():
    async def scenario():
        flow = runner()
        entered, release = asyncio.Event(), asyncio.Event()

        async def cleanup(**kwargs):
            entered.set()
            await release.wait()

        flow.maafw.stop_task.side_effect = cleanup
        flow._execution_task = asyncio.current_task()
        flow._is_running = True
        first = asyncio.create_task(flow.stop_task())
        await entered.wait()
        second = asyncio.create_task(flow.stop_task(manual=True))
        await asyncio.sleep(0)
        assert not second.done()
        release.set()
        await asyncio.gather(first, second)
        flow.maafw.stop_task.assert_awaited_once_with(post_stop=True)
        assert flow.is_running
        assert flow._manual_stop

    asyncio.run(scenario())


def test_stop_during_loading_does_not_start_controller_or_pipeline():
    async def scenario():
        flow = runner()
        entered, release = asyncio.Event(), asyncio.Event()

        async def load(*args):
            entered.set()
            await release.wait()
            return True

        flow.load_resources.side_effect = load
        with patch("app.core.runner.task_flow.send_notice"), patch(
            "app.core.runner.task_flow.QTimer.singleShot"
        ):
            running = asyncio.create_task(flow.run_tasks_flow())
            await entered.wait()
            await flow.stop_task(manual=True)
            release.set()
            await running
        flow.connect_device.assert_not_awaited()
        flow.maafw.run_task.assert_not_awaited()
        flow.maafw.stop_task.assert_awaited_once_with(post_stop=True)

    asyncio.run(scenario())


def test_close_runtime_waits_for_execution_finally_before_final_native_cleanup():
    async def scenario():
        flow = runner()
        events = []
        stopped = asyncio.Event()

        async def execution():
            await stopped.wait()
            await asyncio.sleep(0)
            events.append("execution_finished")

        async def stop(**kwargs):
            events.append("stop")
            stopped.set()

        flow._execution_task = asyncio.create_task(execution())
        flow.maafw.stop_task.side_effect = stop
        flow.maafw.force_shutdown.side_effect = lambda: events.append("shutdown")
        await flow.close_runtime()
        assert events == ["stop", "execution_finished", "shutdown"]
        assert flow._shutdown_requested

    asyncio.run(scenario())


def test_runner_cleanup_can_retry_after_failure():
    async def scenario():
        flow = runner()
        flow.maafw.stop_task.side_effect = [TimeoutError("busy"), None]
        try:
            await flow.stop_task()
        except TimeoutError:
            pass
        else:
            raise AssertionError("cleanup failure was lost")
        await flow.stop_task()
        assert flow.maafw.stop_task.await_count == 2

    asyncio.run(scenario())


def test_completed_stop_reclaims_objects_published_by_a_late_initializer():
    async def scenario():
        flow = runner()
        await flow.stop_task(manual=True)
        flow.maafw.has_active_runtime.return_value = True
        await flow.stop_task(post_stop=False)
        assert flow.maafw.stop_task.await_count == 2
        assert flow.maafw.stop_task.await_args.kwargs == {"post_stop": False}

    asyncio.run(scenario())


def test_stopping_failed_adb_connection_does_not_launch_emulator():
    async def scenario():
        flow = runner()
        entered, release = asyncio.Event(), asyncio.Event()
        flow._get_controller_type = Mock(return_value="adb")
        flow._get_controller_name = Mock(return_value="Device")
        flow._auto_find_adb_device = AsyncMock(return_value=None)

        async def connect(*args):
            entered.set()
            await release.wait()
            return False

        flow.maafw.connect_adb = AsyncMock(side_effect=connect)
        config = {"controller_type": "Device", "Device": {
            "adb_path": "fake-adb", "address": "fake-device",
            "emulator_path": "must-not-launch", "wait_time": 0,
        }}
        connecting = asyncio.create_task(flow._connect_adb_controller(config))
        await entered.wait()
        await flow.stop_task(manual=True)
        release.set()
        assert not await connecting
        flow._start_process.assert_not_called()
        flow.maafw.connect_adb.assert_awaited_once()

    asyncio.run(scenario())


def test_poll_does_not_make_final_connection_after_stop_during_sleep():
    async def scenario():
        flow = runner()
        connect = AsyncMock(return_value=False)

        async def stopped_during_sleep(*args):
            flow.need_stop = True

        with patch("app.core.runner.task_flow.asyncio.sleep", stopped_during_sleep):
            assert not await flow._poll_connect(1, "waiting", connect)
        connect.assert_awaited_once()

    asyncio.run(scenario())


def test_monitor_close_waits_for_inflight_connection_before_final_cleanup():
    from app.core.runner.monitor_task import MonitorTask

    async def scenario():
        flow = runner()
        entered, release = asyncio.Event(), asyncio.Event()
        events = []

        async def connect(*args):
            entered.set()
            await release.wait()
            events.append("connection_finished")
            return False

        async def stop(**kwargs):
            events.append("stop")
            release.set()

        flow.connect_device.side_effect = connect
        flow.maafw.stop_task.side_effect = stop
        flow.maafw.force_shutdown.side_effect = lambda: events.append("native_closed")
        connecting = asyncio.create_task(MonitorTask._connect(flow))
        await entered.wait()
        await flow.close_runtime()
        await connecting
        assert events == ["stop", "connection_finished", "native_closed"]
        assert flow._execution_task is None

    asyncio.run(scenario())


def test_post_action_close_signal_is_emitted_after_native_cleanup():
    async def scenario():
        flow = runner()
        events = []
        flow.close_requested.connect(lambda: events.append("close_requested"))
        flow._handle_post_action = flow._close_software

        def no_tasks():
            flow._tasks_started = True
            return []

        async def stop(**kwargs):
            events.append("native_cleanup")

        flow._collect_tasks_to_run = Mock(side_effect=lambda **kwargs: no_tasks())
        flow.maafw.stop_task.side_effect = stop
        with patch("app.core.runner.task_flow.send_notice"), patch(
            "app.core.runner.task_flow.QTimer.singleShot"
        ):
            await flow.run_tasks_flow()
        assert events == ["native_cleanup", "close_requested"]
        flow._wait_for_notice_delivery.assert_awaited_once()

    asyncio.run(scenario())


def test_plugin_does_not_initialize_after_preflight_cleanup_failure():
    async def scenario():
        flow = runner()
        flow.maafw.stop_task.side_effect = [TimeoutError("busy"), None]
        with pytest.raises(TimeoutError, match="busy"):
            await flow.run_pipeline_entry("Node")
        flow.load_resources.assert_not_awaited()
        flow.maafw.run_task.assert_not_awaited()
        assert not flow.is_running and flow._execution_task is None

    asyncio.run(scenario())


def test_plugin_cleanup_failure_does_not_return_success():
    async def scenario():
        flow = runner()
        flow.maafw.stop_task.side_effect = [None, TimeoutError("busy")]
        with patch("app.core.runner.task_flow.cfg.get", return_value=False):
            with pytest.raises(TimeoutError, match="busy"):
                await flow.run_pipeline_entry("Node")
        flow.maafw.run_task.assert_awaited_once()
        assert not flow.is_running and flow._execution_task is None

    asyncio.run(scenario())
