"""Resource validation units load explicit AST definitions with in-memory runtime boundaries.

Only temporary pipeline/interface files are read/written. Maa Resource, Qt dialogs,
configuration persistence, notifications, task execution and thread dispatch are fakes.
"""
import ast
import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlparse

import jsonc
import pytest

ROOT = Path(__file__).resolve().parents[1]
FLOW = "app/core/runner/task_flow.py"


def load_definitions(path, names, namespace, class_name=None):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    body = tree.body
    if class_name:
        body = next(node.body for node in body if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name in names]
    assert {node.name for node in selected} == set(names)
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *selected], type_ignores=[]))
    exec(compile(module, path, "exec"), namespace)
    return namespace


def pipeline_namespace():
    ns = {"__name__": __name__, "dataclass": dataclass, "Path": Path,
          "jsonc": jsonc, "logger": Mock(), "_PIPELINE_SUFFIXES": {".json", ".jsonc"}}
    return load_definitions("app/core/utils/resource_pipeline_check.py", {
        "PipelineCheckIssue", "_DupTrackingDict", "_object_pairs_hook", "_iter_pipeline_files",
        "_load_top_level_nodes", "check_resource_pipeline", "format_pipeline_issue",
    }, ns)


def write_pipeline(base, name, text):
    target = base / "pipeline" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def test_pipeline_jsonc_and_duplicate_scope(tmp_path):
    ns = pipeline_namespace()
    bundle = tmp_path / "base"
    write_pipeline(bundle, "a.jsonc", '{/* comment */"Node": {"roi": 1, "roi": 2}, "Same": {}, "Same": {},}')
    write_pipeline(bundle, "nested/b.json", '{"Node": {}}')
    issues = ns["check_resource_pipeline"](bundle)
    assert [(issue.kind, issue.key) for issue in issues] == [
        ("duplicate_in_file", "Same"), ("duplicate_across_files", "Node")]
    assert all("pipeline" in ns["format_pipeline_issue"](issue) for issue in issues)
    overlay = tmp_path / "overlay"
    write_pipeline(overlay, "a.json", '{"Node": {}}')
    assert ns["check_resource_pipeline"](overlay) == []


@pytest.mark.parametrize("content", ['{"Node":', '[1, 2]', b"\xff\xfe"])
def test_pipeline_reports_parse_and_decode_errors(tmp_path, content):
    ns = pipeline_namespace()
    path = write_pipeline(tmp_path, "bad.json", "{}")
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    issues = ns["check_resource_pipeline"](tmp_path)
    assert len(issues) == 1 and issues[0].kind == "parse_error"
    assert "invalid JSON" in ns["format_pipeline_issue"](issues[0])


def identity_namespace():
    memory = {"value": "[]"}
    ns = {"__name__": __name__, "Mapping": Mapping, "hashlib": hashlib, "json": json,
          "urlparse": urlparse, "logger": Mock(), "MAX_ACKNOWLEDGED_RESOURCE_RUNS": 200,
          "_read_config_value": lambda: memory["value"],
          "_write_config_value": lambda value: memory.update(value=value)}
    load_definitions("app/core/utils/resource_run_confirm.py", {
        "parse_github_owner_repo", "_strip_git_suffix", "build_resource_run_identity",
        "resource_run_fingerprint", "is_resource_run_acknowledged", "acknowledge_resource_run",
        "_load_acknowledged_fingerprints", "_save_acknowledged_fingerprints",
    }, ns)
    return ns, memory


def test_identity_fingerprint_changes_and_bounded_memory():
    ns, memory = identity_namespace()
    identity = ns["build_resource_run_identity"]({"label": "$name", "name": "MAH",
                                                "github": "https://github.com/owner/repo.git",
                                                "contact": "contact"})
    assert (identity["name"], identity["github_owner"], identity["github_repo"]) == ("MAH", "owner", "repo")
    ns["acknowledge_resource_run"](identity)
    assert ns["is_resource_run_acknowledged"](identity)
    for field in ("name", "github", "contact"):
        assert not ns["is_resource_run_acknowledged"]({**identity, field: "changed"})
    for index in range(205):
        ns["acknowledge_resource_run"]({"name": str(index)})
    assert len(json.loads(memory["value"])) == 200
    assert not ns["is_resource_run_acknowledged"](identity)
    ns["acknowledge_resource_run"]({"name": "5"})
    assert json.loads(memory["value"])[-1] == ns["resource_run_fingerprint"]({"name": "5"})
    assert len(json.loads(memory["value"])) == 200


