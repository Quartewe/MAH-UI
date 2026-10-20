"""S1a pure CLI/protocol/dispatcher and fixed socket models. No application import."""
import ast
import asyncio
import builtins
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mfw_cli import StartupOptions, build_startup_argv, parse_startup_cli
from app.ipc.protocol import (IpcCommand, IpcRequest, IpcResponse, IpcStatus, IpcProtocolError, encode_request, decode_request)
from app.core.service.app_command_dispatcher import AppCommandDispatcher
from app.utils.single_instance import route_existing_instance, startup_request
from app.utils.startup_strategy import decide_reuse_existing_command, ReuseExistingCommand

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("argv", [["-c", "example", "-d"], ["--config=example", "--direct-run"], ["--config-id=example", "--direct-run"]])
def test_cli_legacy_and_current_run_flags(argv):
    options, qt, _ = parse_startup_cli(argv)
    assert options.config_id == "example" and options.direct_run
    assert qt == []


def test_cli_schedule_roundtrip_and_qt_separator():
    expected = StartupOptions(config_id="a b", direct_run=True, reuse_existing=True, schedule_id="sched_1")
    options, qt, _ = parse_startup_cli(build_startup_argv(expected) + ["--", "-platform", "offscreen"])
    assert options == expected and qt == ["-platform", "offscreen"]


@pytest.mark.parametrize("config,direct,command", [(None, False, IpcCommand.ACTIVATE), ("a", False, IpcCommand.SWITCH_CONFIG), ("a", True, IpcCommand.RUN)])
def test_reuse_does_not_imply_run(config, direct, command):
    assert startup_request(StartupOptions(config_id=config, direct_run=direct)).command == command


def test_protocol_roundtrip_and_limits():
    request = IpcRequest(IpcCommand.RUN, {"config_id": "a"})
    assert decode_request(encode_request(request)) == request
    with pytest.raises(IpcProtocolError):
        decode_request(b"{" + b"x" * 70000)


def test_restart_uses_graceful_request_and_wait_only():
    guard = SimpleNamespace(send_command=Mock(return_value=SimpleNamespace(succeeded=True)), wait_and_acquire=Mock(return_value=True))
    assert route_existing_instance(guard, StartupOptions(force_restart=True))
    assert guard.send_command.call_args.args[0].command == IpcCommand.SHUTDOWN
    guard.wait_and_acquire.assert_called_once()


def test_restart_failure_is_reported():
    guard = SimpleNamespace(send_command=Mock(return_value=SimpleNamespace(succeeded=False, code="busy")), wait_and_acquire=Mock())
    with pytest.raises(RuntimeError, match="restart"):
        route_existing_instance(guard, StartupOptions(force_restart=True))
    guard.wait_and_acquire.assert_not_called()


def test_legacy_lock_failure_releases_normalized_lock_without_starting_server():
    from app.utils.single_instance import SingleInstanceGuard
    guard = SingleInstanceGuard.__new__(SingleInstanceGuard)
    guard._owns_lock = False
    guard._lock = SimpleNamespace(acquire=Mock(return_value=True), release=Mock())
    guard._legacy_lock = SimpleNamespace(acquire=Mock(return_value=False), release=Mock())
    assert not guard.acquire()
    guard._lock.release.assert_called_once()
    with pytest.raises(RuntimeError, match="primary lock"):
        guard.start_activation_server(Mock())


def fixture_dispatcher():
    coordinator = SimpleNamespace(config=SimpleNamespace(current_config_id="a", get_config=lambda key: object() if key in {"a", "b"} else None),
        run_manager=SimpleNamespace(is_running=False), task_runner=SimpleNamespace(_execution_task=None), select_config=Mock(return_value=True),
        run_tasks_flow=AsyncMock(), stop_task=AsyncMock(), schedule_service=SimpleNamespace(submit_system_trigger=Mock(return_value=True)))
    window = SimpleNamespace(service_coordinator=coordinator, showNormal=Mock(), raise_=Mock(), activateWindow=Mock(), close=Mock())
    dispatcher = AppCommandDispatcher(asyncio.get_running_loop())
    dispatcher.attach_window(window)
    return dispatcher, coordinator, window


def test_dispatcher_runs_once_and_releases_reservation():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        request = IpcRequest(IpcCommand.RUN, {"config_id": "b"})
        assert dispatcher.submit(request).status == IpcStatus.ACCEPTED
        assert dispatcher.submit(request).status == IpcStatus.ACCEPTED
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN)).status == IpcStatus.BUSY
        await dispatcher._run_task
        coordinator.run_tasks_flow.assert_awaited_once()
        assert not dispatcher._reserved
    asyncio.run(scenario())


