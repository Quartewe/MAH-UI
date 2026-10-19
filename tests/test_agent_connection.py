"""AST-isolated R2 tests: no app/Qt/Maa imports, processes, devices or real waits.

Only the named method bodies and enum are compiled. Every native/process/path
boundary is a pure fake; the repository conftest command guard is also required.
"""
import ast
import asyncio
import builtins
import copy
from concurrent.futures import Future
from contextlib import nullcontext
from enum import Enum
from pathlib import Path, PureWindowsPath
from threading import Condition, RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
MAAFW_SOURCE = ROOT / "app/core/runner/maafw.py"
FLOW_SOURCE = ROOT / "app/core/runner/task_flow.py"


def extracted_class(path, owner_name, names, namespace):
    owner = next(node for node in ast.parse(path.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == owner_name)
    methods = [node for node in owner.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert {node.name for node in methods} == names
    # No application imports, base classes, constructors, signals or decorators
    # other than the selected staticmethod are evaluated.
    probe = ast.ClassDef(name=owner_name, bases=[], keywords=[], body=methods, decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[probe], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[owner_name]


class MemoryPath(PureWindowsPath):
    @classmethod
    def cwd(cls):
        return cls("C:/r2-memory-project")

    def exists(self):
        return True  # Exercise the existing _internal environment adaptation.

    def resolve(self):
        return self


@pytest.fixture
def runtime():
    namespace = {"Enum": Enum}
    error = next(node for node in ast.parse(MAAFW_SOURCE.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == "MaaFWError")
    exec(compile(ast.Module(body=[error], type_ignores=[]), str(MAAFW_SOURCE), "exec"), namespace)
    client = SimpleNamespace(
        identifier="fake-socket", register_sink=Mock(return_value=True),
        bind=Mock(return_value=True), set_timeout=Mock(return_value=True),
        connect=Mock(return_value=True), disconnect=Mock(return_value=True), connected=False,
    )
    process = SimpleNamespace(poll=Mock(return_value=None), terminate=Mock(),
                              kill=Mock(), wait=Mock(return_value=0))
    process_api = SimpleNamespace(
        Popen=Mock(return_value=process), PIPE=-1, STDOUT=-2,
        STARTUPINFO=lambda: SimpleNamespace(dwFlags=0, wShowWindow=0),
        STARTF_USESHOWWINDOW=1, CREATE_NO_WINDOW=0x08000000,
        TimeoutExpired=type("FakeTimeoutExpired", (Exception,), {}),
    )
    logger = SimpleNamespace(debug=Mock(), info=Mock(), warning=Mock(), error=Mock())
    local_imports = {
        "os": SimpleNamespace(name="nt", pathsep=";", environ={"PATH": "C:/fake-bin", "PYTHONPATH": ""}),
        "sys": SimpleNamespace(frozen=False),
    }

    def fake_import(name, *args, **kwargs):
        if name not in local_imports:
            raise AssertionError("Unexpected import in extracted R2 methods: " + name)
        return local_imports[name]

    namespace.update(
        AgentClient=Mock(return_value=client), Path=MemoryPath, subprocess=process_api,
        time=SimpleNamespace(sleep=Mock()), logger=logger, Future=Future,
        asyncify=lambda method: method,
        screencap_guard=nullcontext, __builtins__={**vars(builtins), "__import__": fake_import},
    )
    fw_type = extracted_class(MAAFW_SOURCE, "MaaFW", {
        "_coerce_timeout_seconds", "_resolve_agent_connect_timeout_ms", "_init_agent",
        "_cleanup_runtime", "_teardown_agent", "run_task",
    }, namespace)
    fw_type.DEFAULT_AGENT_CONNECT_TIMEOUT_SECONDS = 30
    fw_type.AGENT_TERMINATE_TIMEOUT_SECONDS = 5
    fw = fw_type()
    fw.agent = fw.agent_thread = fw.agent_output_thread = None
    fw.resource = SimpleNamespace(clear=Mock(return_value=True))
    fw.controller = object()
    fw.tasker = SimpleNamespace(running=False, stopping=False, post_stop=Mock(), inited=True,
                               set_save_draw=Mock(), post_task=Mock(return_value=SimpleNamespace(
                                   wait=Mock(return_value=SimpleNamespace(succeeded=True)))))
    fw._init_tasker = Mock(return_value=fw.tasker)
    fw._lifecycle_operation = nullcontext
    fw.agent_data_raw = None
    fw.agent_connection_timeout_seconds = None
    fw._last_agent_connect_timeout_seconds = None
    fw._send_custom_info = Mock()
    fw._watch_agent_output = Mock()
    fw._wait_for_tasker_idle = Mock()
    fw._deactivate_controller = Mock()
    fw._lifecycle_lock = RLock()
    fw._cleanup_condition = Condition()
    fw._cleanup_in_progress = False
    fw._cleanup_future = None
    return SimpleNamespace(fw=fw, client=client, process=process, process_api=process_api,
                           logger=logger, namespace=namespace, errors=namespace["MaaFWError"])


@pytest.mark.parametrize("controller,agent,expected", [
    (None, None, 30000), (None, 7, 7000), ("9", 7, 9000),
    (0, 7, 7000), ("invalid", "8", 8000), ([], 0, 30000),
    (None, "invalid", 30000), (-1, 7, None), (0, -2, None),
    (4, -1, 4000), (float("inf"), 3, 3000),
])
def test_timeout_priority_seconds_and_unlimited(runtime, controller, agent, expected):
    runtime.fw.agent_connection_timeout_seconds = controller
    assert runtime.fw._resolve_agent_connect_timeout_ms({"timeout": agent}) == expected


@pytest.mark.parametrize("as_list", [False, True])
def test_existing_single_agent_launch_and_timeout_units(runtime, as_list):
    fw = runtime.fw
    config = {"child_exec": "python.exe", "child_args": ["{PROJECT_DIR}/agent/main.py"], "timeout": 7}
    raw = [config, {"child_exec": "ignored.exe"}] if as_list else config
    fw.agent_data_raw = raw
    assert fw._init_agent(raw)
    runtime.client.set_timeout.assert_called_once_with(7000)
    runtime.process_api.Popen.assert_called_once()
    args, kwargs = runtime.process_api.Popen.call_args
    assert args[0] == ["python.exe", "-u", "-X", "utf8",
                       "C:\\r2-memory-project/agent/main.py", "fake-socket"]
    assert kwargs["encoding"] == "utf-8" and kwargs["errors"] == "replace"
    assert kwargs["env"]["PYTHONUTF8"] == "1"
    assert "C:\\r2-memory-project\\_internal" in kwargs["env"]["PYTHONPATH"]
    assert fw.agent is runtime.client and fw.agent_thread is runtime.process
    assert fw._last_agent_connect_timeout_seconds == 7


@pytest.mark.parametrize("timeout,error", [
    (3, "AGENT_CONNECTION_TIMEOUT"), (-1, "AGENT_CONNECTION_FAILED"),
])
def test_connection_failure_retains_owned_objects_and_disconnects(runtime, timeout, error):
    fw = runtime.fw
    fw.agent_connection_timeout_seconds = timeout
    runtime.client.connect.return_value = False
    runtime.client.disconnect.side_effect = RuntimeError("fake disconnect failure")
    assert not fw._init_agent({"child_exec": "fake-agent.exe"})
    fw._send_custom_info.assert_called_once_with(getattr(runtime.errors, error))
    runtime.client.disconnect.assert_called_once()
    assert fw.agent is runtime.client and fw.agent_thread is runtime.process
    runtime.process.terminate.assert_not_called()
    runtime.process.wait.assert_not_called()
    if timeout < 0:
        runtime.client.set_timeout.assert_not_called()
        assert fw._last_agent_connect_timeout_seconds is None
    else:
        runtime.client.set_timeout.assert_called_once_with(3000)


def test_rejected_timeout_setting_is_logged_as_in_upstream(runtime):
    runtime.client.set_timeout.return_value = False
    assert runtime.fw._init_agent({"child_exec": "fake-agent.exe"})
    runtime.logger.warning.assert_called_once_with("设置 agent 连接超时失败 (%sms)", 30000)
    runtime.client.connect.assert_called_once()


def test_disconnected_agent_is_not_reused_or_launched_twice(runtime):
    config = {"child_exec": "fake-agent.exe"}
    runtime.client.connect.return_value = False
    assert runtime.fw._init_agent(config) is False
    assert runtime.fw._init_agent(config) is False
    runtime.process_api.Popen.assert_called_once()
    runtime.client.connect.assert_called_once()
    assert runtime.fw.agent is runtime.client
    assert runtime.fw.agent_thread is runtime.process


def test_connected_agent_is_reused_without_another_launch(runtime):
    runtime.fw.agent = runtime.client
    runtime.client.connected = True
    assert runtime.fw._init_agent({"child_exec": "fake-agent.exe"}) is True
    runtime.process_api.Popen.assert_not_called()
    runtime.client.connect.assert_not_called()


@pytest.mark.parametrize("raw,error", [
    (None, "AGENT_CONFIG_MISSING"), ({}, "AGENT_CONFIG_MISSING"),
    ([], "AGENT_CONFIG_EMPTY_LIST"), (["invalid"], "AGENT_CONFIG_INVALID"),
    ("invalid", "AGENT_CONFIG_INVALID"), ({"timeout": 5}, "AGENT_CHILD_EXEC_MISSING"),
])
def test_invalid_configuration_emits_specific_error_without_process(runtime, raw, error):
    assert not runtime.fw._init_agent(raw)
    runtime.fw._send_custom_info.assert_called_once_with(getattr(runtime.errors, error))
    runtime.process_api.Popen.assert_not_called()
    runtime.client.connect.assert_not_called()


@pytest.mark.parametrize("immediate_exit", [False, True])
def test_process_start_failure_never_connects_and_retains_created_handles(runtime, immediate_exit):
    if immediate_exit:
        runtime.process.poll.return_value = 23
    else:
        runtime.process_api.Popen.side_effect = OSError("fake launch failure")
    assert not runtime.fw._init_agent({"child_exec": "fake-agent.exe"})
    runtime.fw._send_custom_info.assert_called_once_with(runtime.errors.AGENT_START_FAILED)
    runtime.client.connect.assert_not_called()
    assert runtime.fw.agent is runtime.client
    assert runtime.fw.agent_thread is (runtime.process if immediate_exit else None)


def test_successful_cleanup_resets_timeout_but_failure_keeps_retry_state(runtime):
    fw = runtime.fw
    fw.agent_connection_timeout_seconds = 4
    assert fw._init_agent({"child_exec": "fake-agent.exe"})
    runtime.client.connected = True
    with pytest.raises(RuntimeError, match="still connected"):
        fw._cleanup_runtime(post_stop=False)
    assert fw.agent is runtime.client and fw.agent_thread is runtime.process
    assert fw.agent_connection_timeout_seconds == 4
    assert fw._last_agent_connect_timeout_seconds == 4
    runtime.client.connected = False
    fw._cleanup_runtime(post_stop=False)
    assert fw.agent is None and fw.agent_thread is None
    assert fw.agent_connection_timeout_seconds is None
    assert fw._last_agent_connect_timeout_seconds is None


def flow_probe(runtime):
    namespace = {"MaaFW": type(runtime.fw), "MaaFWError": runtime.errors,
                 "signalBus": SimpleNamespace(log_output=SimpleNamespace(emit=Mock())),
                 "logger": runtime.logger}
    flow_type = extracted_class(FLOW_SOURCE, "TaskFlowRunner", {
        "_apply_agent_and_custom_components", "_handle_maafw_custom_info",
    }, namespace)
    flow = flow_type()
    flow.maafw = runtime.fw
    flow.task_service = SimpleNamespace(interface={"agent": {"child_exec": "fake-agent.exe"}})
    flow.tr = lambda value: value
    return flow, namespace["signalBus"].log_output.emit


def test_controller_override_is_applied_and_cleared_without_custom_loading(runtime):
    flow, _ = flow_probe(runtime)
    assert flow._apply_agent_and_custom_components({"agent_timeout": "12"})
    assert runtime.fw.agent_connection_timeout_seconds == 12
    assert flow._apply_agent_and_custom_components({})
    assert runtime.fw.agent_connection_timeout_seconds is None


@pytest.mark.parametrize("interface", [{}, {"agent": None}, {"agent": []}, {"agent": {}}])
def test_optional_empty_agent_preserves_upstream_disabled_behavior(runtime, interface):
    flow, _ = flow_probe(runtime)
    flow.task_service.interface = interface
    assert flow._apply_agent_and_custom_components({})
    assert runtime.fw.run_task("FakeEntry") is True
    runtime.namespace["AgentClient"].assert_not_called()
    runtime.process_api.Popen.assert_not_called()
    runtime.fw.tasker.post_task.assert_called_once_with("FakeEntry", {})


def test_native_failure_reaches_task_loop_once_and_stops_following_tasks(runtime):
    # Compile only the actual task wrapper and its caller's task loop. The flow
    # constructor, startup, real stop/cleanup and post-run host actions are absent.
    notices = Mock()
    signals = SimpleNamespace(task_status_changed=SimpleNamespace(emit=Mock()))
    cfg = SimpleNamespace(save_screenshot=object(), get=Mock(return_value=False))
    local_imports = {"copy": copy, "app.core.utils.pipeline_helper": SimpleNamespace(
        _deep_merge_dict=lambda target, source: target.update(source))}

    def fake_import(name, *args, **kwargs):
        if name not in local_imports:
            raise AssertionError("Unexpected import in task wrapper: " + name)
        return local_imports[name]

    namespace = {"logger": runtime.logger, "cfg": cfg, "signalBus": signals,
                 "send_notice": notices, "NoticeTiming": SimpleNamespace(WHEN_TASK_FAILED="failed"),
                 "__builtins__": {**vars(builtins), "__import__": fake_import}}
    flow_type = extracted_class(FLOW_SOURCE, "TaskFlowRunner", {"run_task"}, namespace)
    flow = flow_type()
    tasks = [SimpleNamespace(item_id=name, name=name, is_checked=True) for name in ("first", "second")]
    flow.need_stop = flow._manual_stop = False
    flow._task_results = {}
    flow.task_service = SimpleNamespace(get_task=Mock(side_effect=lambda name: next(
        task for task in tasks if task.item_id == name)), get_task_execution_info=Mock(
            return_value={"entry": "FakeEntry", "pipeline_override": {}}))
    flow.maafw = SimpleNamespace(resource=object(), run_task=AsyncMock(return_value=False))
    flow._is_task_disabled = Mock(return_value=False)
    flow._resolve_speedrun_config = Mock(return_value={})
    flow._default_pipeline_override = {}
    flow._start_task_timeout = Mock()
    flow._stop_task_timeout = Mock()
    flow._record_speedrun_runtime = Mock()
    flow._get_notice_screenshot_bytes = AsyncMock(return_value=None)
    flow.stop_task = AsyncMock()
    flow.tr = lambda text: text

    owner = next(node for node in ast.parse(FLOW_SOURCE.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == "TaskFlowRunner")
    caller = next(node for node in owner.body
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_tasks_flow")
    loop = next(node for node in ast.walk(caller) if isinstance(node, ast.For)
                and isinstance(node.iter, ast.Name) and node.iter.id == "tasks_to_run")
    harness = ast.parse("async def task_loop(self, tasks_to_run, is_single_task_mode):\n    pass\n")
    harness.body[0].body = [loop]
    exec(compile(ast.fix_missing_locations(harness), str(FLOW_SOURCE), "exec"), namespace)
    asyncio.run(namespace["task_loop"](flow, tasks, False))

    assert flow._task_results == {"first": "failed"}
    assert signals.task_status_changed.emit.call_args_list == [
        (("first", "running"),), (("first", "failed"),)]
    flow.maafw.run_task.assert_awaited_once_with("FakeEntry", {}, False)
    flow._stop_task_timeout.assert_called_once()
    flow.stop_task.assert_awaited_once_with()
    flow._get_notice_screenshot_bytes.assert_awaited_once_with()
    notices.assert_called_once()
    flow._record_speedrun_runtime.assert_not_called()


@pytest.mark.parametrize("error,message", [
    ("AGENT_CONNECTION_TIMEOUT", "Agent connection timed out (6s)"),
    ("AGENT_CONFIG_MISSING", "Agent configuration is missing"),
    ("AGENT_CONFIG_EMPTY_LIST", "Agent configuration list is empty"),
    ("AGENT_CONFIG_INVALID", "Agent configuration is invalid"),
    ("AGENT_CHILD_EXEC_MISSING", "Agent child_exec is missing"),
    ("AGENT_START_FAILED", "Failed to start agent process"),
])
def test_agent_errors_reach_ui_diagnostic(runtime, error, message):
    flow, emit = flow_probe(runtime)
    runtime.fw._last_agent_connect_timeout_seconds = 6
    flow._handle_maafw_custom_info(getattr(runtime.errors, error).value)
    emit.assert_called_once_with("ERROR", message)


def test_normal_and_plugin_entries_pass_controller_configuration():
    owner = next(node for node in ast.parse(FLOW_SOURCE.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == "TaskFlowRunner")
    callers = {}
    for method in owner.body:
        if not isinstance(method, ast.AsyncFunctionDef):
            continue
        calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute)
                 and node.func.attr == "_apply_agent_and_custom_components"]
        if calls:
            callers[method.name] = [ast.unparse(call.args[0]) for call in calls]
    assert callers == {"run_tasks_flow": ["controller_cfg.task_option"],
                       "run_pipeline_entry": ["controller_cfg.task_option"]}
