"""Pure wire conversion tests: load only the stdlib-only codec, never app.utils.__init__."""
import ast
import base64
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import zlib

import pytest


_spec = importlib.util.spec_from_file_location(
    "mah_config_share_codec", Path(__file__).resolve().parents[1] / "app/utils/config_share.py"
)
share = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = share
_spec.loader.exec_module(share)


@pytest.fixture
def interface():
    return {
        "name": "MAH", "version": "v1", "metadata": {"resource_version": "res2"},
        "resource": [{"name": "Official_CN"}],
        "task": [{"name": "T", "option": ["stage", "script"]}],
        "option": {
            "stage": {"cases": [{"name": "A"}, {"name": "B"}]},
            "script": {"binding": ["stage"], "cases": [
                {"name": "file", "option": ["file"]}, {"name": "manual", "option": ["manual"]},
            ]},
            "file": {"type": "input", "inputs": [{"name": "path", "default": "default.json"}, {"name": "token", "password": True}]},
            "manual": {"type": "input", "inputs": [{"name": "value"}, {"name": "legacy"}]},
            "outside": {"cases": [{"name": "x"}]},
        },
    }


def tree():
    def bucket(stage, path):
        return {"value": stage, "script": {"value": "file", "branches": {
            "file": {"file": {"value": {"path": path, "token": "plaintext"}}},
            "manual": {"manual": {"value": {"value": "visible", "legacy": "hidden-password"}, "encrypted_values": {"legacy": "ciphertext"}}},
        }}}
    return {"stage": [bucket("A", "a.json"), bucket("B", "b.json")],
            "_binding_active": {"stage": "B"}, "_speedrun_config": {"enabled": False, "mode": "daily"}}


def mfw(payload):
    return "MFWCFG1:" + base64.urlsafe_b64encode(zlib.compress(json.dumps(payload).encode())).decode()


def payload(options):
    return {"v": 1, "bundle": "MAH", "resource_version": "res2", "resource_name": "Official_CN",
            "tasks": [{"name": "T", "is_checked": False, "task_option": options}]}


def test_metadata_version_precedes_interface_version(interface):
    assert share.resource_version(interface) == "res2"


def test_all_binding_buckets_and_grouped_branches_survive_with_secrets_removed(interface):
    original = tree()
    normalized = share.normalize_import_options(original, interface["task"][0], interface)
    assert [entry["script"]["children"]["script_child_file_file_0"]["value"]["path"] for entry in normalized["stage"]] == ["a.json", "b.json"]
    for entry in normalized["stage"]:
        children = entry["script"]["children"]
        assert children["script_child_file_file_0"]["value"]["token"] == ""
        assert children["script_child_manual_manual_0"]["value"]["legacy"] == ""
    assert normalized["_binding_active"] == {"stage": "B"}
    assert normalized["_speedrun_config"] == original["_speedrun_config"]
    assert "plaintext" not in json.dumps(normalized) and "ciphertext" not in json.dumps(normalized)
    assert tree() == original


def test_export_roundtrip_excludes_base_tasks_and_preserves_disabled_task(interface):
    task = SimpleNamespace(name="T", is_checked=False, task_option=tree(), is_base_task=lambda: False)
    base = SimpleNamespace(name="Resource", task_option={"resource": "Official_CN"}, is_base_task=lambda: True)
    config = SimpleNamespace(name="Example", tasks=[base, task])
    code = share.encode_config_tasks(config, bundle="MAH", resource_version="res2", interface=interface)
    decoded = share.decode_import(code, interface)[0]
    assert decoded.name == "Example" and decoded.resource_name == "Official_CN"
    assert len(decoded.tasks) == 1 and decoded.tasks[0]["is_checked"] is False
    assert decoded.tasks[0]["task_option"]["_binding_active"] == {"stage": "B"}


def test_legacy_bare_input_and_flat_children_are_normalized(interface):
    options = {"script": {"value": "file", "children": {"file": {"path": "old.json", "token": "old-secret"}}}}
    normalized = share.normalize_import_options(options, interface["task"][0], interface)
    assert normalized["script"]["children"]["script_child_file_file_0"]["value"] == {"path": "old.json", "token": ""}


def test_password_ciphertext_and_missing_legacy_encrypted_field_are_cleared(interface):
    options = {"script": {"value": "file", "children": {
        "file": {"value": {"path": "a.json", "token": "gAAAA-example-cipher"}},
        "manual": {"value": {"value": "m"}, "sealed": {"legacy": "ciphertext"}},
    }}}
    normalized = share.normalize_import_options(options, interface["task"][0], interface)
    children = normalized["script"]["children"]
    assert children["script_child_file_file_0"]["value"]["token"] == ""
    assert children["script_child_manual_manual_0"]["value"]["legacy"] == ""
    assert "cipher" not in json.dumps(normalized)