def test_running_flow_does_not_block_stop_or_window_close():
    async def scenario():
        dispatcher, coordinator, window = fixture_dispatcher()
        running = asyncio.Event()
        finish = asyncio.Event()
        async def flow():
            coordinator.run_manager.is_running = True
            coordinator.task_runner._execution_task = asyncio.current_task()
            running.set()
            await finish.wait()
            coordinator.run_manager.is_running = False
        async def stop(**kwargs):
            assert kwargs == {"manual": True}
            finish.set()
        coordinator.run_tasks_flow = flow
        coordinator.stop_task = stop
        dispatcher.submit(IpcRequest(IpcCommand.RUN))
        await running.wait()
        assert dispatcher.submit(IpcRequest(IpcCommand.STOP)).status == IpcStatus.ACCEPTED
        await dispatcher._control_task
        await dispatcher._run_task
        assert dispatcher.submit(IpcRequest(IpcCommand.SHUTDOWN)).status == IpcStatus.ACCEPTED
        window.close.assert_called_once()
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN)).status == IpcStatus.BUSY
    asyncio.run(scenario())


def test_force_reuse_waits_for_existing_flow_before_new_run():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        started, finish = asyncio.Event(), asyncio.Event()
        events = []
        async def first():
            coordinator.run_manager.is_running = True
            coordinator.task_runner._execution_task = asyncio.current_task()
            started.set()
            await finish.wait()
            events.append("finished")
            coordinator.run_manager.is_running = False
        async def stop(**kwargs):
            events.append("stop")
            finish.set()
        coordinator.run_tasks_flow = first
        coordinator.stop_task = stop
        dispatcher.submit(IpcRequest(IpcCommand.RUN))
        await started.wait()
        coordinator.run_tasks_flow = AsyncMock(side_effect=lambda: events.append("new"))
        result = dispatcher.submit(IpcRequest(IpcCommand.RUN, {"config_id": "b", "force_restart": True}))
        assert result.status == IpcStatus.ACCEPTED
        await dispatcher._run_task
        assert events == ["stop", "finished", "new"]
    asyncio.run(scenario())


def test_busy_manual_but_scheduled_request_uses_queue():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        coordinator.run_manager.is_running = True
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN)).status == IpcStatus.BUSY
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN, {"schedule_id": "sched_1"})).status == IpcStatus.ACCEPTED
        coordinator.schedule_service.submit_system_trigger.assert_called_once_with("sched_1", None)
    asyncio.run(scenario())


def test_failed_run_releases_reservation_and_invalid_config_not_run():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN, {"config_id": "missing"})).status == IpcStatus.NOT_FOUND
        coordinator.run_tasks_flow.side_effect = RuntimeError("fake")
        dispatcher.submit(IpcRequest(IpcCommand.RUN))
        await dispatcher._run_task
        assert not dispatcher._reserved
    asyncio.run(scenario())


def test_main_only_defines_startup_before_entry_guard():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    for node in tree.body:
        assert isinstance(node, (ast.Expr, ast.Import, ast.ImportFrom, ast.FunctionDef, ast.If))
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [n.name for n in node.names] if isinstance(node, ast.Import) else [node.module]
            assert not any(name.startswith(("app.", "maa", "PySide")) for name in names)
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run")
    first_runtime = next(n.lineno for n in ast.walk(run) if isinstance(n, ast.ImportFrom) and n.module == "app.view.main_window.main_window")
    forwarding = next(n.lineno for n in ast.walk(run) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "route_existing_instance")
    assert forwarding < first_runtime


def test_local_client_only_uses_fixed_socket(monkeypatch):
    from app.ipc.local_client import LocalIpcClient
    from app.ipc.protocol import encode_response
    request = IpcRequest(IpcCommand.ACTIVATE)
    response = encode_response(IpcResponse.ok(request))
    socket = SimpleNamespace(bytesAvailable=Mock(return_value=0), bytesToWrite=Mock(return_value=1), connectToServer=Mock(), waitForConnected=Mock(return_value=True), write=Mock(), flush=Mock(),
        waitForBytesWritten=Mock(return_value=True), waitForReadyRead=Mock(return_value=True), readAll=Mock(return_value=response), disconnectFromServer=Mock())
    qt = ModuleType("PySide6.QtNetwork")
    qt.QLocalSocket = Mock(return_value=socket)
    import sys
    monkeypatch.setitem(sys.modules, "PySide6", ModuleType("PySide6"))
    monkeypatch.setitem(sys.modules, "PySide6.QtNetwork", qt)
    assert LocalIpcClient("fixed-model").send_command(request).succeeded
    socket.disconnectFromServer.assert_called_once()


