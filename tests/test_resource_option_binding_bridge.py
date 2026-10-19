"""Resource binding bridge: local widgets, temp JSON and in-memory services only."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from tests.option_extension_support import memory_crypto, HOTKEY_OPTION, SECRET_OPTION
from app.common.constants import _CONTROLLER_, _RESOURCE_
from app.core.service.Option_Service import OptionService
from app.core.utils.option_binding import get_active_target_entry
from app.core.utils.option_secret import (
    PASSWORD_MASK,
    decrypt_option_tree,
    encrypt_option_tree,
    mask_option_tree,
)
from app.core.utils.pipeline_helper import get_pipeline_override_from_task_option
from app.view.task_interface.components.Option_Framework.OptionFormWidget import OptionFormWidget
from app.view.task_interface.components.Option_Widget_Mixin.ResourceSettingMixin import ResourceSettingMixin


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


class ResourceBridge:
    """Bind only the resource methods under review; no OptionWidget/App exists."""

    _get_current_resource_dict = ResourceSettingMixin._get_current_resource_dict
    _get_current_controller_name = ResourceSettingMixin._get_current_controller_name
    _build_resource_option_form_structure = ResourceSettingMixin._build_resource_option_form_structure
    _update_resource_options = ResourceSettingMixin._update_resource_options
    _update_resource_options_hidden_state = ResourceSettingMixin._update_resource_options_hidden_state
    _connect_resource_option_signals = ResourceSettingMixin._connect_resource_option_signals
    _connect_resource_child_option_signals = ResourceSettingMixin._connect_resource_child_option_signals
    _on_resource_option_changed = ResourceSettingMixin._on_resource_option_changed


class MemoryTaskService:
    def __init__(self, interface, options, path):
        self.interface = interface
        self.task = SimpleNamespace(task_option=encrypt_option_tree(options, interface["option"]))
        self.path = path
        self.saved = []

    def get_task(self, task_id):
        if task_id == _RESOURCE_:
            return self.task
        if task_id == _CONTROLLER_:
            return SimpleNamespace(task_option={"controller_type": "Desktop"})
        return None

    def update_task(self, task):
        assert task is self.task
        # Mirror TaskService encryption and a JSON persistence boundary in tmp_path.
        data = encrypt_option_tree(task.task_option, self.interface["option"])
        self.path.write_text(json.dumps(data), encoding="utf-8")
        task.task_option = json.loads(self.path.read_text(encoding="utf-8"))
        self.saved.append(deepcopy(task.task_option))
        return True


@pytest.fixture
def bridge_factory(qt_app, memory_crypto, tmp_path):
    bridges = []

    def create(*, password_target=False, global_hotkey=False, detached_options=False):
        options = {
            "target": {"type": "input", "inputs": [
                {"name": "identity", "password": password_target}
            ]},
            "hotkey": {**deepcopy(HOTKEY_OPTION), "binding": ["target"]},
            "secret": {**deepcopy(SECRET_OPTION), "binding": ["target"]},
            "side_target": {"type": "select", "cases": [
                {"name": "side-first"}, {"name": "side-second"}
            ]},
            "side_hotkey": {**deepcopy(HOTKEY_OPTION), "binding": ["side_target"]},
        }
        interface = {
            "option": options,
            "resource": [
                {"name": "Main", "option": ["target", "hotkey", "secret"]},
                {"name": "Other", "option": ["side_target", "side_hotkey"]},
            ],
        }
        resource_options = {
            "target": [
                {"value": {"identity": "first"},
                 "hotkey": {"value": {"key": "Ctrl+A"}},
                 "secret": {"value": {"password": "secret-first", "user": "guest"}}},
                {"value": {"identity": "second"},
                 "hotkey": {"value": {"key": "Alt+B"}},
                 "secret": {"value": {"password": "secret-second", "user": "guest"}}},
            ],
            "side_target": [
                {"value": "side-first", "side_hotkey": {"value": {"key": "Ctrl+D"}}},
                {"value": "side-second", "side_hotkey": {"value": {"key": "Ctrl+E"}}},
            ],
            "_binding_active": {"target": {"identity": "second"}, "side_target": "side-second"},
        }
        if global_hotkey:
            resource_options["hotkey"] = {"value": {"key": "Ctrl+C"}}
        service = MemoryTaskService(
            interface,
            {"resource": "Main", "resource_options": resource_options},
            tmp_path / f"resource-{len(bridges)}.json",
        )
        events = []
        signal_bus = SimpleNamespace(option_updated=SimpleNamespace(emit=events.append))
        option_service = OptionService(service, signal_bus)
        option_service.current_task_id = _RESOURCE_
        option_service.current_options = (
            deepcopy(service.task.task_option) if detached_options else service.task.task_option
        )
        bridge = ResourceBridge()
        bridge.service_coordinator = SimpleNamespace(
            interface=interface, option_service=option_service, task=service
        )
        bridge.current_config = {"resource": "Main"}
        bridge.current_controller_label = "Desktop"
        bridge.resource_mapping = {"Desktop": interface["resource"]}
        bridge.resource_option_form_widget = OptionFormWidget()
        bridge.task_service = service
        bridge.events = events
        bridges.append(bridge)
        bridge._update_resource_options()
        return bridge

    yield create
    for bridge in bridges:
        bridge.resource_option_form_widget.close()


def emit_change(bridge, key, value):
    item = bridge.resource_option_form_widget.option_items[key]
    item.set_value(value)
    # Deliver the same local Qt signal as the controls, without system input.
    item.option_changed.emit(key, item.current_value)


def pipeline(bridge):
    return get_pipeline_override_from_task_option(
        bridge.service_coordinator.interface,
        bridge.task_service.task.task_option,
        _RESOURCE_,
        "Win32",
    )


@pytest.mark.parametrize("password_target", [False, True])
def test_second_bucket_save_reload_preserves_active_and_other_resource(bridge_factory, password_target):
    bridge = bridge_factory(password_target=password_target)
    form = bridge.resource_option_form_widget
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Alt+B"
    emit_change(bridge, "hotkey", {"value": {"key": "Ctrl+Z"}})

    saved = bridge.task_service.saved[-1]["resource_options"]
    assert get_active_target_entry(saved, "target")["value"] == saved["target"][1]["value"]
    assert saved["_binding_active"]["target"] == saved["target"][1]["value"]
    if password_target:
        assert saved["target"][1]["value"]["identity"] != "second"
    assert saved["_binding_active"]["side_target"] == "side-second"
    assert saved["side_target"]["hidden"] is True
    assert saved["side_target"]["value"][1]["side_hotkey"]["value"]["key"] == "Ctrl+E"
    assert pipeline(bridge)["Press"]["key"] == 90
    assert pipeline(bridge)["Login"]["text"] == "secret-second"

    current = bridge.service_coordinator.option_service.current_options
    assert current["resource_options"] == saved
    assert not {"target", "hotkey", "secret"}.intersection(current)
    bridge._update_resource_options()
    assert form.option_items["target"].get_option()["value"] == {"identity": "second"}
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Ctrl+Z"
    assert not form.binding_global_switches["hotkey"].isChecked()


@pytest.mark.parametrize("detached_options", [False, True])
def test_global_local_switch_removes_root_source_and_keeps_nested_service_state(bridge_factory, detached_options):
    bridge = bridge_factory(global_hotkey=True, detached_options=detached_options)
    form = bridge.resource_option_form_widget
    assert form.binding_global_switches["hotkey"].isChecked()
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Ctrl+C"
    form.binding_global_switches["hotkey"].setChecked(False)
    emit_change(bridge, "hotkey", {"value": {"key": "Ctrl+Z"}})

    saved = bridge.task_service.saved[-1]["resource_options"]
    assert "hotkey" not in saved
    assert saved["target"][0]["hotkey"]["value"]["key"] == "Ctrl+A"
    assert saved["target"][1]["hotkey"]["value"]["key"] == "Ctrl+Z"
    assert pipeline(bridge)["Press"]["key"] == 90
    current = bridge.service_coordinator.option_service.current_options
    assert "hotkey" not in current
    assert "hotkey" not in current["resource_options"]

    form.binding_global_switches["hotkey"].setChecked(True)
    emit_change(bridge, "hotkey", {"value": {"key": "Ctrl+Y"}})
    assert pipeline(bridge)["Press"]["key"] == 89
    saved = bridge.task_service.saved[-1]["resource_options"]
    assert saved["hotkey"]["value"]["key"] == "Ctrl+Y"
    assert saved["target"][1]["hotkey"]["value"]["key"] == "Ctrl+Z"
    bridge._update_resource_options()
    assert form.binding_global_switches["hotkey"].isChecked()
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Ctrl+Y"


def test_target_change_restores_existing_sources_before_saving(bridge_factory):
    bridge = bridge_factory(password_target=True)
    form = bridge.resource_option_form_widget
    emit_change(bridge, "target", {"value": {"identity": "first"}})
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Ctrl+A"
    assert pipeline(bridge)["Press"]["key"] == 65
    assert pipeline(bridge)["Login"]["text"] == "secret-first"
    emit_change(bridge, "target", {"value": {"identity": "second"}})
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Alt+B"
    assert pipeline(bridge)["Press"]["key"] == 66
    assert pipeline(bridge)["Login"]["text"] == "secret-second"
    saved = bridge.task_service.saved[-1]["resource_options"]
    assert saved["target"][0]["hotkey"]["value"]["key"] == "Ctrl+A"
    assert saved["target"][1]["hotkey"]["value"]["key"] == "Alt+B"


@pytest.mark.parametrize("hide_path", ["hidden_state", "save_callback"])
def test_resource_hide_and_restore_keeps_password_target_arrays(bridge_factory, hide_path):
    bridge = bridge_factory(password_target=True)
    options = bridge.service_coordinator.interface["option"]
    original = decrypt_option_tree(bridge.task_service.task.task_option, options)
    bridge.current_config["resource"] = "Other"
    if hide_path == "hidden_state":
        bridge._update_resource_options_hidden_state(["side_target", "side_hotkey"])
    bridge._update_resource_options()
    emit_change(bridge, "side_hotkey", {"value": {"key": "Ctrl+F"}})

    saved = bridge.task_service.saved[-1]["resource_options"]
    assert saved["target"]["hidden"] is True
    assert isinstance(saved["target"]["value"], list)
    assert saved["_binding_active"]["target"] == saved["target"]["value"][1]["value"]
    plain = decrypt_option_tree(saved, options)
    assert plain["target"]["value"] == original["resource_options"]["target"]
    assert pipeline(bridge)["Press"]["key"] == 70

    bridge.current_config["resource"] = "Main"
    bridge._update_resource_options_hidden_state(["target", "hotkey", "secret"])
    bridge._update_resource_options()
    form = bridge.resource_option_form_widget
    assert form.option_items["target"].get_option()["value"] == {"identity": "second"}
    assert form.option_items["hotkey"].get_option()["value"]["key"] == "Alt+B"
    assert pipeline(bridge)["Press"]["key"] == 66
    assert pipeline(bridge)["Login"]["text"] == "secret-second"
    saved = bridge.task_service.task.task_option["resource_options"]
    assert saved["side_target"]["hidden"] is True
    assert saved["side_target"]["value"][1]["side_hotkey"]["value"]["key"] == "Ctrl+F"


def test_hidden_bucket_transform_keeps_metadata_and_masks_nested_secrets(memory_crypto):
    options = {
        "target": {"type": "input", "inputs": [{"name": "identity", "password": True}]},
        "secret": SECRET_OPTION,
    }
    data = {
        "target": {"hidden": True, "retained": {"version": 1}, "value": [
            {"value": {"identity": "first"},
             "secret": {"value": {"password": "nested", "user": "guest"}}}
        ]},
        "_binding_active": {"target": {"identity": "first"}},
    }
    encrypted = encrypt_option_tree(data, options)
    assert encrypted["target"]["value"][0]["value"] == encrypted["_binding_active"]["target"]
    assert decrypt_option_tree(encrypted, options) == data
    assert encrypt_option_tree(encrypted, options) == encrypted
    masked = mask_option_tree(encrypted, options)
    assert masked["target"]["retained"] == {"version": 1}
    assert masked["target"]["value"][0]["value"]["identity"] == PASSWORD_MASK
    assert masked["target"]["value"][0]["secret"]["value"]["password"] == PASSWORD_MASK
    assert masked["target"]["value"][0]["secret"]["value"]["user"] == "guest"