def fake_asyncio():
    async def to_thread(function, *args, **kwargs):
        return function(*args, **kwargs)
    return SimpleNamespace(to_thread=to_thread, get_running_loop=asyncio.get_running_loop,
                           current_task=asyncio.current_task, create_task=asyncio.create_task,
                           shield=asyncio.shield, CancelledError=asyncio.CancelledError)


def loader_state(tmp_path):
    ns = pipeline_namespace()
    ns.update(asyncio=fake_asyncio(), _CONTROLLER_="Controller", _RESOURCE_="Resource",
              signalBus=SimpleNamespace(log_output=SimpleNamespace(emit=Mock())))
    load_definitions(FLOW, {"load_resources", "_precheck_resource_pipeline"}, ns, "TaskFlowRunner")
    base, attach = tmp_path / "base", tmp_path / "attach"
    write_pipeline(base, "base.json", '{"Same": {}}')
    write_pipeline(attach, "attach.json", '{"Same": {}}')
    state = SimpleNamespace(need_stop=False, _shutdown_requested=False, bundle_path=str(tmp_path),
                            tr=lambda text: text, stop_task=AsyncMock())
    tasks = {"Controller": SimpleNamespace(task_option={"controller_type": "Adb"}),
             "Resource": SimpleNamespace(task_option={"gpu": -1})}
    state.task_service = SimpleNamespace(get_task=tasks.get, interface={"resource": [
        {"name": "Default", "path": ["base"], "hash": "expected"}]})
    state._get_interface_controller_entry = lambda name: {"attach_resource_path": ["attach", "missing"]}
    events = []
    class FakeResource:
        @property
        def hash(self):
            events.append("hash")
            return "actual"
    async def load(path, gpu):
        events.append(path.name)
        return True
    state.maafw = SimpleNamespace(clear_resource=Mock(), resource=FakeResource(), load_resource=AsyncMock(side_effect=load))
    state._precheck_resource_pipeline = lambda path: ns["_precheck_resource_pipeline"](state, path)
    return ns, state, events


def test_load_hash_warns_before_attach_and_bundle_override_is_legal(tmp_path):
    ns, state, events = loader_state(tmp_path)
    assert asyncio.run(ns["load_resources"](state, {"resource": "Default"}))
    assert events == ["base", "hash", "attach"]
    assert any(call.args[0] == "WARNING" for call in ns["signalBus"].log_output.emit.call_args_list)


@pytest.mark.parametrize("failure_bundle", ["base", "attach"])
def test_native_load_false_stops_sequence(tmp_path, failure_bundle):
    ns, state, _ = loader_state(tmp_path)
    async def load(path, gpu):
        return path.name != failure_bundle
    state.maafw.load_resource.side_effect = load
    assert not asyncio.run(ns["load_resources"](state, {"resource": "Default"}))
    assert state.maafw.load_resource.await_count == (1 if failure_bundle == "base" else 2)


@pytest.mark.parametrize("bad_bundle", ["base", "attach"])
def test_pipeline_failure_prevents_that_native_load(tmp_path, bad_bundle):
    ns, state, _ = loader_state(tmp_path)
    write_pipeline(tmp_path / bad_bundle, "duplicate.json", '{"Same": {}}')
    assert not asyncio.run(ns["load_resources"](state, {"resource": "Default"}))
    assert state.maafw.load_resource.await_count == (0 if bad_bundle == "base" else 1)


def test_stop_during_async_precheck_never_loads_resource(tmp_path):
    ns, state, _ = loader_state(tmp_path)
    check = ns["check_resource_pipeline"]
    def stop_after_check(path):
        result = check(path)
        state.need_stop = True
        return result
    ns["check_resource_pipeline"] = stop_after_check
    assert not asyncio.run(ns["load_resources"](state, {"resource": "Default"}))
    state.maafw.load_resource.assert_not_awaited()