def test_not_ready_run_is_busy_and_startup_waits_for_ready():
    async def scenario():
        dispatcher, coordinator, window = fixture_dispatcher()
        dispatcher._startup_ready = False
        assert dispatcher.submit(IpcRequest(IpcCommand.RUN)).status == IpcStatus.BUSY
        request = IpcRequest(IpcCommand.RUN)
        assert dispatcher.submit_startup(request).status == IpcStatus.ACCEPTED
        coordinator.run_tasks_flow.assert_not_awaited()
        dispatcher.set_ready()
        await dispatcher._run_task
        coordinator.run_tasks_flow.assert_awaited_once()
    asyncio.run(scenario())


def test_stop_cancels_reserved_run_before_config_switch():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        request = IpcRequest(IpcCommand.RUN, {"config_id": "b"})
        dispatcher.submit(request)
        # Exercise stop before the submitted coroutine gets CPU.
        await dispatcher._stop()
        coordinator.select_config.assert_not_called()
        coordinator.run_tasks_flow.assert_not_awaited()
        assert not dispatcher.run_reserved
    asyncio.run(scenario())


def test_close_stops_and_awaits_the_fixed_flow():
    async def scenario():
        dispatcher, coordinator, _ = fixture_dispatcher()
        started, finish = asyncio.Event(), asyncio.Event()
        async def flow():
            coordinator.task_runner._execution_task = asyncio.current_task()
            coordinator.run_manager.is_running = True
            started.set()
            await finish.wait()
            coordinator.run_manager.is_running = False
        async def stop(**kwargs):
            finish.set()
        coordinator.run_tasks_flow, coordinator.stop_task = flow, stop
        dispatcher.submit(IpcRequest(IpcCommand.RUN))
        await started.wait()
        await dispatcher.close()
        assert dispatcher._run_task.done()
    asyncio.run(scenario())


def test_schedule_cannot_silently_activate_without_reuse():
    guard = SimpleNamespace(send_command=Mock())
    with pytest.raises(RuntimeError, match="Schedule requires"):
        route_existing_instance(guard, StartupOptions(direct_run=True, schedule_id="sched_a"))
    guard.send_command.assert_not_called()


def test_local_server_dispatch_uses_fixed_sockets_only(monkeypatch):
    import sys
    from app.ipc.protocol import encode_response, decode_response
    class FakeQObject:
        def __init__(self, *args):
            pass
    qt = ModuleType("PySide6.QtCore")
    qt.QObject = FakeQObject
    monkeypatch.setitem(sys.modules, "PySide6", ModuleType("PySide6"))
    monkeypatch.setitem(sys.modules, "PySide6.QtCore", qt)
    # No QLocalServer constructor/start is used: only the transport parser.
    from app.ipc.local_server import LocalIpcServer
    server = LocalIpcServer("fixed")
    request = IpcRequest(IpcCommand.STATUS)
    handler = Mock(return_value=IpcResponse.ok(request))
    server.set_command_handler(handler)
    socket = SimpleNamespace(readAll=Mock(return_value=encode_request(request)), write=Mock(),
        flush=Mock(), waitForBytesWritten=Mock(), disconnectFromServer=Mock())
    # SimpleNamespace is unhashable; this fixed object represents a socket key.
    class FakeSocket:
        pass
    fixed = FakeSocket()
    fixed.__dict__.update(vars(socket))
    server._buffers[fixed] = bytearray()
    server._consume(fixed)
    handler.assert_called_once_with(request)
    assert decode_response(fixed.write.call_args.args[0]).succeeded
    fixed.disconnectFromServer.assert_called_once()


def test_later_schedule_trigger_forwards_while_first_gui_remains_alive():
    from app.utils.single_instance import SingleInstanceGuard
    secondary = SingleInstanceGuard.__new__(SingleInstanceGuard)
    secondary._owns_lock = False
    secondary._lock = SimpleNamespace(acquire=Mock(return_value=False), release=Mock())
    secondary._legacy_lock = None
    secondary.send_command = Mock(side_effect=lambda request: IpcResponse.ok(request, status=IpcStatus.ACCEPTED))
    secondary.wait_and_acquire = Mock()
    # The fixed lock remains owned by the first GUI for both later OS triggers.
    for _ in range(2):
        assert not secondary.acquire()
        assert not route_existing_instance(
            secondary, StartupOptions(config_id="b", schedule_id="sched_b", direct_run=True, reuse_existing=True)
        )
    requests = [call.args[0] for call in secondary.send_command.call_args_list]
    assert len(requests) == 2
    assert all(request.command == IpcCommand.RUN and request.params["schedule_id"] == "sched_b" for request in requests)
    assert requests[0].request_id != requests[1].request_id
    secondary.wait_and_acquire.assert_not_called()
    assert not secondary._owns_lock


