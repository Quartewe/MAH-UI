"""Validate view contracts with extracted source and isolated offscreen widgets."""
import ast
import copy
import math
from pathlib import Path
import re
from types import SimpleNamespace, MethodType
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
WINDOW = "app/view/main_window/main_window.py"
SPLITTER = "app/view/task_interface/components/panel_splitter.py"
ITEM = "app/view/task_interface/components/ListItem.py"
DASHBOARD = "app/view/dashboard_interface/dashboard_interface.py"


def methods(path, owner, names, **globals_):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner)
    selected = [copy.deepcopy(n) for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert {n.name for n in selected} == set(names)
    scope = {"__builtins__": __builtins__, **globals_}
    code = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *selected], type_ignores=[])
    exec(compile(ast.fix_missing_locations(code), str(ROOT / path), "exec"), scope)
    return {name: scope[name] for name in names}


def bound(path, owner, names, state, **globals_):
    for name, func in methods(path, owner, names, **globals_).items():
        setattr(state, name, MethodType(func, state))
    return state


def config(values):
    result = SimpleNamespace(**{name: name for name in values})
    result.get = values.get
    result.set = lambda key, value: values.__setitem__(key, value)
    return result


@pytest.mark.parametrize("page,last,wanted", [("home", "task", "home"), ("last", "task", "task"), ("monitor", "home", "monitor"), ("missing", "task", "home")])
def test_startup_page_resolution(page, last, wanted):
    values = {"startup_page": page, "last_active_page": last}
    names = {key: object() for key in ("home", "task", "monitor", "schedule", "setting")}
    state = SimpleNamespace(**dict(zip(("DashboardInterface", "TaskInterface", "MonitorInterface", "ScheduleInterface", "SettingInterface"), names.values())))
    bound(WINDOW, "MainWindow", ["_startup_page_interface_map", "_resolve_startup_interface", "_save_last_active_page"], state, cfg=config(values), logger=Mock())
    assert state._resolve_startup_interface() is names[wanted]
    state.stackedWidget = SimpleNamespace(currentWidget=lambda: names["schedule"])
    state._save_last_active_page()
    assert values["last_active_page"] == "schedule"
    state.stackedWidget.currentWidget = lambda: object()
    state._save_last_active_page()
    assert values["last_active_page"] == "schedule"


@pytest.mark.parametrize("running", [False, True])
def test_home_start_respects_running_task(running):
    start = Mock()
    state = SimpleNamespace(switchTo=Mock(), TaskInterface=SimpleNamespace(_on_run_button_clicked=start), service_coordinator=SimpleNamespace(task_runner=SimpleNamespace(is_running=running)))
    methods(WINDOW, "MainWindow", ["_start_from_dashboard"])["_start_from_dashboard"](state)
    assert start.call_count == (0 if running else 1)


def test_task_panel_preserves_normal_filter_and_special_switch():
    toolbar = Mock(return_value=Mock())
    policy = Mock()
    policy.Policy = SimpleNamespace(Expanding=1, Preferred=2, Fixed=3)
    state = SimpleNamespace(service_coordinator=object())
    fn = methods("app/view/task_interface/task_interface_ui.py", "UI_TaskInterface", ["_init_control_panel"],
        TaskListToolBarWidget=toolbar, ConfigListToolBarWidget=Mock(return_value=Mock()),
        StartBarWidget=Mock(return_value=Mock()), QWidget=Mock(return_value=Mock()),
        QVBoxLayout=Mock(return_value=Mock()), QSizePolicy=policy,
        panel_column_margins=lambda _: (0, 0, 10, 0), PANEL_SECTION_SPACING=8,
        Qt=SimpleNamespace(AlignmentFlag=SimpleNamespace(AlignTop=1)))["_init_control_panel"]
    fn(state)
    toolbar.assert_called_once_with(service_coordinator=state.service_coordinator, task_filter_mode="normal")


@pytest.mark.parametrize("visited", [False, True])
def test_unvisited_task_panel_does_not_overwrite_saved_layout(visited):
    state = SimpleNamespace(_panel_layout_initialized=visited, main_splitter=Mock())
    fn = methods("app/view/task_interface/task_interface_logic.py", "TaskInterface", ["save_panel_layout"])["save_panel_layout"]
    fn(state)
    assert state.main_splitter.save_layout_to_config.call_count == int(visited)


@pytest.mark.parametrize("total,task,log", [(1200, 400, 400), (900, 800, 800), (900, 0, 0), (1800, 300, 120), (300, 100, 100)])
def test_panel_widths_preserve_option_space(total, task, log):
    resolve = methods(SPLITTER, "TaskInterfacePanelSplitter", ["_resolve_panel_sizes"], LOG_PANEL_MIN_WIDTH=320)["_resolve_panel_sizes"]
    sizes = resolve(None, total, task=task, log=log)
    assert sum(sizes) == total
    assert min(sizes) >= 0
    assert sizes[1] >= total // 3
    assert sizes[0] <= total * 2 // 3 and sizes[2] <= total * 2 // 3


