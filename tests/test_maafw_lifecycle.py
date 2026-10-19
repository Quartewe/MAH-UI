import asyncio
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.runner.maafw import MaaFW
from app.utils.screencap_lock import screencap_guard


def pending(on_wait=lambda: None, succeeded=True):
    result = SimpleNamespace(succeeded=succeeded)
    result.wait = lambda: (on_wait(), result)[1]
    return result


def runtime():
    fw = MaaFW.__new__(MaaFW)
    fw._lifecycle_lock = threading.RLock()
    fw._cleanup_condition = threading.Condition()
    fw._cleanup_in_progress = False
    fw._cleanup_future = None
    fw._shutdown_requested = False
    fw.maa_controller_sink = None
    fw.controller = fw.resource = fw.tasker = fw.agent = None
    fw.agent_thread = fw.agent_output_thread = fw.agent_data_raw = None
    fw.TASKER_IDLE_POLL_INTERVAL_SECONDS = 0.001
    return fw


def objects(fw, events):
    fw.tasker = SimpleNamespace(
        post_stop=Mock(return_value=pending(lambda: events.append("stop"))),
        running=False, stopping=False,
    )
    fw.agent = SimpleNamespace(
        disconnect=Mock(side_effect=lambda: (events.append("agent"), True)[1]),
        connected=False,
    )
    fw.agent_thread = SimpleNamespace(
        poll=Mock(return_value=None),
        terminate=Mock(side_effect=lambda: events.append("terminate")),
        wait=Mock(side_effect=lambda **kw: (events.append("process_exit"), 0)[1]),
    )
    fw.controller = SimpleNamespace(
        post_inactive=Mock(return_value=pending(lambda: events.append("inactive")))
    )
    fw.resource = SimpleNamespace(
        clear=Mock(side_effect=lambda: (events.append("resource"), True)[1])
    )


def test_stop_disconnects_agent_before_releasing_bound_objects_and_is_idempotent():
    fw, events = runtime(), []
    objects(fw, events)
    fw._cleanup_runtime()
    fw._cleanup_runtime()
    assert events == ["stop", "agent", "terminate", "process_exit", "inactive", "resource"]
    assert not fw.has_active_runtime()


def test_natural_finish_has_no_additional_post_stop():
    fw, events = runtime(), []
    objects(fw, events)
    tasker = fw.tasker
    asyncio.run(fw.stop_task(post_stop=False))
    tasker.post_stop.assert_not_called()
    assert events == ["agent", "terminate", "process_exit", "inactive", "resource"]


def test_failed_controller_deactivation_retains_runtime_for_retry():
    fw, events = runtime(), []
    objects(fw, events)
    tasker, controller, resource = fw.tasker, fw.controller, fw.resource
    controller.post_inactive.return_value = pending(succeeded=False)
    with pytest.raises(RuntimeError, match="Controller deactivation failed"):
        fw._cleanup_runtime()
    assert fw.tasker is tasker and fw.controller is controller and fw.resource is resource
    resource.clear.assert_not_called()
    controller.post_inactive.return_value = pending()
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()
    resource.clear.assert_called_once_with()


def test_failed_resource_cleanup_retains_runtime_for_retry():
    fw, events = runtime(), []
    objects(fw, events)
    tasker, controller, resource = fw.tasker, fw.controller, fw.resource
    resource.clear.side_effect = None
    resource.clear.return_value = False
    with pytest.raises(RuntimeError, match="Resource cleanup failed"):
        fw._cleanup_runtime()
    assert fw.tasker is tasker and fw.controller is controller and fw.resource is resource
    resource.clear.return_value = True
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()
    assert resource.clear.call_count == 2


def test_stop_waits_until_both_running_and_stopping_are_false():
    fw, events = runtime(), []
    objects(fw, events)
    checked, idle = threading.Event(), threading.Event()

    class Tasker:
        post_stop = Mock(return_value=pending())
        running = False

        @property
        def stopping(self):
            checked.set()
            return not idle.is_set()

    fw.tasker = Tasker()
    with ThreadPoolExecutor(1) as pool:
        cleanup = pool.submit(fw._cleanup_runtime)
        assert checked.wait(1)
        assert events == []
        idle.set()
        cleanup.result(2)
    assert events[0] == "agent"


def test_idle_timeout_preserves_runtime_and_retry_cleans_it():
    fw, events = runtime(), []
    objects(fw, events)
    fw.TASKER_IDLE_TIMEOUT_SECONDS = 0
    fw.tasker.running = True
    with pytest.raises(TimeoutError):
        fw._cleanup_runtime()
    assert fw.has_active_runtime()
    assert events == ["stop"]
    fw.tasker.running = False
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()


def test_duplicate_cleanup_waits_for_the_same_round():
    fw, events = runtime(), []
    objects(fw, events)
    entered, release = threading.Event(), threading.Event()

    def wait_stop():
        entered.set()
        assert release.wait(2)

    tasker = fw.tasker
    tasker.post_stop.return_value = pending(wait_stop)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(fw._cleanup_runtime)
        assert entered.wait(1)
        second = pool.submit(fw._cleanup_runtime)
        assert not second.done()
        release.set()
        first.result(2)
        second.result(2)
    tasker.post_stop.assert_called_once_with()
    assert events.count("resource") == 1


