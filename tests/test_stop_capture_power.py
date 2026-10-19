"""R5 method-level checks with fake power API, screenshots and filesystem.

Never imports TaskFlowRunner, ctypes, PIL, Maa, Qt or the application window.
Every filesystem operation and controller operation below uses a fixed model.
"""
import ast
import asyncio
import builtins
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock, call

import pytest


ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "app/core/runner/task_flow.py"
WINDOW = ROOT / "app/view/main_window/main_window.py"


def extracted(path, owner_name, names, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner_name)
    methods = [n for n in owner.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert {n.name for n in methods} == names
    def fixed_import(name, *args, **kwargs):
        if name == "ctypes":
            return namespace["fake_ctypes"]
        if name == "time":
            return time  # datetime.strftime's already-imported stdlib dependency
        raise AssertionError("Unexpected extracted-code import: " + name)
    namespace.update(__builtins__={**vars(builtins), "__import__": fixed_import})
    cls = ast.ClassDef(name=owner_name, bases=[], keywords=[], body=methods, decorator_list=[])
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(path), "exec"), namespace)
    return namespace[owner_name]


@pytest.fixture
def power():
    api = Mock(return_value=0x80000000)
    namespace = {"logger": Mock(), "sys": SimpleNamespace(platform="win32"),
                 "fake_ctypes": SimpleNamespace(windll=SimpleNamespace(kernel32=SimpleNamespace(SetThreadExecutionState=api)))}
    cls = extracted(FLOW, "TaskFlowRunner", {"_set_sleep_disabled", "_acquire_sleep", "_restore_sleep"}, namespace)
    runner = cls()
    runner._es_handle = None
    return SimpleNamespace(runner=runner, api=api, namespace=namespace)


def test_power_acquire_and_release_are_owned_and_idempotent(power):
    power.runner._restore_sleep()
    power.api.assert_not_called()
    power.runner._acquire_sleep()
    power.runner._acquire_sleep()
    assert power.api.call_args_list == [call(0x80000001)]
    power.runner._restore_sleep()
    power.runner._restore_sleep()
    assert power.api.call_args_list == [call(0x80000001), call(0x80000000)]
    assert power.runner._es_handle is None


def test_restore_keeps_preexisting_display_requirement(power):
    power.api.side_effect = [-2147483646, 0x80000001]
    power.runner._acquire_sleep()
    assert power.runner._es_handle == 0x80000002
    power.runner._restore_sleep()
    assert power.api.call_args_list[-1] == call(0x80000002)


@pytest.mark.parametrize("failure", [0, RuntimeError("fake power API failure")])
def test_failed_power_acquire_does_not_claim_ownership(power, failure):
    if isinstance(failure, Exception):
        power.api.side_effect = failure
    else:
        power.api.return_value = failure
    power.runner._acquire_sleep()
    assert power.runner._es_handle is None
    power.runner._restore_sleep()
    assert power.api.call_count == 1


def test_restore_failure_keeps_state_for_final_cleanup_retry(power):
    power.runner._es_handle = 0x80000000
    power.api.side_effect = [0, 0x80000001]
    power.runner._restore_sleep()
    assert power.runner._es_handle == 0x80000000
    power.runner._restore_sleep()
    assert power.runner._es_handle is None


def test_other_platform_does_not_import_or_call_power_api(power):
    power.namespace["sys"].platform = "linux"
    power.runner._acquire_sleep()
    power.runner._restore_sleep()
    power.api.assert_not_called()


class MemoryPath(PurePosixPath):
    calls = []

    def mkdir(self, **kwargs):
        self.calls.append(("mkdir", str(self), kwargs))

    def write_bytes(self, data):
        self.calls.append(("write", str(self), data))


def screenshot_runner():
    MemoryPath.calls = []
    namespace = {"Path": MemoryPath, "datetime": datetime, "logger": Mock(),
                 "_ndarray_to_png_bytes": Mock(return_value=b"fixed png bytes")}
    cls = extracted(FLOW, "TaskFlowRunner", {"_save_stop_screenshot"}, namespace)
    flow = cls()
    flow.maafw = SimpleNamespace(controller=SimpleNamespace(connected=True), screencap_test=AsyncMock(return_value=object()))
    return flow, namespace