def confirm_state():
    ns, memory = identity_namespace()
    bus = SimpleNamespace(resource_run_confirmation_requested=SimpleNamespace(emit=Mock()),
                          resource_run_confirmation_closed=SimpleNamespace(emit=Mock()),
                          log_output=SimpleNamespace(emit=Mock()))
    ns.update(asyncio=fake_asyncio(), signalBus=bus)
    load_definitions(FLOW, {"_confirm_resource_run_if_needed", "submit_resource_run_confirmation",
                            "stop_task", "close_runtime"}, ns, "TaskFlowRunner")
    state = SimpleNamespace(need_stop=False, _shutdown_requested=False, _manual_stop=False,
                            _resource_run_confirm_future=None, _resource_run_confirm_request_id=0,
                            config_service=SimpleNamespace(current_config_id="one"),
                            task_service=SimpleNamespace(interface={"name": "MAH", "github": "https://github.com/a/b"}),
                            tr=lambda text: text, _stop_future=None, _execution_task=None,
                            _stop_runtime=AsyncMock(), _restore_sleep=Mock(),
                            maafw=SimpleNamespace(force_shutdown=Mock(), has_active_runtime=lambda: False))
    state.submit_resource_run_confirmation = lambda accepted, request_id=None: ns["submit_resource_run_confirmation"](state, accepted, request_id)
    state.stop_task = lambda **kwargs: ns["stop_task"](state, **kwargs)
    return ns, state, memory, bus


@pytest.mark.parametrize("accepted", [False, True])
def test_confirmation_result_and_remembered_identity(accepted):
    ns, state, memory, bus = confirm_state()
    async def scenario():
        task = asyncio.create_task(ns["_confirm_resource_run_if_needed"](state))
        await asyncio.sleep(0)
        state.submit_resource_run_confirmation(accepted, 1)
        assert await task is accepted
        assert state._resource_run_confirm_future is None
        assert bool(json.loads(memory["value"])) is accepted
        if accepted:
            assert await ns["_confirm_resource_run_if_needed"](state)
            assert bus.resource_run_confirmation_requested.emit.call_count == 1
    asyncio.run(scenario())
    bus.resource_run_confirmation_closed.emit.assert_called_once_with(1)


@pytest.mark.parametrize("action", ["stop", "close", "cancel", "config_change"])
def test_stop_close_cancellation_and_config_change_release_confirmation(action):
    ns, state, memory, bus = confirm_state()
    async def scenario():
        task = asyncio.create_task(ns["_confirm_resource_run_if_needed"](state))
        state._execution_task = task
        await asyncio.sleep(0)
        if action == "stop":
            await state.stop_task(manual=True)
            assert not await task
        elif action == "close":
            await ns["close_runtime"](state)
            assert not await task
        elif action == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            state.config_service.current_config_id = "two"
            state.submit_resource_run_confirmation(True, 1)
            assert not await task
        assert state._resource_run_confirm_future is None
        assert memory["value"] == "[]"
    asyncio.run(scenario())
    bus.resource_run_confirmation_closed.emit.assert_called_once_with(1)


def test_late_confirmation_cannot_accept_next_request_or_write_identity():
    ns, state, memory, _ = confirm_state()
    async def scenario():
        first = asyncio.create_task(ns["_confirm_resource_run_if_needed"](state))
        await asyncio.sleep(0)
        state.submit_resource_run_confirmation(False, 1)
        assert not await first
        second = asyncio.create_task(ns["_confirm_resource_run_if_needed"](state))
        await asyncio.sleep(0)
        state.submit_resource_run_confirmation(True, 1)
        assert not second.done() and memory["value"] == "[]"
        state.submit_resource_run_confirmation(False, 2)
        assert not await second
    asyncio.run(scenario())



def install_fake_module(monkeypatch, full_name, **attributes):
    parts = full_name.split(".")
    for count in range(1, len(parts) + 1):
        name = ".".join(parts[:count])
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def hash_namespace(monkeypatch, *, succeeded=True, hash_value="calculated"):
    calls = []
    class FakeResource:
        def use_cpu(self):
            calls.append("cpu")
        def post_bundle(self, path):
            calls.append(path)
            return SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=succeeded))
        @property
        def hash(self):
            return hash_value
    install_fake_module(monkeypatch, "maa.resource", Resource=FakeResource)
    ns = {"Path": Path, "logger": Mock()}
    load_definitions("app/core/utils/resource_hash.py", {
        "resolve_resource_path", "_read_resource_hash", "compute_resource_hash_for_paths",
        "apply_resource_hashes_to_interface",
    }, ns)
    return ns, calls