def test_children_and_branches_merge_and_conflicts_are_reported(interface):
    options = {"script": {"value": "file", "children": {"file": {"value": {"path": "a"}}},
                          "branches": {"manual": {"manual": {"value": {"value": "m"}}}}}}
    assert len(share.normalize_import_options(options, interface["task"][0], interface)["script"]["children"]) == 2
    options["script"]["branches"]["file"] = {"file": {"value": {"path": "different"}}}
    with pytest.raises(share.ConfigShareError, match="Conflicting"):
        share.normalize_import_options(options, interface["task"][0], interface)


def test_resource_alias_and_version_warning(interface):
    imported = share.decode_share_payload(mfw(payload({})))
    assert share.validate_share_for_import(imported, target_bundle="local-bundle", aliases=("MAH",), target_resource_version="res3", resource_names=("Official_CN",)) == ("res2", "res3")
    with pytest.raises(share.ConfigShareError, match="Resource mismatch"):
        share.validate_share_for_import(imported, target_bundle="other", target_resource_version="res2")


def test_mxu_short_keys_use_controller_enablement_and_clear_encrypted_field(interface):
    wire = {"cn": "Android", "rn": "Official_CN", "t": [{"tn": "T", "e": False, "ec": {"Android": True}, "ov": {
        "file": {"t": "in", "v": {"path": "file.json", "token": "old"}, "ev": {"token": "sealed"}},
    }}]}
    encoder = zlib.compressobj(wbits=-15)
    raw = json.dumps(wire).encode()
    code = "MAH://tab-sharing/v1/A%2BB/" + base64.urlsafe_b64encode(encoder.compress(raw) + encoder.flush()).decode()
    imported = share.decode_import("Share\n" + code + "\nDone", interface)[0]
    assert imported.name == "A+B" and imported.tasks[0]["is_checked"] is True
    assert "sealed" not in json.dumps(imported.tasks) and "old" not in json.dumps(imported.tasks)


@pytest.mark.parametrize("name,item", [
    ("outside", {"type": "select", "caseName": "x"}),
    ("file", {"type": "hotkey", "value": "F5"}),
])
def test_mxu_reports_unrepresentable_options(interface, name, item):
    mxu = {"instances": [{"name": "test", "tasks": [{"taskName": "T", "optionValues": {name: item}}]}]}
    with pytest.raises(share.ConfigShareError):
        share.decode_import(json.dumps(mxu), interface)


def test_plugin_task_is_reported(interface):
    data = payload({})
    data["tasks"][0]["task_source"] = "plugin"
    with pytest.raises(share.ConfigShareError, match="Unavailable tasks"):
        share.validate_tasks(share.decode_share_payload(mfw(data)), interface)


@pytest.mark.parametrize("change", ["duplicate", "missing-active"])
def test_invalid_binding_identity_is_reported(interface, change):
    options = tree()
    if change == "duplicate":
        options["stage"].append(deepcopy(options["stage"][0]))
    else:
        options["_binding_active"]["stage"] = "absent"
    with pytest.raises(share.ConfigShareError):
        share.normalize_import_options(options, interface["task"][0], interface)


def test_truncated_or_trailing_compressed_data_is_rejected():
    code = mfw(payload({}))
    with pytest.raises(share.ConfigShareError):
        share.decode_share_payload(code[:-8])
    compressed = zlib.compress(json.dumps(payload({})).encode()) + b"trailing"
    with pytest.raises(share.ConfigShareError):
        share.decode_share_payload("MFWCFG1:" + base64.urlsafe_b64encode(compressed).decode())


@pytest.mark.parametrize("already_running", [False, True])
def test_import_rechecks_runner_after_confirmation_without_opening_a_dialog(already_running):
    source = Path(__file__).resolve().parents[1] / "app/view/task_interface/components/ConfigShareDialog.py"
    owner = next(node for node in ast.parse(source.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.ClassDef) and node.name == "ConfigShareDialog")
    names = {"_ensure_import_idle", "import_config"}
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == names
    runner = SimpleNamespace(is_running=already_running)

    def confirm(*args):
        runner.is_running = True
        return "yes"

    question = Mock(side_effect=confirm)
    warning = Mock()
    decode = Mock(return_value=[SimpleNamespace()])
    namespace = {
        "decode_import": decode,
        "validate_share_for_import": Mock(return_value=None),
        "validate_tasks": Mock(),
        "resource_version": Mock(return_value="1"),
        "QMessageBox": SimpleNamespace(question=question, warning=warning,
                                       StandardButton=SimpleNamespace(Yes="yes")),
    }
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), namespace)
    dialog_type = type("DialogMethods", (), {name: namespace[name] for name in names})
    dialog = dialog_type()
    save = Mock()
    dialog.coordinator = SimpleNamespace(run_manager=runner, config=SimpleNamespace(create_shared_config=save))
    dialog.config = SimpleNamespace(bundle="MAH")
    dialog.interface = {"name": "MAH", "resource": []}
    dialog.editor = SimpleNamespace(toPlainText=lambda: "test")
    dialog.file_name = ""
    dialog.accept = Mock()
    dialog.import_config()
    save.assert_not_called()
    dialog.accept.assert_not_called()
    warning.assert_called_once()
    assert "Stop the task" in warning.call_args.args[2]
    assert question.call_count == (0 if already_running else 1)
    if already_running:
        decode.assert_not_called()