def test_duplicate_cleanup_observes_the_original_failure():
    fw, events = runtime(), []
    objects(fw, events)
    entered, release = threading.Event(), threading.Event()

    def fail_when_released():
        entered.set()
        assert release.wait(2)
        raise RuntimeError("clear failed")

    fw.resource.clear = fail_when_released
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(fw._cleanup_runtime)
        assert entered.wait(1)
        second = pool.submit(fw._cleanup_runtime)
        assert not second.done()
        release.set()
        for result in (first, second):
            with pytest.raises(RuntimeError, match="clear failed"):
                result.result(2)


def test_connection_cannot_publish_until_cleanup_finishes():
    fw, events = runtime(), []
    objects(fw, events)
    entered, release, connected = (threading.Event() for _ in range(3))

    def wait_stop():
        entered.set()
        assert release.wait(2)

    fw.tasker.post_stop.return_value = pending(wait_stop)
    replacement = SimpleNamespace(
        post_connection=lambda: pending(connected.set), post_inactive=Mock(return_value=pending())
    )
    with ThreadPoolExecutor(2) as pool:
        cleanup = pool.submit(fw._cleanup_runtime)
        assert entered.wait(1)
        connection = pool.submit(fw._connect_controller, replacement, "failed")
        assert not connected.wait(0.05)
        release.set()
        cleanup.result(2)
        assert connection.result(2)
    assert fw.controller is replacement


def test_failed_connection_is_not_published_and_is_deactivated():
    fw = runtime()
    controller = SimpleNamespace(
        post_connection=lambda: pending(succeeded=False), post_inactive=Mock(return_value=pending())
    )
    assert not fw._connect_controller(controller, "failed")
    assert fw.controller is None
    controller.post_inactive.assert_called_once_with()


def test_cleanup_waits_for_screenshot_copy_before_deactivation():
    fw, events = runtime(), []
    objects(fw, events)
    entered = threading.Event()
    original = fw._teardown_agent
    fw._teardown_agent = lambda: (original(), entered.set())
    with ThreadPoolExecutor(1) as pool:
        with screencap_guard():
            cleanup = pool.submit(fw._cleanup_runtime)
            assert entered.wait(1)
            assert "inactive" not in events
        cleanup.result(2)
    assert events[-2:] == ["inactive", "resource"]


def test_shutdown_closes_runtime_against_late_initialization():
    fw = runtime()
    fw.force_shutdown()
    with pytest.raises(RuntimeError, match="shutting down"):
        with fw._lifecycle_operation():
            pytest.fail("late initialization was accepted")


def test_posted_task_wait_does_not_hold_the_lifecycle_lock():
    async def scenario():
        fw, events = runtime(), []
        objects(fw, events)
        started, stopped = threading.Event(), threading.Event()

        def wait_task():
            started.set()
            assert stopped.wait(2)

        fw.tasker.inited = True
        fw.tasker.bind = Mock()
        fw.tasker.set_save_draw = Mock()
        fw.tasker.post_task = Mock(return_value=pending(wait_task))
        fw.tasker.post_stop.return_value = pending(stopped.set)
        run = asyncio.create_task(fw.run_task("entry"))
        assert await asyncio.to_thread(started.wait, 1)
        await fw.stop_task()
        assert await run

    asyncio.run(scenario())


def test_failed_agent_disconnect_retains_bindings_for_retry():
    fw, events = runtime(), []
    objects(fw, events)
    agent = fw.agent
    agent.disconnect = Mock(return_value=False)
    agent.connected = True
    with pytest.raises(RuntimeError, match="still connected"):
        fw._cleanup_runtime()
    assert fw.agent is agent
    assert fw.controller is not None and fw.resource is not None
    assert events == ["stop"]
    agent.connected = False
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()


def test_agent_disconnect_exception_retains_bindings():
    fw, events = runtime(), []
    objects(fw, events)
    agent = fw.agent
    agent.disconnect.side_effect = RuntimeError("disconnect failed")
    with pytest.raises(RuntimeError, match="disconnect failed"):
        fw._cleanup_runtime()
    assert fw.agent is agent
    assert events == ["stop"]


def test_agent_kill_timeout_retains_process_and_native_objects_for_retry():
    fw, events = runtime(), []
    objects(fw, events)
    process = fw.agent_thread
    process.kill = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired("fake-agent", 5)
    with pytest.raises(subprocess.TimeoutExpired):
        fw._cleanup_runtime()
    process.kill.assert_called_once_with()
    assert fw.agent_thread is process
    assert fw.tasker is not None and fw.controller is not None and fw.resource is not None
    assert "inactive" not in events
    process.poll.return_value = 0
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()


def test_live_agent_output_thread_retains_native_objects_for_retry():
    fw, events = runtime(), []
    objects(fw, events)
    output = SimpleNamespace(join=Mock(), is_alive=Mock(return_value=True))
    fw.agent_output_thread = output
    with pytest.raises(TimeoutError, match="output thread"):
        fw._cleanup_runtime()
    assert fw.agent_output_thread is output
    assert "inactive" not in events
    output.is_alive.return_value = False
    fw._cleanup_runtime()
    assert not fw.has_active_runtime()