@pytest.mark.parametrize("value", ["-1,1,1", "nan,1,1", "inf,1,1", "0,0,0", "1,2", "wrong"])
def test_invalid_saved_panel_widths_are_rejected(value):
    cfg = config({"task_interface_panel_layout": value})
    state = SimpleNamespace(sizes=lambda: [300, 300, 300], _apply_ratio_sizes=Mock())
    fn = methods(SPLITTER, "TaskInterfacePanelSplitter", ["restore_layout_from_config"], cfg=cfg, math=math)["restore_layout_from_config"]
    assert fn(state) is False
    state._apply_ratio_sizes.assert_not_called()


def test_base_summary_uses_labels_and_updates():
    state = SimpleNamespace(service_coordinator=None, task=SimpleNamespace(item_id="resource", task_option={"resource": "r"}, is_base_task=lambda: True), interface={"resource": [{"name": "r", "label": "Resource label"}], "controller": [{"name": "a", "label": "ADB label"}]}, option_label=Mock())
    names = ["_set_option_summary", "_named_entry_label", "_base_task_option_summary", "_update_option_display"]
    tooltip = Mock()
    bound(ITEM, "TaskListItem", names, state, _CONTROLLER_="controller", _RESOURCE_="resource", apply_fluent_tooltip=tooltip)
    state._update_option_display()
    state.option_label.setText.assert_called_with("Resource label")
    tooltip.assert_called_with(state.option_label, "Resource label")
    state.task.item_id = "controller"
    state.task.task_option = {"controller_type": "a"}
    state._update_option_display()
    state.option_label.setText.assert_called_with("ADB label")
    tooltip.assert_called_with(state.option_label, "ADB label")
    state.task.task_option = {"controller_type": "new-controller"}
    assert state._base_task_option_summary() == "new-controller"
    state._set_option_summary(" ")
    state.option_label.setText.assert_called_with("")
    tooltip.assert_called_with(state.option_label, "")
    assert state._option_full_text == ""


def test_hover_maps_row_widgets_and_ignores_unattached_rows():
    rows = [object(), object()]
    delegate = SimpleNamespace(hoverRow=-1, setHoverRow=Mock())
    state = SimpleNamespace(count=lambda: 2, item=lambda i: i, itemWidget=lambda i: rows[i], delegate=delegate, viewport=lambda: SimpleNamespace(update=Mock()))
    fn = methods("app/view/task_interface/components/ListWidget.py", "BaseListWidget", ["set_hover_item_widget"])["set_hover_item_widget"]
    fn(state, rows[1]); delegate.setHoverRow.assert_called_once_with(1)
    fn(state, object()); assert delegate.setHoverRow.call_count == 1
    fn(state, None); assert delegate.setHoverRow.call_count == 1


def test_cover_precedence_and_missing_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bundle = tmp_path / "bundle"; bundle.mkdir()
    icon = bundle / "logo.png"; icon.write_bytes(b"local-image")
    cover = bundle / "dashboard.webp"; cover.write_bytes(b"local-image")
    custom = tmp_path / "custom.png"; custom.write_bytes(b"local-image")
    (tmp_path / "dashboard.jpg").write_bytes(b"cwd-fallback")
    state = SimpleNamespace(service_coordinator=SimpleNamespace(_interface_path=bundle / "interface.json"), _get_interface_metadata=lambda: {"icon": "logo.png"})
    fn = methods(DASHBOARD, "DashboardInterface", ["_resolve_hero_cover_path"], Path=Path)["_resolve_hero_cover_path"]
    assert fn(state, str(custom)) == str(custom)
    assert fn(state, "missing") == str(cover)
    config_tree = ast.parse((ROOT / "app/common/config.py").read_text(encoding="utf-8"))
    config_class = next(node for node in config_tree.body if isinstance(node, ast.ClassDef) and node.name == "Config")
    cover_item = next(node for node in config_class.body if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "home_cover_image_path" for t in node.targets))
    assert isinstance(cover_item.value.args[2], ast.Constant)
    assert fn(state, cover_item.value.args[2].value) == str(cover)
    cover.unlink()
    assert fn(state, "") == str(icon)


def test_missing_cover_edit_preserves_saved_selection(tmp_path):
    values = {"home_cover_image_path": "previous.png"}; bus = Mock(); field = Mock()
    state = SimpleNamespace(home_cover_image_card=SimpleNamespace(lineEdit=field), tr=lambda s: s)
    fn = methods("app/view/setting_interface/setting_interface.py", "SettingInterface", ["_update_home_cover_image"], Path=Path, cfg=config(values), signalBus=bus)["_update_home_cover_image"]
    fn(state, str(tmp_path / "missing"), True)
    assert values["home_cover_image_path"] == "previous.png"
    bus.home_cover_image_changed.emit.assert_not_called()
    fn(state, "")
    assert values["home_cover_image_path"] == ""
    bus.home_cover_image_changed.emit.assert_called_once_with("")


