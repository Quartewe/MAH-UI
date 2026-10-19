"""Local Qt dialogs and unbound consumers only; no app or runtime construction."""
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from tests.option_extension_support import memory_crypto
from tests.task_catalog_support import interface_fixture, task_service, MemoryRepository, signals
from app.core.core import ServiceCoordinator
from app.core.service.Config_Service import ConfigService
from app.view.task_interface.components.AddTaskMessageBox import AddTaskDialog, AddConfigDialog
from app.view.task_interface.components.ListItem import TaskListItem
from app.view.task_interface.components.ListToolBarWidget import TaskListToolBarWidget


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


def test_dialog_repeated_selection_syncs_groups_and_copies_option_trees(qt_app, memory_crypto):
    service = task_service()
    original = deepcopy(service.default_option)
    parent = QWidget()
    dialog = AddTaskDialog(service.default_option, service.interface, parent=parent)
    try:
        work_buttons = dialog._task_buttons["Work"]
        assert len(work_buttons) == 2
        work_buttons[0].click()
        dialog._task_buttons["Other"][0].click()
        work_buttons[1].click()
        assert dialog._selected_task_names() == ["Work", "Other", "Work"]
        assert all(button.text().endswith("×2") for button in work_buttons)
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(1, 1),
                            Qt.MouseButton.RightButton, Qt.MouseButton.RightButton,
                            Qt.KeyboardModifier.NoModifier)
        assert dialog.eventFilter(work_buttons[0], event)
        assert dialog._selected_task_names() == ["Work", "Other"]
        assert all(button.text().endswith("×1") for button in work_buttons)
        work_buttons[0].click()
        dialog._task_buttons["Special"][0].click()
        dialog.on_confirm()
        items = dialog.get_task_items()
        assert [item.name for item in items] == ["Work", "Other", "Work", "Special"]
        assert len({item.item_id for item in items}) == 4
        assert items[-1].is_special and not items[-1].is_checked and items[-1].item_id.startswith("s_")
        items[0].task_option["secret"]["value"]["user"] = "changed"
        assert items[2].task_option["secret"]["value"]["user"] == "guest"
        assert service.default_option == original
    finally:
        dialog.close()
        parent.close()


def test_toolbar_and_row_insert_consume_whole_selection_with_one_save(memory_crypto, monkeypatch):
    service = task_service()
    selections = [service._new_interface_task(service._interface_tasks_by_name()[name])
                  for name in ("Work", "Other", "Work")]
    events = []
    coordinator = SimpleNamespace(task=service, task_service=service,
        fs_signal_bus=SimpleNamespace(fs_task_modified=SimpleNamespace(emit=events.append),
                                      fs_task_removed=SimpleNamespace(emit=events.append)))
    coordinator.insert_tasks = ServiceCoordinator.insert_tasks.__get__(coordinator)
    coordinator.delete_tasks = ServiceCoordinator.delete_tasks.__get__(coordinator)
    fake_dialog = lambda **kwargs: SimpleNamespace(exec=lambda: True, get_task_items=lambda: selections)
    toolbar_module = importlib.import_module("app.view.task_interface.components.ListToolBarWidget")
    add_module = importlib.import_module("app.view.task_interface.components.AddTaskMessageBox")
    monkeypatch.setattr(toolbar_module, "AddTaskDialog", fake_dialog)
    monkeypatch.setattr(add_module, "AddTaskDialog", fake_dialog)
    holder = SimpleNamespace(service_coordinator=coordinator, window=lambda: None,
                             _filter_task_map_by_mode=lambda mapping, interface: mapping)
    TaskListToolBarWidget.add_task(holder)
    assert len(service.config_service.saved) == 1
    assert [task.name for task in service.current_tasks[2:-1]] == ["Work", "Other", "Work"]
    assert events == service.current_tasks[2:-1]

    selections = [service._new_interface_task(service._interface_tasks_by_name()["Other"]) for _ in range(2)]
    row = SimpleNamespace(service_coordinator=coordinator, task=service.current_tasks[2], window=lambda: None)
    TaskListItem._insert_task(row)
    assert len(service.config_service.saved) == 2
    assert [task.name for task in service.current_tasks[2:-1]] == ["Work", "Other", "Other", "Other", "Work"]
    ids = [task.item_id for task in selections]
    holder.task_list = SimpleNamespace(selected_task_ids=lambda: ids)
    assert TaskListToolBarWidget.remove_selected_task(holder) == ids
    assert len(service.config_service.saved) == 3


def test_config_bundle_switch_and_duplicate_preset_row_reach_initializer(qt_app, memory_crypto, tmp_path):
    first = interface_fixture()
    second = interface_fixture()
    first["preset"] = [{"name": "A-only", "task": [{"name": "Special"}]}]
    second["preset"] = [
        {"name": "same", "label": "Plan", "task": [{"name": "Work"}]},
        {"name": "same", "label": "Plan", "task": [{"name": "Other"}, {"name": "Other"}]},
    ]
    paths = {}
    bundles = []
    for name, interface in (("A", first), ("B", second)):
        folder = tmp_path / name
        folder.mkdir()
        paths[name] = folder / "interface.json"
        paths[name].write_text(json.dumps(interface), encoding="utf-8")
        bundles.append({"name": name, "path": str(folder)})
    repo = MemoryRepository(first)
    repo.main["bundle"] = {bundle["name"]: bundle for bundle in bundles}
    bus, _ = signals()
    configs = ConfigService(repo, bus)
    service = task_service(first, configs)
    coordinator = SimpleNamespace(_interface=first, _interface_path=paths["A"],
        config_service=configs, task_service=service,
        _resolve_interface_path_from_bundle=lambda name: paths[name],
        fs_signal_bus=SimpleNamespace(fs_config_added=SimpleNamespace(emit=lambda config: None)))
    coordinator.get_presets = ServiceCoordinator.get_presets.__get__(coordinator)
    coordinator._find_preset = ServiceCoordinator._find_preset.__get__(coordinator)
    ServiceCoordinator._initialize_bootstrap_presets(coordinator)

    def selected_config_changed(config_id):
        selected = configs.get_config(config_id)
        coordinator._interface = first if selected.bundle == "A" else second
        coordinator._interface_path = paths[selected.bundle]
        service.interface = coordinator._interface
        repo.interface = coordinator._interface
        service.on_config_changed(config_id)

    configs.register_on_change(selected_config_changed)
    parent = QWidget()
    dialog = AddConfigDialog(bundles, "A", first, coordinator, parent)
    try:
        assert dialog.preset_combo.itemText(1) == "A-only"
        dialog.resource_combo.setCurrentIndex(1)
        assert [dialog.preset_combo.itemText(i) for i in (1, 2)] == ["Plan", "Plan (2)"]
        assert coordinator._interface is first
        dialog.preset_combo.setCurrentIndex(2)
        dialog.name_edit.setText("Selected B plan")
        dialog.on_confirm()
        assert dialog.get_selected_preset_name() == "same"
        assert dialog.get_selected_preset_index() == 1
        config_id = ServiceCoordinator.add_config(
            coordinator, dialog.get_config_item(), dialog.get_selected_preset_name(),
            dialog.get_selected_preset_index(),
        )
        assert config_id
        created = configs.get_config(config_id)
        assert created.bundle == "B"
        assert [task.name for task in created.tasks if not task.is_base_task()] == ["Other", "Other"]
        assert coordinator._interface is second
    finally:
        dialog.close()
        parent.close()