def test_native_hash_helper_uses_only_fake_resource_in_declared_path_order(tmp_path, monkeypatch):
    ns, calls = hash_namespace(monkeypatch)
    (tmp_path / "base").mkdir()
    (tmp_path / "overlay").mkdir()
    interface = {"resource": [{"name": "MAH", "path": ["{PROJECT_DIR}/base", "overlay"], "hash": "old"}]}
    assert ns["apply_resource_hashes_to_interface"](interface, tmp_path) == 1
    assert interface["resource"][0]["hash"] == "calculated"
    assert calls == ["cpu", tmp_path / "base", tmp_path / "overlay"]
    assert ns["_read_resource_hash"](SimpleNamespace(hash=lambda: " method ")) == "method"


@pytest.mark.parametrize("mode", ["missing", "load_false", "empty_hash"])
def test_hash_failure_preserves_existing_value(tmp_path, monkeypatch, mode):
    ns, calls = hash_namespace(monkeypatch, succeeded=mode != "load_false",
                               hash_value="" if mode == "empty_hash" else "calculated")
    if mode != "missing":
        (tmp_path / "base").mkdir()
    interface = {"resource": [{"name": "MAH", "path": ["base"], "hash": "old"}]}
    assert ns["apply_resource_hashes_to_interface"](interface, tmp_path) == 0
    assert interface["resource"][0]["hash"] == "old"
    if mode == "missing":
        assert calls == []


def test_hotfix_sync_backfills_hash_without_changing_mah_target_fields(tmp_path, monkeypatch):
    ns, _ = hash_namespace(monkeypatch)
    (tmp_path / "base").mkdir()
    path = tmp_path / "interface.json"
    interface = {"version": "old", "resource_version": "keep", "target": "resource",
                 "resource": [{"name": "MAH", "path": ["base"], "hash": "oldhash"}]}
    path.write_text(json.dumps(interface), encoding="utf-8")
    install_fake_module(monkeypatch, "app.core.utils.resource_hash",
                        apply_resource_hashes_to_interface=ns["apply_resource_hashes_to_interface"])
    ns.update(read_cfa_setting=Mock(return_value={}), cfa_setting_embedded=Mock(return_value=None),
              apply_cfa_embedded_to_interface=Mock(),
              _read_interface_config=lambda path: json.loads(path.read_text(encoding="utf-8")),
              _write_interface_config=lambda path, data: path.write_text(json.dumps(data), encoding="utf-8"))
    load_definitions("hotfix_extract.py", {"sync_interface_after_hotfix"}, ns)
    assert ns["sync_interface_after_hotfix"]([path], "new", tmp_path)
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["version"] == "new" and result["resource"][0]["hash"] == "calculated"
    assert result["resource_version"] == "keep" and result["target"] == "resource"


def entry_state(accepted):
    events = []
    bus = SimpleNamespace(log_output=Mock(), task_status_changed=Mock(), task_flow_finished=Mock())
    notice = lambda *args, **kwargs: events.append("notice")
    ns = {"asyncio": fake_asyncio(), "logger": Mock(), "signalBus": bus,
          "Path": Path, "requires_device": lambda task: task.requires_device,
          "QTimer": SimpleNamespace(singleShot=Mock()), "send_notice": notice,
          "NoticeTiming": SimpleNamespace(WHEN_FLOW_STARTED=1),
          "_CONTROLLER_": "Controller", "_RESOURCE_": "Resource", "POST_ACTION": "Post"}
    load_definitions(FLOW, {"run_tasks_flow", "run_pipeline_entry", "stop_task", "_stop_runtime", "close_runtime"}, ns, "TaskFlowRunner")
    controller = SimpleNamespace(task_option={"controller_type": "Adb"})
    resource = SimpleNamespace(task_option={"resource": "Default"})
    tasks = {"Controller": controller, "Resource": resource}
    device_task = SimpleNamespace(requires_device=True)
    async def confirm():
        events.append("confirm")
        return accepted
    async def load(options):
        events.append("load")
        return False
    state = SimpleNamespace(
        _shutdown_requested=False, _is_running=False, _stop_future=None,
        _task_start_times={}, _task_results={}, _log_messages=[], _next_config_to_run=None,
        _close_software_requested=False, _is_single_task_mode=False,
        task_service=SimpleNamespace(current_tasks=[], get_tasks=lambda: [], get_task=tasks.get),
        fs_signal_bus=SimpleNamespace(fs_start_button_status=SimpleNamespace(emit=lambda payload: events.append(payload["text"]))),
        _reset_task_timeout_state=Mock(), _update_bundle_path_from_current_config=Mock(),
        _validate_base_controller_and_resource=Mock(return_value=None),
        _confirm_resource_run_if_needed=AsyncMock(side_effect=confirm),
        _collect_tasks_to_run=Mock(return_value=[device_task]),
        bundle_path="fixed-test-bundle", _pi_environment=Mock(return_value={}),
        _execute_pretasks=AsyncMock(return_value=True),
        load_resources=AsyncMock(side_effect=load), _apply_agent_and_custom_components=Mock(),
        _build_default_pipeline_override=Mock(), connect_device=AsyncMock(),
        _stop_task_timeout=Mock(), tr=lambda text: text,
        submit_resource_run_confirmation=Mock(),
        _restore_sleep=Mock(), _acquire_sleep=Mock(), _save_stop_screenshot=AsyncMock(),
        maafw=SimpleNamespace(stop_task=AsyncMock(), run_task=AsyncMock(),
                             force_shutdown=Mock(), has_active_runtime=lambda: False),
    )
    state.stop_task = lambda **kwargs: ns["stop_task"](state, **kwargs)
    state._stop_runtime = lambda **kwargs: ns["_stop_runtime"](state, **kwargs)
    return ns, state, events