def test_preview_bounds_fit_portrait_without_capturing():
    names = ["set_preview_bounds", "_update_component_size"]
    state = SimpleNamespace(_current_pil_image=SimpleNamespace(size=(720, 1280)), preview_card=Mock(), preview_label=Mock(), setFixedSize=Mock(), _refresh_preview_image=Mock())
    bound("app/view/task_interface/components/MonitorWidget.py", "MonitorWidget", names, state)
    state.set_preview_bounds(640, 360)
    assert (state._monitor_width, state._monitor_height) == (202, 360)
    state._refresh_preview_image.assert_called_once_with()


def test_release_notes_use_shared_safe_names_and_version_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scope = source_view("app/utils/release_notes.py", logger=Mock())
    project = scope["resolve_project_name"]({"name": "../MAH/test"})
    assert project == "MAH_test"
    for version in ("v1.9.0", "v1.10.0-beta.2", "v1.10.0"):
        written = scope["save_release_note"](project, version, version)
        assert written.resolve().is_relative_to(tmp_path)
    assert list(scope["load_release_notes"](project)) == ["v1.10.0", "v1.10.0-beta.2", "v1.9.0"]


def source_view(path, **scope):
    """Only UI/stdlib imports survive; app dependencies are explicitly provided."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    allowed = {"__future__", "pathlib", "re", "typing", "math", "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "qfluentwidgets"}
    body = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").startswith("app."):
                continue
            assert node.module in allowed
        elif isinstance(node, ast.Import):
            assert all(alias.name in allowed for alias in node.names)
        body.append(node)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(ROOT / path), "exec"), scope)
    return scope


def test_dashboard_and_splitter_offscreen(tmp_path):
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QColor, QPixmap, QFont, QFontDatabase, QPainter, QPalette
    from PySide6.QtWidgets import QApplication, QLabel, QWidget
    from qfluentwidgets import PrimaryPushButton, ScrollArea, setFontFamilies
    import re

    app = QApplication.instance() or QApplication([])
    # Offscreen Qt on Windows does not populate the native font database.
    local_font = Path("C:/Windows/Fonts/msyh.ttc")
    if local_font.is_file():
        font_id = QFontDatabase.addApplicationFont(str(local_font))
        assert font_id >= 0
        families = QFontDatabase.applicationFontFamilies(font_id)
        app.setFont(QFont(families[0]))
        setFontFamilies(families, save=False)
    tree = ast.parse((ROOT / ITEM).read_text(encoding="utf-8"))
    label_node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "OptionLabel")
    label_scope = dict(QLabel=QLabel, QColor=QColor, QTimer=QTimer, QPainter=QPainter, QPalette=QPalette, re=re)
    exec(compile(ast.Module(body=[label_node], type_ignores=[]), str(ROOT / ITEM), "exec"), label_scope)
    Label = label_scope["OptionLabel"]
    logo = QPixmap(100, 100); logo.fill(QColor("#389072"))
    values = {"home_cover_image_path": "", "task_interface_panel_layout": "0.25,0.5,0.25"}
    cfg = config(values)
    scope = source_view(DASHBOARD, cfg=cfg, signalBus=Mock(), version_meta=SimpleNamespace(__version__="test"), ServiceCoordinator=object, OptionLabel=Label, load_app_logo_pixmap=lambda: logo, render_markdown=lambda s: s, apply_rich_text_html=lambda label, html: label.setText(html), apply_fluent_tooltip=Mock(), load_release_notes=lambda _: {"v1.2.0": "Local update note"}, resolve_project_name=lambda _: "MAH")
    # Replace this method-local Maa import before any widget construction.
    scope["_read_maafw_version"] = lambda: "test-framework"
    coordinator = SimpleNamespace(task_service=SimpleNamespace(interface={"name": "MAH", "version": "1.0", "description": "Local dashboard"}), interface_manager=SimpleNamespace(resolve_display_name=lambda _: "MAH"), _interface_path=None)
    start = Mock(); home = scope["DashboardInterface"](coordinator, start_task=start)
    home.resize(1100, 750); home.show(); app.processEvents()
    buttons = home.findChildren(PrimaryPushButton)
    assert len(buttons) == 1
    buttons[0].click(); start.assert_called_once_with()
    assert home._hero_title_label.text() == "MAH"
    scroll = home.findChild(ScrollArea)
    assert scroll.widget().width() <= scroll.viewport().width()
    assert home._hero_card.geometry().right() < scroll.widget().width()
    assert home.findChild(QLabel, "V5HeroVersion").wordWrap()
    assert home.grab().save(str(tmp_path / "dashboard-preview.png"))
    splitter_scope = source_view(SPLITTER, cfg=cfg)
    splitter = splitter_scope["TaskInterfacePanelSplitter"]()
    for _ in range(3): splitter.addWidget(QWidget())
    splitter.resize(1200, 400); splitter.show(); app.processEvents()
    assert splitter.restore_layout_from_config()
    sizes = splitter.sizes(); assert sizes[1] > sizes[0] and sizes[1] > sizes[2]
    splitter.save_layout_to_config()
    assert len(values["task_interface_panel_layout"].split(",")) == 3
    splitter.reset_saved_layout()
    assert max(splitter.sizes()) - min(splitter.sizes()) <= 1
    home.close(); splitter.close(); app.processEvents()
