"""R3 actual method bodies with fixed memory/process/device substitutes.

No application imports, native controllers, UI, real process commands or waits.
Only source files are read; device persistence is copied into an in-memory list.
"""
import ast
import asyncio
import builtins
from copy import deepcopy
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, Mock, call

import jsonc
import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "app/utils/controller_utils.py"
FLOW = ROOT / "app/core/runner/task_flow.py"
SETTINGS = ROOT / "app/view/task_interface/components/Option_Widget_Mixin/ControllerSettingMixin.py"


def no_import(name, *args, **kwargs):
    raise AssertionError("Unexpected import in extracted method: " + name)


def extract(path, owner_name, names, namespace):
    owner = next(node for node in ast.parse(path.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == owner_name)
    methods = [node for node in owner.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert {node.name for node in methods} == names
    owner = ast.ClassDef(name=owner_name, bases=[], keywords=[], body=methods, decorator_list=[])
    namespace.update(Path=namespace.get("Path", PureWindowsPath), Any=Any, Dict=Dict,
                     List=List, Optional=Optional,
                     __builtins__={**vars(builtins), "__import__": no_import})
    exec(compile(ast.fix_missing_locations(ast.Module(body=[owner], type_ignores=[])), str(path), "exec"), namespace)
    return namespace[owner_name]


@pytest.fixture
def helpers():
    class MemoryPath(PureWindowsPath):
        def is_file(self):
            return "missing" not in str(self)

    class FakeProcessError(Exception):
        stderr = "fake process error"

    process = SimpleNamespace(run=Mock(), CalledProcessError=FakeProcessError,
                              STARTUPINFO=lambda: SimpleNamespace(dwFlags=0, wShowWindow=0),
                              STARTF_USESHOWWINDOW=1, SW_HIDE=0)
    namespace = {"Path": MemoryPath, "subprocess": process, "jsonc": jsonc,
                 "sys": SimpleNamespace(platform="win32"), "logger": Mock(), "AdbDevice": object}
    cls = extract(HELPER, "ControllerHelper", {
        "build_mumu_manager_path", "build_ldconsole_path", "get_mumu_info",
        "_iter_mumu_instances", "get_mumu_indices_by_port", "get_mumu_started_indices",
        "get_ld_list_output", "get_ld_index_from_list2", "close_mumu", "close_ldplayer",
        "get_index_by_adb_address", "resolve_emulator_index",
    }, namespace)
    return SimpleNamespace(cls=cls, process=process, error=FakeProcessError)


@pytest.mark.parametrize("info", [
    {"index": 2, "adb_port": 16384},
    {"2": {"adb_port": 16384}, "meta": "ignored"},
])
def test_mumu_output_formats_match_port_without_mutation(helpers, info):
    original = deepcopy(info)
    assert helpers.cls.get_mumu_indices_by_port(info, "16384") == ["2"]
    assert info == original


def test_explicit_mumu_index_and_install_path_take_priority(helpers):
    helpers.process.run.side_effect = [SimpleNamespace(stdout="{}"), SimpleNamespace(stdout="ok")]
    assert helpers.cls.close_mumu("C:/missing/adb.exe", "1234", index=0, mumu_install_path="C:/fake-mumu")
    command = helpers.process.run.call_args.args[0]
    assert command == ["C:\\fake-mumu\\nx_main\\MuMuManager.exe", "control", "-v", "0", "shutdown"]
    assert helpers.process.run.call_args.kwargs.get("shell", False) is False


@pytest.mark.parametrize("count,expected", [(1, True), (2, False), (0, False)])
def test_mumu_without_ports_only_closes_unique_started_instance(helpers, count, expected):
    info = {str(index): {"is_android_started": True} for index in range(count)}
    helpers.process.run.side_effect = [SimpleNamespace(stdout=jsonc.dumps(info)), SimpleNamespace(stdout="ok")]
    assert helpers.cls.close_mumu("C:/fake/adb.exe", "1234") is expected
    assert helpers.process.run.call_count == (2 if expected else 1)


def test_mumu_close_failure_reports_false(helpers):
    helpers.process.run.side_effect = [SimpleNamespace(stdout="{}"), helpers.error()]
    assert helpers.cls.close_mumu("C:/fake/adb.exe", "1234", index=3) is False


def test_mumu_index_from_extras_does_not_probe_processes(helpers):
    device = SimpleNamespace(adb_path="C:/fake/adb.exe", address="127.0.0.1:16384",
                             name="MuMuPlayer", config={"extras": {"mumu": {"index": 0}}})
    assert helpers.cls.resolve_emulator_index(device) == "0"
    helpers.process.run.assert_not_called()


def test_ld_short_rows_are_ignored_and_only_matching_pid_is_closed(helpers):
    data = "0,short\n1,six,0,0,1,777\n3,target,0,0,1,777,888"
    assert helpers.cls.get_ld_index_from_list2(data, "888") == "3"
    helpers.process.run.side_effect = [SimpleNamespace(stdout=data), SimpleNamespace(stdout="ok")]
    assert helpers.cls.close_ldplayer("C:/fake/adb.exe", 888) is True
    assert helpers.process.run.call_args.args[0] == ["C:\\fake\\ldconsole.exe", "quit", "--index", "3"]


def flow_probe(names):
    helpers = SimpleNamespace(close_mumu=Mock(), close_ldplayer=Mock(), close_win32_window=Mock())
    namespace = {"logger": Mock(), "_CONTROLLER_": "Controller", "ControllerHelper": helpers,
                 "signalBus": SimpleNamespace(log_output=SimpleNamespace(emit=Mock())),
                 "asyncio": SimpleNamespace(sleep=AsyncMock()),
                 "MaaAdbInputMethodEnum": SimpleNamespace(Default=SimpleNamespace(value=0)),
                 "MaaAdbScreencapMethodEnum": SimpleNamespace(Default=SimpleNamespace(value=0))}
    cls = extract(FLOW, "TaskFlowRunner", names, namespace)
    flow = cls()
    flow.need_stop = flow._shutdown_requested = False
    flow.tr = lambda value: value
    return flow, namespace


@pytest.mark.parametrize("extras,name,expected", [
    ({"mumu": {"enable": True, "index": 7, "path": "C:/emu"}}, "renamed", "mumu"),
    ({}, "MuMuPlayer v5", "mumu"),
    ({"ld": {"enable": True, "pid": 888}}, "renamed", "ld"),
    ({}, "LDPlayer", "ld"),
])
def test_close_route_uses_device_extras_and_actual_instance( extras, name, expected):
    flow, namespace = flow_probe({"_close_controller"})
    flow.task_service = SimpleNamespace(get_task=Mock(return_value=SimpleNamespace(task_option={})))
    flow._get_controller_type = Mock(return_value="adb")
    flow.adb_controller_config = {"adb_path": "fake-adb", "address": "127.0.0.1:16384",
                                  "device_name": name, "config": {"extras": extras}}
    flow._close_controller()
    helper = namespace["ControllerHelper"]
    if expected == "mumu":
        mumu = extras.get("mumu", {})
        helper.close_mumu.assert_called_once_with("fake-adb", "16384", index=mumu.get("index"),
                                                  mumu_install_path=mumu.get("path"))
        helper.close_ldplayer.assert_not_called()
    else:
        helper.close_ldplayer.assert_called_once_with("fake-adb", extras.get("ld", {}).get("pid"))
        helper.close_mumu.assert_not_called()
    helper.close_win32_window.assert_not_called()


@pytest.mark.parametrize("configured", [{}, {"input_methods": 2}, {"screencap_methods": 4},
                                         {"input_methods": "0", "screencap_methods": "8"}])
def test_device_refresh_saves_same_methods_used_to_connect(configured):
    flow, namespace = flow_probe({"_connect_adb_controller", "_save_device_to_config"})
    original = {"controller_type": "Android", "Android": dict(configured)}
    controller = SimpleNamespace(task_option=original)
    saved = []
    flow.task_service = SimpleNamespace(get_task=Mock(return_value=controller),
        update_task=Mock(side_effect=lambda task: saved.append(deepcopy(task.task_option))))
    flow._get_controller_type = Mock(return_value="adb")
    flow._get_controller_name = Mock(return_value="Android")
    found = {"adb_path": "fake-adb", "address": "fake-address", "input_methods": 64,
             "screencap_methods": 32, "config": {"extras": {}}}
    flow._auto_find_adb_device = AsyncMock(return_value=found)
    flow.maafw = SimpleNamespace(connect_adb=AsyncMock(return_value=True))
    assert asyncio.run(flow._connect_adb_controller(original)) is True
    expected_input = int(configured.get("input_methods", 64))
    expected_screen = int(configured.get("screencap_methods", 32))
    assert saved[-1]["Android"]["input_methods"] == expected_input
    assert saved[-1]["Android"]["screencap_methods"] == expected_screen
    flow.maafw.connect_adb.assert_awaited_once_with("fake-adb", "fake-address", expected_screen,
                                                  expected_input, {"extras": {}})
    assert found["input_methods"] == 64 and found["screencap_methods"] == 32
    namespace["asyncio"].sleep.assert_awaited_once_with(5)


@pytest.mark.parametrize("enabled", [False, True])
def test_device_selection_respects_autofill_and_preserves_discovery_map(enabled):
    namespace = {"Path": PureWindowsPath, "logger": Mock(), "jsonc": jsonc}
    cls = extract(SETTINGS, "ControllerSettingWidget", {"_on_search_combo_changed"}, namespace)
    widget = cls()
    widget._syncing = False
    widget.current_config = {"controller_type": "Android", "Android": {
        "auto_fill_emulator_launch": enabled, "emulator_path": "manual", "emulator_params": "--manual"}}
    widget.controller_type_mapping = {"Android": {"name": "Android", "type": "Adb"}}
    discovered = {"adb_path": PureWindowsPath("C:/fake/adb.exe"), "address": "fake",
                  "emulator_path": "detected", "emulator_params": "--detected"}
    widget.resource_setting_widgets = {"search_combo": SimpleNamespace(device_mapping={"Device": discovered})}
    widget._auto_save_options = Mock()
    widget._fill_children_option = Mock()
    widget._on_search_combo_changed("Device")
    saved = widget._auto_save_options.call_args.args[0]["Android"]
    assert saved["emulator_path"] == ("detected" if enabled else "manual")
    assert saved["emulator_params"] == ("--detected" if enabled else "--manual")
    assert discovered["emulator_path"] == "detected"
    widget._fill_children_option.assert_called_once_with("Android")


@pytest.mark.parametrize("enabled", [False, True])
def test_autofill_checkbox_reloads_without_emitting_changes(enabled):
    class FakeCheckBox:
        blockSignals = Mock()
        setChecked = Mock()
    plain = type("FakeOtherWidget", (), {})
    namespace = {"logger": Mock(), "jsonc": jsonc, "CheckBox": FakeCheckBox,
                 "LineEdit": plain, "PathLineEdit": plain, "ComboBox": plain}
    cls = extract(SETTINGS, "ControllerSettingWidget", {"_fill_children_option"}, namespace)
    widget = cls()
    checkbox = FakeCheckBox()
    widget.current_config = {"Android": {"auto_fill_emulator_launch": enabled}}
    widget.controller_type_mapping = {"Android": {"name": "Android", "type": "Adb"}}
    widget.resource_setting_widgets = {"auto_fill_emulator_launch": checkbox, "search_combo": None}
    widget._ensure_defaults = lambda config, defaults: [config.setdefault(key, value) for key, value in defaults.items()]
    widget._fill_custom_option = widget._fill_gpu_option = widget._fill_agent_timeout_option = Mock()
    widget.tr = lambda value: value
    widget._fill_children_option("Android")
    checkbox.setChecked.assert_called_once_with(enabled)
    assert checkbox.blockSignals.call_args_list == [call(True), call(False)]


@pytest.mark.parametrize("reason,expected", [("missing", False), ("disabled", "skipped"),
                                            ("unchecked", "skipped"), ("no-info", False)])
def test_task_preconditions_do_not_report_success(reason, expected):
    flow, _ = flow_probe({"run_task"})
    task = None if reason == "missing" else SimpleNamespace(name="Task", is_checked=reason != "unchecked")
    flow.task_service = SimpleNamespace(get_task=Mock(return_value=task), get_task_execution_info=Mock(return_value=None))
    flow._is_task_disabled = Mock(return_value=reason == "disabled")
    flow._resolve_speedrun_config = Mock(return_value={})
    assert asyncio.run(flow.run_task("fake")) == expected