@pytest.mark.parametrize("entry", ["run_tasks_flow", "run_pipeline_entry"])
@pytest.mark.parametrize("accepted", [False, True])
def test_both_entry_points_confirm_before_loading_or_publishing_running_state(entry, accepted):
    ns, state, events = entry_state(accepted)
    if entry == "run_tasks_flow":
        asyncio.run(ns[entry](state))
    else:
        asyncio.run(ns[entry](state, "PluginEntry"))
    assert events[0] == "confirm"
    if accepted:
        state.load_resources.assert_awaited_once()
        assert events.index("load") > events.index("confirm")
    else:
        state.load_resources.assert_not_awaited()
        assert "STOP" not in events and "notice" not in events
    state._apply_agent_and_custom_components.assert_not_called()
    state.connect_device.assert_not_awaited()
    state.maafw.run_task.assert_not_awaited()
    assert not state._is_running and state._execution_task is None


@pytest.mark.parametrize("action", ["reject", "stop", "close", "cancel"])
def test_rejected_or_interrupted_confirmation_cleanup_never_starts_monitor(action):
    ns, state, events = entry_state(False)
    load_definitions("app/view/task_interface/components/MonitorWidget.py", {"_on_task_status_changed"}, ns, "MonitorWidget")
    monitor = SimpleNamespace(_monitoring_active=False, _starting_monitoring=False,
                              _start_monitoring=Mock(), _stop_monitoring=Mock())
    def publish(payload):
        events.append(payload["text"])
        ns["_on_task_status_changed"](monitor, payload)
    state.fs_signal_bus.fs_start_button_status.emit = publish
    async def scenario():
        if action == "reject":
            await ns["run_tasks_flow"](state)
        else:
            pending = asyncio.get_running_loop().create_future()
            async def confirm():
                try:
                    return await pending
                except asyncio.CancelledError:
                    state._manual_stop = True
                    raise
            state._confirm_resource_run_if_needed = confirm
            state.submit_resource_run_confirmation.side_effect = lambda accepted: (
                pending.set_result(accepted) if not pending.done() else None)
            running = asyncio.create_task(ns["run_tasks_flow"](state))
            await asyncio.sleep(0)
            if action == "stop":
                await state.stop_task(manual=True)
                await running
            elif action == "close":
                await ns["close_runtime"](state)
                await running
            else:
                running.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await running
        assert not state._is_running and state._execution_task is None
        assert state.maafw.stop_task.await_count >= 1
        assert "START" in events and "STOP" not in events
        monitor._start_monitoring.assert_not_called()
        state.load_resources.assert_not_awaited()
    asyncio.run(scenario())


