from copy import deepcopy

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from qfluentwidgets import PasswordLineEdit, TextEdit

from tests.option_extension_support import memory_crypto, SECRET_OPTION, HOTKEY_OPTION
from app.core.service.Option_Service import OptionService
from app.core.utils.option_secret import decrypt_option_tree
from app.core.utils.option_binding import get_active_target_entry
from app.view.task_interface.components.Option_Framework.OptionFormWidget import OptionFormWidget
from app.view.task_interface.components.Option_Framework.items.hotkey import HotkeyOptionItem
from app.view.task_interface.components.Option_Framework.items.checkbox import CheckBoxOptionItem
from app.common.signal_bus import signalBus


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


def test_password_and_multiline_group_save_reload(qt_app, memory_crypto):
    service = OptionService.__new__(OptionService)
    schema = deepcopy(SECRET_OPTION)
    schema["inputs"].append({"name": "notes", "multiline": True, "height": 145})
    form_def = service.process_option_def(schema, {"secret": schema}, "secret")
    form = OptionFormWidget()
    restored = OptionFormWidget()
    try:
        form.build_from_structure({"secret": form_def})
        fields = form.option_items["secret"].control_widget
        assert set(fields) == {"password", "user", "notes"}
        assert isinstance(fields["password"], PasswordLineEdit)
        assert fields["password"].text() == ""
        assert isinstance(fields["notes"], TextEdit)
        assert fields["notes"].height() == 145
        fields["password"].setText("local secret")
        fields["notes"].setPlainText("line one\nline two")
        saved = form.get_options()
        assert saved["secret"]["value"]["password"] != "local secret"
        assert form._task_config_snapshot["secret"]["value"]["password"] == "local secret"
        restored.build_from_structure({"secret": form_def}, saved)
        assert restored.option_items["secret"].control_widget["password"].text() == "local secret"
        assert restored.option_items["secret"].control_widget["notes"].toPlainText() == "line one\nline two"
        assert decrypt_option_tree(restored.get_options(), {"secret": form_def}) == decrypt_option_tree(saved, {"secret": form_def})
    finally:
        form.close()
        restored.close()


def test_hotkey_local_event_save_load_and_cancel(qt_app):
    item = HotkeyOptionItem("hotkey", deepcopy(HOTKEY_OPTION))
    try:
        changes = []
        item.option_changed.connect(lambda key, value: changes.append(dict(value)))
        button = item.control_widget["key"]
        button._start_capture()
        # Direct local QKeyEvent delivery; no QtTest OS input or global hooks.
        button.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_B,
                                       Qt.KeyboardModifier.ControlModifier))
        assert item.get_option() == {"value": {"key": "Ctrl+B"}}
        assert changes == [{"key": "Ctrl+B"}]
        button._start_capture()
        button.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                       Qt.KeyboardModifier.NoModifier))
        assert item.get_option()["value"]["key"] == "Ctrl+B"
        item.set_value({"value": {"key": "Alt+F2"}})
        assert button.key() == "Alt+F2"
    finally:
        item.close()


def test_hidden_password_and_multiline_survive_form_reload(qt_app, memory_crypto):
    service = OptionService.__new__(OptionService)
    schema = deepcopy(SECRET_OPTION)
    schema["inputs"].append({"name": "notes", "multiline": True})
    options = {"secret": schema, "parent": {"type": "select", "cases": [
        {"name": "off"}, {"name": "on", "option": ["secret"]}
    ]}}
    structure = {"parent": service.process_option_def(options["parent"], options, "parent")}
    config = {"parent": {"value": "off", "children": {"parent_child_on_secret_0": {
        "value": {"password": "hidden password", "user": "guest", "notes": "one\ntwo"}, "hidden": True
    }}}}
    form = OptionFormWidget()
    try:
        form.build_from_structure(structure, config)
        saved = decrypt_option_tree(form.get_options(), structure)
        child = saved["parent"]["children"]["secret"]
        assert child["hidden"] is True
        assert child["value"]["password"] == "hidden password"
        assert child["value"]["notes"] == "one\ntwo"
        parent = form.option_items["parent"]
        parent.set_value("on")
        child_widget = parent.get_child_widgets_for_value("on")[0]
        assert child_widget.control_widget["password"].text() == "hidden password"
    finally:
        form.close()


def test_form_binding_preserves_other_password_buckets_and_hotkey(qt_app, memory_crypto):
    structure = {"secret": deepcopy(SECRET_OPTION), "hotkey": deepcopy(HOTKEY_OPTION)}
    structure["hotkey"]["binding"] = ["secret"]
    config = {"secret": [
        {"value": {"password": "first", "user": "guest"}, "hotkey": {"value": {"key": "Ctrl+A"}}},
        {"value": {"password": "second", "user": "guest"}, "hotkey": {"value": {"key": "Alt+B"}}},
    ], "_binding_active": {"secret": {"password": "second", "user": "guest"}}}
    form = OptionFormWidget()
    try:
        form.build_from_structure(structure, config)
        assert form.option_items["hotkey"].get_option()["value"]["key"] == "Alt+B"
        saved = form.get_options()
        active = get_active_target_entry(saved, "secret")
        assert memory_crypto.decrypt_text(active["value"]["password"]) == "second"
        assert decrypt_option_tree(saved, structure)["secret"] == config["secret"]
        form.apply_config(saved)
        assert form.option_items["hotkey"].get_option()["value"]["key"] == "Alt+B"
    finally:
        form.close()


def test_checkbox_max_rejects_new_selection_and_min_warns(qt_app):
    item = CheckBoxOptionItem("check", {"type": "checkbox", "min_count": 1, "max_count": 1,
                                       "cases": [{"name": "a"}, {"name": "b"}]})
    warnings = []
    handler = lambda level, text: warnings.append((level, text))
    signalBus.info_bar_requested.connect(handler)
    try:
        first, second = item._checkbox_widgets
        first.setChecked(True)
        second.setChecked(True)
        assert item.get_option()["value"] == ["a"]
        assert not second.isChecked()
        first.setChecked(False)
        assert item.get_option()["value"] == []
        assert len(warnings) == 2
        item.set_value(["a", "b"])
        assert item.get_option()["value"] == ["a"]
    finally:
        signalBus.info_bar_requested.disconnect(handler)
        item.close()