def test_manual_snapshot_is_saved_under_stop_directory_before_cleanup():
    flow, namespace = screenshot_runner()
    asyncio.run(flow._save_stop_screenshot(manual=True))
    flow.maafw.screencap_test.assert_awaited_once()
    namespace["_ndarray_to_png_bytes"].assert_called_once()
    assert MemoryPath.calls[0] == ("mkdir", "debug/stop", {"parents": True, "exist_ok": True})
    operation, name, contents = MemoryPath.calls[1]
    assert operation == "write" and name.startswith("debug/stop/stop_") and name.endswith("_manual.png")
    assert contents == b"fixed png bytes"


@pytest.mark.parametrize("controller", [None, SimpleNamespace(connected=False)])
def test_unconnected_controller_is_not_captured(controller):
    flow, _ = screenshot_runner()
    flow.maafw.controller = controller
    asyncio.run(flow._save_stop_screenshot(manual=True))
    flow.maafw.screencap_test.assert_not_awaited()
    assert MemoryPath.calls == []


@pytest.mark.parametrize("failure", ["empty", "capture", "encode"])
def test_snapshot_failure_does_not_abort_stop(failure):
    flow, namespace = screenshot_runner()
    if failure == "empty":
        flow.maafw.screencap_test.return_value = None
    elif failure == "capture":
        flow.maafw.screencap_test.side_effect = RuntimeError("fixed capture failure")
    else:
        namespace["_ndarray_to_png_bytes"].return_value = None
    asyncio.run(flow._save_stop_screenshot(manual=True))
    assert MemoryPath.calls == []


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("failure", [False, True])
def test_stop_orders_snapshot_before_native_cleanup_and_releases_power(manual, failure):
    namespace = {"logger": Mock()}
    cls = extracted(FLOW, "TaskFlowRunner", {"_stop_runtime"}, namespace)
    flow, events = cls(), []
    flow.fs_signal_bus = None
    flow._execution_task = None
    flow._is_running = True
    flow._stop_task_timeout = Mock()
    flow._save_stop_screenshot = AsyncMock(side_effect=lambda **kwargs: events.append("capture"))
    async def cleanup(**kwargs):
        events.append("cleanup")
        assert kwargs == {"post_stop": False}
        if failure:
            raise RuntimeError("fixed cleanup failure")
    flow.maafw = SimpleNamespace(stop_task=cleanup)
    flow._restore_sleep = Mock(side_effect=lambda: events.append("release"))
    if failure:
        with pytest.raises(RuntimeError, match="fixed cleanup"):
            asyncio.run(flow._stop_runtime(post_stop=False, manual=manual))
    else:
        asyncio.run(flow._stop_runtime(post_stop=False, manual=manual))
        assert flow._is_running is False
    assert events == (["capture"] if manual else []) + ["cleanup", "release"]


def test_flow_entry_points_release_power_in_finally_without_executing_them():
    owner = next(node for node in ast.parse(FLOW.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == "TaskFlowRunner")
    for name in ("run_tasks_flow", "run_pipeline_entry", "close_runtime"):
        method = next(node for node in owner.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
        assert any(isinstance(node, ast.Try) and any(
            isinstance(call_node, ast.Call) and isinstance(call_node.func, ast.Attribute)
            and call_node.func.attr == "_restore_sleep"
            for statement in node.finalbody for call_node in ast.walk(statement)
        ) for node in ast.walk(method))
    for name in ("run_tasks_flow", "run_pipeline_entry"):
        method = next(node for node in owner.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
        assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "_acquire_sleep" for node in ast.walk(method))


def test_retention_cleans_only_old_stop_error_and_vision_files_in_memory():
    now = datetime.now()
    removed = []
    class File:
        def __init__(self, name, age, is_file=True): self.name, self.age, self.file = name, age, is_file
        def is_file(self): return self.file
        def stat(self): return SimpleNamespace(st_mtime=(now-timedelta(days=self.age)).timestamp())
        def unlink(self): removed.append(self.name)
    class Directory:
        def __init__(self, items): self.items = items
        def exists(self): return True
        def is_dir(self): return True
        def iterdir(self): return iter(self.items)
    directories = {
        "on_error": Directory([File("error-old", 4), File("error-new", 2)]),
        "stop": Directory([File("stop-old", 4), File("stop-new", 2), File("subdir", 99, False)]),
        "vision": Directory([File("vision-old", 2), File("vision-new", .5)]),
    }
    class Root:
        def __truediv__(self, name): return directories[name]
    cls = extracted(WINDOW, "MainWindow", {"_cleanup_old_files"},
                    {"Path": object, "datetime": datetime, "timedelta": timedelta, "logger": Mock()})
    cls()._cleanup_old_files(Root())
    assert removed == ["error-old", "stop-old", "vision-old"]