def test_main_window_confirmation_is_nonblocking_and_stale_result_is_scoped(monkeypatch):
    dialogs = []
    class FakeDialog:
        def __init__(self, *args, **kwargs):
            self.finished = SimpleNamespace(connect=lambda callback: setattr(self, "finish", callback))
            self.open = Mock()
            self.reject = Mock()
            self.deleteLater = Mock()
            dialogs.append(self)
    install_fake_module(monkeypatch, "app.widget.resource_run_confirm_dialog", ResourceRunConfirmDialog=FakeDialog)
    ns = {"QDialog": SimpleNamespace(DialogCode=SimpleNamespace(Accepted=1)), "logger": Mock()}
    load_definitions("app/view/main_window/main_window.py", {
        "_on_resource_run_confirmation_requested", "_on_resource_run_confirmation_closed",
    }, ns, "MainWindow")
    runner = SimpleNamespace(_resource_run_confirm_future=SimpleNamespace(done=lambda: False),
                             _resource_run_confirm_request_id=1, need_stop=False, _shutdown_requested=False,
                             submit_resource_run_confirmation=Mock())
    window = SimpleNamespace(service_coordinator=SimpleNamespace(task_runner=runner),
                             _resource_run_confirm_dialog=None, _resource_run_confirm_request_id=None)
    window._on_resource_run_confirmation_closed = lambda request_id: ns["_on_resource_run_confirmation_closed"](window, request_id)
    ns["_on_resource_run_confirmation_requested"](window, {"request_id": 1, "name": "MAH"})
    old = dialogs[-1]
    old.open.assert_called_once()
    window._on_resource_run_confirmation_closed(1)
    old.reject.assert_called_once()
    runner._resource_run_confirm_request_id = 2
    ns["_on_resource_run_confirmation_requested"](window, {"request_id": 2})
    current = dialogs[-1]
    old.finish(1)
    runner.submit_resource_run_confirmation.assert_called_with(True, 1)
    assert window._resource_run_confirm_dialog is current
    window._on_resource_run_confirmation_closed(1)
    current.reject.assert_not_called()
    current.finish(0)
    assert window._resource_run_confirm_dialog is None
    runner.submit_resource_run_confirmation.assert_called_with(False, 2)



def test_dialog_creation_failure_rejects_current_confirmation(monkeypatch):
    factory = Mock(side_effect=RuntimeError("dialog failed"))
    install_fake_module(monkeypatch, "app.widget.resource_run_confirm_dialog", ResourceRunConfirmDialog=factory)
    ns = {"logger": Mock()}
    load_definitions("app/view/main_window/main_window.py", {
        "_on_resource_run_confirmation_requested", "_on_resource_run_confirmation_closed",
    }, ns, "MainWindow")
    runner = SimpleNamespace(_resource_run_confirm_future=SimpleNamespace(done=lambda: False),
                             _resource_run_confirm_request_id=3, need_stop=False, _shutdown_requested=False,
                             submit_resource_run_confirmation=Mock())
    window = SimpleNamespace(service_coordinator=SimpleNamespace(task_runner=runner),
                             _resource_run_confirm_dialog=None, _resource_run_confirm_request_id=None)
    window._on_resource_run_confirmation_closed = lambda request_id: ns["_on_resource_run_confirmation_closed"](window, request_id)
    ns["_on_resource_run_confirmation_requested"](window, {"request_id": 3})
    runner.submit_resource_run_confirmation.assert_called_once_with(False, 3)


def test_repository_label_escapes_attribute_quotes_without_opening_links():
    label = Mock()
    ns = {"BodyLabel": Mock(return_value=label),
          "Qt": SimpleNamespace(TextInteractionFlag=SimpleNamespace(TextSelectableByMouse=1, LinksAccessibleByMouse=2),
                                TextFormat=SimpleNamespace(RichText=1))}
    load_definitions("app/widget/resource_run_confirm_dialog.py", {"_github_url_label"}, ns, "ResourceRunConfirmDialog")
    ns["_github_url_label"](object(), 'https://example.test/a"b?c=d&e=f', object())
    assert '&quot;' in label.setText.call_args.args[0]
    assert '&amp;' in label.setText.call_args.args[0]



def test_contact_rich_text_retains_links_without_image_loading():
    renderer = Mock(return_value='<p>Contact <a href="https://example.test">author</a><img src="https://example.test/pic.png"></p>')
    ns = {"re": re, "markdown": SimpleNamespace(markdown=renderer)}
    load_definitions("app/widget/resource_run_confirm_dialog.py", {"_render_contact_html"}, ns)
    output = ns["_render_contact_html"]("contact source")
    assert '<a href="https://example.test">author</a>' in output
    assert "<img" not in output and "pic.png" not in output
    renderer.assert_called_once_with("contact source")