def startup_window_method(name):
    """Extract only the named method; do not import MainWindow or Qt/native."""
    source = ast.parse((ROOT / "app/view/main_window/main_window.py").read_text(encoding="utf-8"))
    window = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    method = next(node for node in window.body if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = {"logger": Mock()}
    exec(compile(ast.Module(body=[method], type_ignores=[]), "<fixed-startup-window>", "exec"), namespace)
    return namespace[name]


@pytest.mark.parametrize("scheduled", [False, True])
def test_cold_config_precedes_updater_and_run_waits_for_ready(scheduled):
    async def scenario():
        events = []
        dispatcher, coordinator, window = fixture_dispatcher()
        dispatcher._startup_ready = False
        coordinator.schedule_service.find_schedule = Mock(return_value=SimpleNamespace(config_id="b", enabled=True))
        def select(config_id):
            coordinator.config.current_config_id = config_id
            events.append(("select", config_id))
            return True
        async def run():
            events.append(("run", coordinator.config.current_config_id))
        coordinator.select_config = Mock(side_effect=select)
        coordinator.run_tasks_flow = run
        window._cli_switch_config_id = "b"
        window._cli_schedule_id = "sched_b" if scheduled else None
        window._startup_config_error = ""
        startup_window_method("_apply_cli_switch_config")(window)
        # A fixed updater reads the selected interface/config at construction.
        updater = SimpleNamespace(config_id=coordinator.config.current_config_id)
        events.append(("update", updater.config_id))
        assert events == [("select", "b"), ("update", "b")]
        assert not window._startup_config_error
        pending = []
        def submit_schedule(entry_id, triggered_at):
            assert entry_id == "sched_b"
            pending.append(asyncio.create_task(run()))
            return True
        coordinator.schedule_service.submit_system_trigger = submit_schedule
        request = startup_request(StartupOptions(config_id="b", direct_run=True, schedule_id=window._cli_schedule_id))
        events.append(("ready", "b"))
        dispatcher.set_ready()
        assert dispatcher.submit_startup(request).status == IpcStatus.ACCEPTED
        if scheduled:
            await asyncio.gather(*pending)
        else:
            await dispatcher._run_task
        assert events.index(("update", "b")) < events.index(("ready", "b")) < events.index(("run", "b"))
    asyncio.run(scenario())


@pytest.mark.parametrize("config_id,schedule_id,entry,expected", [
    ("missing", None, None, "config_not_found"),
    ("b", "unknown", None, "schedule_not_found"),
    ("b", "sched_b", SimpleNamespace(config_id="b", enabled=False), "schedule_disabled"),
    ("a", "sched_b", SimpleNamespace(config_id="b", enabled=True), "schedule_config_mismatch"),
    ("missing", "sched_b", SimpleNamespace(config_id="missing", enabled=True), "config_not_found"),
])
def test_invalid_cold_target_never_selects_or_submits_run(config_id, schedule_id, entry, expected):
    coordinator = SimpleNamespace(
        config=SimpleNamespace(get_config=lambda key: object() if key in ("a", "b") else None),
        schedule_service=SimpleNamespace(find_schedule=Mock(return_value=entry)), select_config=Mock(),
    )
    window = SimpleNamespace(service_coordinator=coordinator, _cli_switch_config_id=config_id,
        _cli_schedule_id=schedule_id, _startup_config_error="", _mark_startup_commands_ready=Mock(),
        _startup_command_submitter=Mock())
    startup_window_method("_apply_cli_switch_config")(window)
    assert window._startup_config_error == expected
    coordinator.select_config.assert_not_called()
    # The error branch exits before any Qt timer or runner call is needed.
    startup_window_method("_schedule_auto_run")(window)
    window._startup_command_submitter.assert_not_called()


def test_main_passes_target_and_window_selects_before_configuration_bound_ui():
    main = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    constructor = next(node for node in ast.walk(main) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Name) and node.func.id == "MainWindow")
    keywords = {arg.arg: ast.unparse(arg.value) for arg in constructor.keywords}
    assert keywords["switch_config_id"] == "args.config_id"
    assert keywords["startup_schedule_id"] == "args.schedule_id"
    source = ast.parse((ROOT / "app/view/main_window/main_window.py").read_text(encoding="utf-8"))
    window = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    initializer = next(node for node in window.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
    calls = [node for node in ast.walk(initializer) if isinstance(node, ast.Call)]
    prepare = next(node.lineno for node in calls if isinstance(node.func, ast.Attribute) and node.func.attr == "_apply_cli_switch_config")
    setting = next(node.lineno for node in calls if isinstance(node.func, ast.Name) and node.func.id == "SettingInterface")
    task_ui = next(node.lineno for node in calls if isinstance(node.func, ast.Name) and node.func.id == "TaskInterface")
    assert prepare < task_ui < setting
