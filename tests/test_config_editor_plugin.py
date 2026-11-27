"""Exercise the single-file editor in isolation, with Qt kept offscreen.

No MAH application, game controller, update worker or user configuration is
started. The host-loader fixture executes the production PluginManager while
isolating only its application-language dependency.
"""

from contextlib import contextmanager
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QPointF, Signal, Qt
from PySide6.QtGui import QCloseEvent, QColor, QImage, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QVBoxLayout, QWidget


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_PATH = ROOT / "app/plugins/config_editor_plugin.py"


def load_file_module(name, path, *, register=False):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    if register:
        sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def editor_module():
    # Match the host's unusual loader: do not insert the plugin into
    # sys.modules. In particular, dataclasses with deferred annotations must
    # not silently rely on standard-import behavior absent in PluginManager.
    name = "mfw_plugin_config_editor_plugin_test"
    assert name not in sys.modules
    module = load_file_module(name, PLUGIN_PATH)
    assert name not in sys.modules
    return module


@pytest.fixture(scope="module")
def qt_app():
    application = QApplication.instance() or QApplication([])
    yield application


@contextmanager
def isolated_host_loader():
    """Load the real host interfaces without importing its global settings."""
    names = (
        "app", "app.core", "app.core.plugins", "app.core.plugins.plugin_base",
        "app.core.plugins.i18n", "mah_config_editor_test_plugin_manager",
    )
    previous = {name: sys.modules.get(name) for name in names}
    try:
        for name, path in (
            ("app", ROOT / "app"),
            ("app.core", ROOT / "app/core"),
            ("app.core.plugins", ROOT / "app/core/plugins"),
        ):
            package = ModuleType(name)
            package.__path__ = [str(path)]
            sys.modules[name] = package
        language = ModuleType("app.core.plugins.i18n")
        language.get_current_ui_language_code = lambda: "zh_cn"
        language.resolve_plugin_i18n_text = (
            lambda value, i18n_map=None, **kwargs: str(value or "")
        )
        sys.modules[language.__name__] = language
        base = load_file_module(
            "app.core.plugins.plugin_base",
            ROOT / "app/core/plugins/plugin_base.py",
            register=True,
        )
        manager = load_file_module(
            "mah_config_editor_test_plugin_manager",
            ROOT / "app/core/plugins/plugin_manager.py",
            register=True,
        )
        yield base, manager
    finally:
        for name, original in previous.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


@pytest.fixture
def resources(tmp_path):
    root = tmp_path / "resource"
    indexes = root / "index"
    images = root / "base/image"
    indexes.mkdir(parents=True)

    def portrait(path, color):
        output = images / path
        output.parent.mkdir(parents=True, exist_ok=True)
        image = QImage(24, 24, QImage.Format.Format_ARGB32)
        image.fill(QColor(color))
        assert image.save(str(output), "PNG")

    characters = {"moritaka": {
        "03": {"rarity": 5, "element": "wood", "weapon": "longslash",
               "path": "character/moritaka/03"},
        "04": {"rarity": 5, "element": "fire", "weapon": "shoot",
               "path": "character/moritaka/04"},
    }}
    lowstar = {"mob": {"rarity": 2, "weapon": "varies",
        "wood": {"weapon": "slash", "path": "character/mob/wood"},
        "fire": {"weapon": "shoot", "path": "character/mob/fire"},
    }}
    ars = {
        "ar_shino_moritaka": {"rarity": 5, "tag": ["moritaka"],
                             "path": "ar/ar_shino_moritaka.png"},
        "ar_moritaka_horkeukamui": {"rarity": 5, "tag": ["moritaka"],
                                  "path": "ar/ar_moritaka_horkeukamui.png"},
    }
    for name, content in (
        ("characters", characters), ("characters_lowstar", lowstar), ("ar", ars),
    ):
        (indexes / (name + ".json")).write_text(
            json.dumps(content), encoding="utf-8",
        )
    for path, color in (
        ("character/moritaka/03/default/icon_moritaka03.png", "#5aa467"),
        ("character/moritaka/04/default/icon_moritaka04.png", "#ca7256"),
        ("character/mob/wood/default.png", "#72b065"),
        ("character/mob/fire/default.png", "#be7755"),
        ("ar/ar_shino_moritaka.png", "#6f91b4"),
        ("ar/ar_moritaka_horkeukamui.png", "#9f78a9"),
    ):
        portrait(path, color)
    return root


@pytest.fixture
def battle_config():
    return {
        "team": {
            "LEADER": {"name": "moritaka", "id": 3,
                       "AR": "ar_shino_moritaka", "future_seed": {"atk": 10}},
            "2": {"name": "moritaka", "id": 4},
            "3": {"name": "mob", "element": "wood"},
            "SUPPORT": {"name": "moritaka", "id": 4,
                        "AR": "ar_moritaka_horkeukamui", "Level": 70},
            "5": {"name": "moritaka", "id": 3},
            "6": {"name": "moritaka", "id": 4},
            "community": "summoners",
        },
        "fight": {
            "pos": {"1": [0, 0], "2": [1, 0], "3": [0, 1], "4": [1, 1]},
            "action": {"0": {"char": 4, "action": ["U"]},
                       "loop": {"0": {"char": 3, "action": ["S"]}}},
            "future_behavior": {"mode": "keep-me"},
        },
        "future_root": {"enabled": True, "sequence": [1, None, "keep-me"]},
    }


@pytest.fixture
def editor(editor_module, qt_app, resources, tmp_path, monkeypatch):
    widget = editor_module.ConfigEditorWidget(
        resource_root=resources, data_dir=tmp_path / "data/auto_combat",
    )
    yield widget
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    widget.close()
    widget.deleteLater()
    qt_app.processEvents()


def test_real_host_loader_imports_factory_without_registering_plugin(qt_app, tmp_path):
    with isolated_host_loader() as (base, host):
        context = base.PluginContext(
            logger=Mock(), signal_bus=SimpleNamespace(),
            service_coordinator=SimpleNamespace(),
        )
        manager = host.PluginManager(tmp_path / "plugins", context)
        module_name = "mfw_plugin_" + PLUGIN_PATH.stem
        original = sys.modules.pop(module_name, None)
        widget = None
        parent = QWidget()
        try:
            result = manager.load_one(PLUGIN_PATH)
            assert result.ok, manager.failed_plugins
            assert module_name not in sys.modules
            plugin = manager.loaded_plugins[result.plugin_id]
            assert isinstance(plugin, base.PluginBase)
            widget = plugin.create_widget(parent)
            assert isinstance(widget, QWidget)
            assert plugin.create_widget(parent) is widget
            assert QApplication.instance() is qt_app
            plugin.on_enable_changed(False)
            plugin.on_enable_changed(True)
            plugin.on_unload()
        finally:
            if widget is not None:
                widget.close()
            parent.close()
            if original is not None:
                sys.modules[module_name] = original


def write_config(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def select_option(combo, key):
    for index in range(combo.count()):
        option = combo.itemData(index)
        if option is not None and option.key == key:
            combo.setCurrentIndex(index)
            return option, index
    raise AssertionError(f"Missing selection {key!r}")


def test_existing_document_roundtrip_preserves_unknown_fields(
        editor_module, battle_config, tmp_path):
    source = write_config(tmp_path / "existing.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    assert document.validate() == []
    assert document.support_slot == 4
    assert len(document.slots) == 6
    target = tmp_path / "saved.json"
    document.save(target)
    result = json.loads(target.read_text(encoding="utf-8"))
    assert "fight" not in result
    assert result["team"] == battle_config["team"]
    assert result["future_root"] == battle_config["future_root"]
    assert result["_mah_config_editor"]["version"] == 1
    assert result["_mah_config_editor"]["positions"] == battle_config["fight"]["pos"]
    assert result["_mah_config_editor"]["saved_fight"] == battle_config["fight"]
    assert list(result["team"]) == list(battle_config["team"])
    assert editor_module.ConfigDocument.load(target).to_dict() == result


def test_new_document_saves_official_automatic_team_without_scripted_actions(
        editor_module, tmp_path):
    document = editor_module.ConfigDocument.new()
    assert document.validate()
    for slot, variant in ((1, 3), (2, 4), (3, 3), (4, 4)):
        document.set_character(slot, "moritaka", variant_id=variant)
    document.set_ar(1, "ar_shino_moritaka")
    document.set_ar(4, "ar_moritaka_horkeukamui")
    target = tmp_path / "new.json"
    document.save(target)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert list(data["team"]) == ["LEADER", "2", "3", "SUPPORT"]
    assert data["team"]["LEADER"] == {
        "name": "moritaka", "id": 3, "AR": "ar_shino_moritaka",
    }
    assert data["team"]["SUPPORT"] == {
        "name": "moritaka", "id": 4, "AR": "ar_moritaka_horkeukamui",
    }
    assert "fight" not in data
    metadata = data["_mah_config_editor"]
    assert metadata["version"] == 1
    assert "saved_fight" not in metadata
    assert metadata["grid_size"] == [3, 2]
    assert metadata["positions"] == {
        "1": [0, 0], "2": [2, 0], "3": [0, 1], "4": [2, 1],
    }
    assert "5" not in metadata["positions"] and "6" not in metadata["positions"]


def test_leader_move_serializes_other_positions_relative_to_new_origin(
        editor_module, battle_config, tmp_path):
    document = editor_module.ConfigDocument(battle_config)
    document.resize_grid(3, 3)
    document.move_slot(1, 2, 2)
    target = tmp_path / "moved.json"
    document.save(target)
    result = json.loads(target.read_text(encoding="utf-8"))
    assert "fight" not in result
    assert result["_mah_config_editor"]["positions"] == {
        "1": [0, 0], "2": [-1, -2], "3": [-2, -1], "4": [-1, -1],
    }
    assert result["_mah_config_editor"]["leader_cell"] == [2, 2]
    assert result["_mah_config_editor"]["saved_fight"] == battle_config["fight"]
    reloaded = editor_module.ConfigDocument.load(target)
    assert reloaded.to_dict() == result
    assert reloaded.positions == document.positions


def test_lowstar_selection_removes_variant_id_and_highstar_removes_element(
        editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    document.set_character(1, "mob", element="wood")
    lowstar = document.get_slot(1)
    assert lowstar["name"] == "mob" and lowstar["element"] == "wood"
    assert "id" not in lowstar
    assert lowstar["future_seed"] == {"atk": 10}
    document.set_character(1, "moritaka", variant_id=4)
    highstar = document.get_slot(1)
    assert highstar["id"] == 4 and "element" not in highstar
    assert battle_config["team"]["LEADER"]["id"] == 3


@pytest.mark.parametrize("slot", [5, 6])
def test_backup_slots_cannot_be_assigned_board_positions(
        editor_module, battle_config, slot):
    document = editor_module.ConfigDocument(battle_config)
    original = dict(document.positions)
    with pytest.raises(editor_module.ValidationError):
        document.move_slot(slot, 2, 2)
    assert document.positions == original


def test_invalid_save_never_overwrites_existing_file(editor_module, tmp_path):
    target = tmp_path / "existing.json"
    original = b'{"keep": "original"}'
    target.write_bytes(original)
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.new().save(target)
    assert target.read_bytes() == original
    assert not list(tmp_path.glob(".mah-config-*.tmp"))


def test_holes_before_support_are_not_silently_serialized_as_another_slot(
        editor_module):
    document = editor_module.ConfigDocument.new()
    document.set_character(1, "moritaka", variant_id=3)
    document.set_character(4, "moritaka", variant_id=4)
    assert document.validate(), "Sparse teams must be rejected instead of moving SUPPORT"


def test_widget_load_sets_six_rows_and_only_front_four_board_slots(
        editor, battle_config, tmp_path):
    source = write_config(tmp_path / "team.json", battle_config)
    assert editor.load_file(source, check_unsaved=False)
    assert not editor._dirty
    assert [row.slot for row in editor.rows] == [1, 2, 3, 4, 5, 6]
    assert editor.rows[0].character_combo.currentData().key == ("moritaka", 3, None)
    assert editor.rows[2].character_combo.currentData().key == ("mob", None, "wood")
    assert editor.rows[3].ar_combo.currentData().key == "ar_moritaka_horkeukamui"
    for slot in (1, 2, 3, 4):
        assert editor.board.slot_rect(slot) is not None
    for slot in (5, 6):
        assert editor.board.slot_rect(slot) is None


def test_ui_character_and_ar_payloads_remain_distinct_with_thumbnail_icons(
        editor, battle_config, resources, tmp_path):
    source = write_config(tmp_path / "team.json", battle_config)
    before = {path.name: path.read_bytes() for path in (resources / "index").glob("*.json")}
    editor.load_file(source, check_unsaved=False)
    row = editor.rows[0]
    character, ci = select_option(row.character_combo, ("moritaka", 4, None))
    ar, ai = select_option(row.ar_combo, "ar_moritaka_horkeukamui")
    assert isinstance(character, type(editor.catalog.find_character("moritaka", 4)))
    assert isinstance(ar, type(editor.catalog.find_ar("ar_moritaka_horkeukamui")))
    assert not row.character_combo.itemIcon(ci).isNull()
    assert not row.ar_combo.itemIcon(ai).isNull()
    assert "moritaka" in row.character_combo.itemText(ci)
    assert "ar_moritaka_horkeukamui" in row.ar_combo.itemText(ai)
    assert editor.document.get_slot(1)["id"] == 4
    assert editor.document.get_slot(1)["AR"] == "ar_moritaka_horkeukamui"
    assert editor._dirty
    output = tmp_path / "edited.json"
    editor.save_file(output)
    assert not editor._dirty
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["team"]["LEADER"]["id"] == 4
    assert result["team"]["LEADER"]["AR"] == "ar_moritaka_horkeukamui"
    assert result["team"]["LEADER"]["future_seed"] == {"atk": 10}
    assert result["future_root"] == battle_config["future_root"]
    assert "fight" not in result
    assert result["_mah_config_editor"]["saved_fight"] == battle_config["fight"]
    assert before == {path.name: path.read_bytes()
                      for path in (resources / "index").glob("*.json")}


def test_ui_lowstar_selection_stores_element_instead_of_id(
        editor, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    option, index = select_option(editor.rows[0].character_combo, ("mob", None, "fire"))
    assert not editor.rows[0].character_combo.itemIcon(index).isNull()
    character = editor.document.get_slot(1)
    assert character["name"] == "mob" and character["element"] == "fire"
    assert "id" not in character
    assert option.to_character() == {"name": "mob", "element": "fire"}


def test_newly_selected_front_character_uses_free_cell_when_default_is_occupied(editor):
    select_option(editor.rows[0].character_combo, ("moritaka", 3, None))
    initial_slot_two = editor.document.positions[2]
    editor.move_character(1, *initial_slot_two)
    assert editor.document.positions[1] == initial_slot_two
    select_option(editor.rows[1].character_combo, ("moritaka", 4, None))
    assert editor.document.positions[1] != editor.document.positions[2]
    x, y = editor.document.positions[2]
    width, height = editor.document.grid_size
    assert 0 <= x < width and 0 <= y < height
    assert editor.board.slot_rect(2) is not None


def test_support_moved_into_empty_front_slot_gets_free_cell(editor):
    editor.support_combo.setCurrentIndex(editor.support_combo.findData(2))
    select_option(editor.rows[0].character_combo, ("moritaka", 3, None))
    select_option(editor.rows[1].character_combo, ("moritaka", 4, None))
    initial_slot_four = editor.document.positions[4]
    editor.move_character(1, *initial_slot_four)
    editor.support_combo.setCurrentIndex(editor.support_combo.findData(4))
    assert editor.document.support_slot == 4
    assert editor.document.get_slot(2) is None
    assert editor.document.get_slot(4)["id"] == 4
    assert editor.document.positions[1] == initial_slot_four
    assert editor.document.positions[4] != initial_slot_four
    assert editor.rows[3].character_combo.currentData().key == ("moritaka", 4, None)


def test_catalog_discovery_prefers_running_ui_resources_over_sibling_checkout(
        editor_module, resources, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    runtime = workspace / "MAH"
    sibling = workspace / "mah_res"
    shutil.copytree(resources, runtime / "resource")
    shutil.copytree(resources, sibling)
    monkeypatch.chdir(runtime)
    monkeypatch.setattr(
        editor_module, "__file__", str(runtime / "app/plugins/config_editor_plugin.py"),
    )
    assert editor_module.auto_discover().root == runtime.resolve()
    assert editor_module.auto_discover(sibling).root == sibling.resolve()


def test_cancel_new_or_open_keeps_unsaved_document_and_selections(
        editor, battle_config, tmp_path, monkeypatch):
    source = write_config(tmp_path / "first.json", battle_config)
    second = write_config(tmp_path / "second.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    editor.rows_spin.setValue(3)
    editor.move_character(1, 2, 2)
    original = editor.document
    before = original.to_dict()
    assert editor._dirty
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_discard", confirm)
    assert editor.new_document() is False
    assert editor.load_file(second) is False
    assert confirm.call_count == 2
    assert editor.document is original
    assert editor.document.to_dict() == before
    assert editor._dirty


def test_invalid_open_does_not_replace_current_document(
        editor, battle_config, tmp_path):
    source = write_config(tmp_path / "existing.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    original = editor.document
    broken = tmp_path / "broken.json"
    broken.write_text('{"team": ', encoding="utf-8")
    with pytest.raises(ValueError):
        editor.load_file(broken, check_unsaved=False)
    assert editor.document is original
    assert not editor._dirty


def test_unknown_existing_selections_survive_open_and_save(
        editor, battle_config, tmp_path):
    battle_config["team"]["LEADER"].update(
        name="future_character", id=21, AR="future_ar_key",
    )
    source = write_config(tmp_path / "future.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    target = tmp_path / "future-saved.json"
    editor.save_file(target)
    result = json.loads(target.read_text(encoding="utf-8"))
    assert "fight" not in result
    assert result["team"] == battle_config["team"]
    assert result["future_root"] == battle_config["future_root"]
    assert result["_mah_config_editor"]["saved_fight"] == battle_config["fight"]


def test_cancel_close_keeps_dirty_editor_document(
        editor, battle_config, tmp_path, monkeypatch):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    editor.rows_spin.setValue(3)
    editor.move_character(1, 2, 2)
    before = editor.document.to_dict()
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_discard", confirm)
    event = QCloseEvent()
    QApplication.sendEvent(editor, event)
    assert not event.isAccepted()
    confirm.assert_called_once()
    assert editor._dirty and editor.document.to_dict() == before


@pytest.mark.parametrize("discard", [False, True])
def test_host_window_close_prompts_once_and_respects_choice(
        editor_module, qt_app, resources, battle_config, tmp_path, monkeypatch, discard):
    parent = QWidget()
    layout = QVBoxLayout(parent)
    widget = editor_module.ConfigEditorWidget(
        parent, resource_root=resources, data_dir=tmp_path / "data/auto_combat",
    )
    layout.addWidget(widget)
    try:
        widget.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
        widget.rows_spin.setValue(3)
        widget.move_character(1, 2, 2)
        before = widget.document.to_dict()
        # Leave dirty state untouched even on Discard: duplicate close filters
        # would then prompt a second time and fail this real-dispatch check.
        confirm = Mock(return_value=discard)
        monkeypatch.setattr(widget, "_confirm_discard", confirm)
        # conftest forces the offscreen platform; this installs the production
        # showEvent filter without displaying a window on the user's desktop.
        parent.show()
        qt_app.processEvents()
        assert parent.close() is discard
        confirm.assert_called_once()
        assert parent.isVisible() is not discard
        assert widget._dirty and widget.document.to_dict() == before
    finally:
        monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
        parent.close()
        parent.deleteLater()
        qt_app.processEvents()


def test_local_theme_updates_combo_popups_without_changing_application_palette(
        editor, qt_app, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    document_before = editor.document.to_dict()
    application_palette = QPalette(qt_app.palette())
    application_stylesheet = qt_app.styleSheet()
    editor._apply_theme(True)
    assert editor._dark_theme is True
    dark_base = editor.palette().color(QPalette.ColorRole.Base).lightness()
    for combo in (editor.rows[0].character_combo, editor.rows[0].ar_combo):
        for popup in (combo.view(), combo.completer().popup()):
            popup.ensurePolished()
            assert popup.palette().color(QPalette.ColorRole.Base).lightness() < 128
    editor._apply_theme(False)
    assert editor._dark_theme is False
    assert editor.palette().color(QPalette.ColorRole.Base).lightness() > dark_base
    for combo in (editor.rows[0].character_combo, editor.rows[0].ar_combo):
        for popup in (combo.view(), combo.completer().popup()):
            popup.ensurePolished()
            assert popup.palette().color(QPalette.ColorRole.Base).lightness() > 128
    assert qt_app.palette() == application_palette
    assert qt_app.styleSheet() == application_stylesheet
    assert editor.document.to_dict() == document_before and not editor._dirty


def test_host_theme_source_drives_initial_and_dynamic_theme_and_unloads_cleanly(
        editor_module, qt_app, monkeypatch):
    class ThemeSource(QObject):
        themeChanged = Signal(object)

    source = ThemeSource()
    state = {"dark": True}
    fluent = ModuleType("qfluentwidgets")
    fluent.qconfig = source
    fluent.isDarkTheme = lambda: state["dark"]
    monkeypatch.setitem(sys.modules, "qfluentwidgets", fluent)
    application_palette = QPalette(qt_app.palette())
    application_stylesheet = qt_app.styleSheet()
    parent = QWidget()
    plugin = None
    try:
        with isolated_host_loader() as (base, _host):
            plugin = editor_module.create_plugin()
            assert isinstance(plugin, base.PluginBase)
            plugin.on_load(base.PluginContext(
                logger=Mock(), signal_bus=SimpleNamespace(),
                service_coordinator=SimpleNamespace(),
            ))
            widget = plugin.create_widget(parent)
            before = widget.document.to_dict()
            # Host qconfig is authoritative even when the application itself
            # uses a different palette (as with a Fluent stylesheet theme).
            assert widget._dark_theme is True
            state["dark"] = False
            source.themeChanged.emit("light")
            qt_app.processEvents()
            assert widget._dark_theme is False
            assert widget.document.to_dict() == before and not widget._dirty
            for combo in (widget.rows[0].character_combo, widget.rows[0].ar_combo):
                combo.view().ensurePolished()
                assert combo.view().palette().color(QPalette.ColorRole.Base).lightness() > 128
            apply_theme = Mock(wraps=widget._apply_theme)
            monkeypatch.setattr(widget, "_apply_theme", apply_theme)
            plugin.on_unload()
            assert widget._theme_source is None
            state["dark"] = True
            source.themeChanged.emit("dark")
            apply_theme.assert_not_called()
            assert qt_app.palette() == application_palette
            assert qt_app.styleSheet() == application_stylesheet
    finally:
        if plugin is not None and plugin._widget is not None:
            plugin.on_unload()
        parent.close()
        parent.deleteLater()
        qt_app.processEvents()


def test_team_only_input_does_not_create_runtime_fight_actions(
        editor_module, battle_config, tmp_path):
    source_data = deepcopy(battle_config)
    source_data.pop("fight")
    document = editor_module.ConfigDocument.load(
        write_config(tmp_path / "team-only.json", source_data)
    )
    assert document.grid_size == (3, 2)
    assert document.positions == {1: (0, 0), 2: (2, 0), 3: (0, 1), 4: (2, 1)}
    output = tmp_path / "automatic.json"
    document.save(output)
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert "fight" not in saved
    assert "saved_fight" not in saved["_mah_config_editor"]
    assert saved["team"] == source_data["team"]
    assert saved["future_root"] == source_data["future_root"]


def test_unrecognized_legacy_actions_are_archived_without_interpretation(
        editor_module, battle_config, tmp_path):
    battle_config["fight"]["action"] = {
        "future-engine": {"opaque": ["CUSTOM", {"kind": "not-a-move"}]},
    }
    document = editor_module.ConfigDocument(battle_config)
    target = tmp_path / "automatic.json"
    document.save(target)
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert "fight" not in saved
    assert saved["_mah_config_editor"]["saved_fight"] == battle_config["fight"]
    loaded = editor_module.ConfigDocument.load(target)
    loaded.save(target)
    assert json.loads(target.read_text(encoding="utf-8")) == saved


def test_editor_metadata_unknown_fields_and_absolute_leader_cell_roundtrip(
        editor_module, battle_config, tmp_path):
    payload = deepcopy(battle_config)
    payload.pop("fight")
    payload["_mah_config_editor"] = {
        "version": 1, "grid_size": [4, 4], "leader_cell": [2, 2],
        "positions": {"1": [0, 0], "2": [-1, 0], "3": [0, -1], "4": [-1, -1]},
        "future_visuals": {"keep": [True, "unknown"]},
    }
    document = editor_module.ConfigDocument(payload)
    expected = {1: (2, 2), 2: (1, 2), 3: (2, 1), 4: (1, 1)}
    assert document.positions == expected
    target = tmp_path / "layout.json"
    document.save(target)
    reloaded = editor_module.ConfigDocument.load(target)
    assert reloaded.positions == expected
    assert reloaded.grid_size == (4, 4)
    assert reloaded.to_dict()["_mah_config_editor"]["future_visuals"] == {"keep": [True, "unknown"]}
    assert reloaded.to_dict()["_mah_config_editor"]["leader_cell"] == [2, 2]


@pytest.mark.parametrize("metadata", [[], None, {"version": 2}, {"version": "1"}, {"version": True}])
def test_unsupported_editor_metadata_is_rejected_without_rewriting_file(
        editor_module, battle_config, tmp_path, metadata):
    battle_config["_mah_config_editor"] = metadata
    source = write_config(tmp_path / "future-format.json", battle_config)
    before = source.read_bytes()
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)
    assert source.read_bytes() == before


@pytest.mark.parametrize("conflict", ["different-data", "boolean-versus-integer"])
def test_conflicting_legacy_fight_and_saved_backup_are_not_silently_overwritten(
        editor_module, battle_config, conflict):
    positions = deepcopy(battle_config["fight"]["pos"])
    backup = {"action": {"different": ["must", "survive"]}}
    if conflict == "boolean-versus-integer":
        battle_config["fight"] = {"flag": True}
        backup = {"flag": 1}
    battle_config["_mah_config_editor"] = {
        "version": 1, "grid_size": [3, 3], "leader_cell": [0, 0],
        "positions": positions, "saved_fight": backup,
    }
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument(battle_config)


def test_empty_team_can_resize_to_one_column_then_fill_and_reopen(
        editor, editor_module, tmp_path):
    editor.columns_spin.setValue(1)
    editor.rows_spin.setValue(4)
    assert editor.document.grid_size == (1, 4)
    for row, key in zip(editor.rows[:4], (
            ("moritaka", 3, None), ("moritaka", 4, None),
            ("moritaka", 3, None), ("moritaka", 4, None))):
        select_option(row.character_combo, key)
    assert editor.board._bounds() == (0, 0, 1, 4)
    assert len({editor.document.positions[slot] for slot in range(1, 5)}) == 4
    assert all(x == 0 and 0 <= y < 4 for x, y in editor.document.positions.values())
    target = tmp_path / "vertical.json"
    editor.save_file(target)
    loaded = editor_module.ConfigDocument.load(target)
    assert loaded.grid_size == (1, 4)
    assert loaded.positions == editor.document.positions
    assert "fight" not in loaded.to_dict()


def test_single_grid_resize_is_editor_state_and_rejects_clipping_selected_units(
        editor, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    assert editor.columns_spin.minimum() == editor.rows_spin.minimum() == 1
    assert editor.columns_spin.maximum() == editor.rows_spin.maximum() == 12
    editor.columns_spin.setValue(4)
    editor.rows_spin.setValue(5)
    assert editor.document.grid_size == (4, 5) and editor._dirty
    assert editor.board._bounds() == (0, 0, 4, 5)
    assert editor.board._cell_at(editor.board._cell_rect(3, 4).center()) == (3, 4)
    assert editor.board._cell_at(editor.board._cell_rect(4, 4).center()) is None
    editor.move_character(2, 3, 4)
    before = editor.document.to_dict()
    editor.columns_spin.setValue(1)
    assert editor.document.grid_size == (4, 5)
    assert editor.document.to_dict() == before
    assert editor.status_label.text().strip()


@pytest.mark.parametrize("point", [(-1, 0), (0, -1), (3, 0), (0, 3)])
def test_fixed_grid_outside_move_is_rejected_without_dirtying_or_rebasing(
        editor, battle_config, tmp_path, point):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    before = editor.document.to_dict()
    positions = dict(editor.document.positions)
    initial_size = editor.document.grid_size
    editor.move_character(2, *point)
    assert editor.document.to_dict() == before
    assert editor.document.positions == positions
    assert editor.document.grid_size == initial_size
    assert not editor._dirty and editor.status_label.text().strip()


def test_negative_relative_position_is_valid_inside_fixed_grid_and_reopens(
        editor, editor_module, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    editor.rows_spin.setValue(3)
    editor.move_character(1, 2, 2)
    editor.move_character(2, 0, 2)
    assert editor.document.grid_size == (3, 3)
    target = tmp_path / "negative-relative.json"
    editor.save_file(target)
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["_mah_config_editor"]["positions"]["2"] == [-2, 0]
    assert saved["_mah_config_editor"]["leader_cell"] == [2, 2]
    assert "fight" not in saved
    loaded = editor_module.ConfigDocument.load(target)
    assert loaded.positions[1] == (2, 2) and loaded.positions[2] == (0, 2)
    assert loaded.positions == editor.document.positions


def test_document_rename_moves_original_bytes_without_saving_pending_edits(
        editor_module, battle_config, tmp_path):
    source = write_config(tmp_path / "before.json", battle_config)
    original_bytes = source.read_bytes()
    document = editor_module.ConfigDocument.load(source)
    document.set_character(1, "moritaka", variant_id=4)
    target = tmp_path / "after.json"
    document.rename(target)
    assert not source.exists() and target.read_bytes() == original_bytes
    assert document.source_path == target
    assert document.get_slot(1)["id"] == 4


@pytest.mark.parametrize("kind", ["existing", "different-directory", "wrong-extension"])
def test_document_rename_rejects_unsafe_target_and_preserves_source(
        editor_module, battle_config, tmp_path, kind):
    source = write_config(tmp_path / "source.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    before = source.read_bytes()
    target = (tmp_path / "other.json" if kind == "existing" else
              tmp_path / "elsewhere/target.json" if kind == "different-directory" else
              tmp_path / "target.txt")
    if kind == "existing":
        target.write_bytes(b"keep existing target")
    with pytest.raises(editor_module.ValidationError):
        document.rename(target)
    assert source.read_bytes() == before and document.source_path == source
    if kind == "existing":
        assert target.read_bytes() == b"keep existing target"


def test_ui_rename_preserves_dirty_state_then_save_uses_renamed_source(
        editor_module, editor, battle_config, tmp_path, monkeypatch):
    editor.data_dir.mkdir(parents=True, exist_ok=True)
    source = write_config(editor.data_dir / "before.json", battle_config)
    original_bytes = source.read_bytes()
    editor.load_file(source, check_unsaved=False)
    select_option(editor.rows[0].character_combo, ("moritaka", 4, None))
    assert editor._dirty
    target = editor.data_dir / "after.json"
    editor.rename_file(target)
    assert editor.document.source_path == target and editor._dirty
    assert target.read_bytes() == original_bytes and not source.exists()
    assert "after.json" in editor.file_label.text()
    monkeypatch.setattr(
        editor_module.QFileDialog, "getSaveFileName",
        Mock(side_effect=AssertionError("Existing source must save in place")),
    )
    assert editor._save_clicked() is True
    assert not editor._dirty
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["team"]["LEADER"]["id"] == 4 and "fight" not in saved


def test_config_discovery_is_recursive_sorted_and_accepts_json_extension_case(
        editor_module, tmp_path):
    directory = tmp_path / "data/auto_combat"
    (directory / "nested").mkdir(parents=True)
    for relative in ("z.json", "a.JSON", "nested/b.json", "nested/ignored.txt"):
        (directory / relative).write_text("{}", encoding="utf-8")
    assert [path.relative_to(directory).as_posix()
            for path in editor_module.discover_config_files(directory)] == [
                "a.JSON", "nested/b.json", "z.json",
            ]


def test_runtime_data_directory_is_independent_of_executable_and_working_folder(
        editor_module, qt_app, resources, tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    expected = runtime / "data/auto_combat"
    expected.mkdir(parents=True)
    unrelated = tmp_path / "unrelated-working-directory"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.setattr(editor_module, "__file__", str(runtime / "app/plugins/config_editor_plugin.py"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "unrelated-python/python.exe"))
    assert editor_module.default_config_dir() == expected.resolve()
    widget = editor_module.ConfigEditorWidget(resource_root=resources)
    try:
        assert widget.data_dir == expected.resolve()
    finally:
        widget._unbind_theme()
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


@pytest.mark.parametrize("directory_exists", [True, False])
def test_context_bundle_data_directory_takes_precedence_over_plugin_checkout(
        editor_module, tmp_path, monkeypatch, directory_exists):
    bundle = tmp_path / "selected-bundle"
    expected = bundle / "data/auto_combat"
    if directory_exists:
        expected.mkdir(parents=True)
    else:
        marker = bundle / "agent/utils/proj_path.py"
        marker.parent.mkdir(parents=True)
        marker.write_text("# MAH runtime path marker", encoding="utf-8")
    source = tmp_path / "source-checkout"
    (source / "data/auto_combat").mkdir(parents=True)
    monkeypatch.setattr(editor_module, "__file__", str(source / "app/plugins/config_editor_plugin.py"))
    service = SimpleNamespace(
        get_current_config=lambda: "active",
        get_bundle_info_for_config=lambda config: {"path": str(bundle)},
    )
    context = SimpleNamespace(service_coordinator=SimpleNamespace(config_service=service))
    assert editor_module.default_config_dir(context) == expected.resolve()


def test_config_dropdown_cancel_restores_current_selection_and_pending_edits(
        editor, battle_config, monkeypatch):
    directory = editor.data_dir
    (directory / "nested").mkdir(parents=True, exist_ok=True)
    source = write_config(directory / "current.json", battle_config)
    other = write_config(directory / "nested/other.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    select_option(editor.rows[0].character_combo, ("moritaka", 4, None))
    before = editor.document
    pending = before.to_dict()
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_discard", confirm)
    other_index = next(index for index in range(editor.config_combo.count())
                       if editor.config_combo.itemData(index) == other)
    assert editor.config_combo.itemText(other_index) == "nested/other.json"
    editor.config_combo.setCurrentIndex(other_index)
    editor.config_combo.activated.emit(other_index)
    confirm.assert_called_once()
    assert editor.document is before and editor._dirty
    assert editor.document.to_dict() == pending
    assert editor.config_combo.currentData() == source


def test_open_picker_starts_in_runtime_data_directory_after_loading_another_folder(
        editor_module, editor, battle_config, tmp_path, monkeypatch):
    source = write_config(tmp_path / "elsewhere.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    picker = Mock(return_value=("", ""))
    monkeypatch.setattr(editor_module.QFileDialog, "getOpenFileName", picker)
    editor._open_clicked()
    assert Path(picker.call_args.args[2]) == editor.data_dir
    assert editor.document.source_path == source


def test_save_as_picker_defaults_to_current_source_name(
        editor_module, editor, battle_config, tmp_path, monkeypatch):
    source = write_config(tmp_path / "current-name.json", battle_config)
    editor.load_file(source, check_unsaved=False)
    picker = Mock(return_value=("", ""))
    monkeypatch.setattr(editor_module.QFileDialog, "getSaveFileName", picker)
    assert editor._save_as_clicked() is False
    assert Path(picker.call_args.args[2]) == source


def test_all_editor_comboboxes_have_single_file_arrow_geometry(editor_module, editor):
    combos = editor.findChildren(QComboBox)
    assert combos
    assert editor.config_combo in combos
    assert editor.support_combo in combos
    for combo in combos:
        assert isinstance(combo, editor_module.ArrowComboBox)
        arrow = combo._arrow_rect()
        assert arrow.width() > 0 and arrow.height() > 0
        assert combo.rect().contains(arrow.center())


@pytest.mark.parametrize("columns,rows,expected", [
    (3, 2, {1: (0, 0), 2: (2, 0), 3: (0, 1), 4: (2, 1)}),
    (3, 3, {1: (0, 0), 2: (2, 0), 3: (0, 1), 4: (2, 1)}),
    (5, 2, {1: (1, 0), 2: (3, 0), 3: (1, 1), 4: (3, 1)}),
    (5, 3, {1: (1, 0), 2: (3, 0), 3: (1, 1), 4: (3, 1)}),
    (2, 3, None), (3, 1, None), (5, 1, None), (4, 3, None),
])
def test_default_initial_positions_follow_verified_column_layout(
        editor_module, columns, rows, expected):
    assert editor_module.default_initial_positions(columns, rows) == expected


def preset_index(combo, size):
    for index in range(combo.count()):
        item = combo.itemData(index)
        if (tuple(item) if item is not None else None) == size:
            return index
    raise AssertionError(f"Missing grid preset {size!r}")


def current_preset(combo):
    value = combo.currentData()
    return tuple(value) if value is not None else None


def test_grid_presets_are_exclusive_and_resize_without_rearranging_imported_units(
        editor_module, editor, battle_config, tmp_path):
    assert editor_module._EDITOR_VERSION in editor.windowTitle()
    assert editor.document.grid_size == (3, 2)
    assert current_preset(editor.grid_preset_combo) == (3, 2)
    options = [tuple(editor.grid_preset_combo.itemData(i))
               if editor.grid_preset_combo.itemData(i) is not None else None
               for i in range(editor.grid_preset_combo.count())]
    assert set(options) == {(3, 2), (3, 3), (5, 2), (5, 3), None}
    assert len(options) == 5
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, (5, 3)))
    assert editor.document.positions == {1: (1, 0), 2: (3, 0), 3: (1, 1), 4: (3, 1)}
    for row, key in zip(editor.rows[:4], (
            ("moritaka", 3, None), ("moritaka", 4, None),
            ("moritaka", 3, None), ("moritaka", 4, None))):
        select_option(row.character_combo, key)
    editor.move_character(1, 0, 0)
    adjusted = dict(editor.document.positions)
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, (5, 2)))
    assert editor.document.positions == adjusted
    editor.load_file(write_config(tmp_path / "legacy.json", battle_config), check_unsaved=False)
    original = dict(editor.document.positions)
    assert original == {1: (0, 0), 2: (1, 0), 3: (0, 1), 4: (1, 1)}
    for size in ((5, 3), (3, 3), (5, 2), (3, 2)):
        editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, size))
        assert current_preset(editor.grid_preset_combo) == size
        assert editor.document.grid_size == size
        assert (editor.columns_spin.value(), editor.rows_spin.value()) == size
        assert editor.board._bounds() == (0, 0, *size)
        assert editor.document.positions == original


def test_custom_grid_selection_and_manual_sizes_stay_synchronized(editor):
    before = editor.document.to_dict()
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, None))
    assert editor.document.to_dict() == before and not editor._dirty
    editor.columns_spin.setValue(4)
    assert current_preset(editor.grid_preset_combo) is None
    assert editor.document.grid_size == (4, 2)
    editor.columns_spin.setValue(3)
    editor.rows_spin.setValue(3)
    assert current_preset(editor.grid_preset_combo) == (3, 3)
    assert editor.document.grid_size == (3, 3)


def test_grid_preset_rejects_cropping_a_selected_character_and_restores_selection(
        editor, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, (5, 3)))
    editor.move_character(2, 4, 2)
    editor.save_file(tmp_path / "wide.json")
    before = editor.document.to_dict()
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, (3, 2)))
    assert editor.document.to_dict() == before and not editor._dirty
    assert current_preset(editor.grid_preset_combo) == (5, 3)
    assert (editor.columns_spin.value(), editor.rows_spin.value()) == (5, 3)
    assert editor.status_label.text().strip()


def test_restore_default_positions_is_explicit_and_preserves_legacy_fight_archive(
        editor, battle_config, tmp_path):
    editor.load_file(write_config(tmp_path / "legacy.json", battle_config), check_unsaved=False)
    assert editor.document.positions == {1: (0, 0), 2: (1, 0), 3: (0, 1), 4: (1, 1)}
    editor.grid_preset_combo.setCurrentIndex(preset_index(editor.grid_preset_combo, (5, 2)))
    assert editor.document.positions == {1: (0, 0), 2: (1, 0), 3: (0, 1), 4: (1, 1)}
    editor.default_positions_button.click()
    assert editor.document.positions == {1: (1, 0), 2: (3, 0), 3: (1, 1), 4: (3, 1)}
    assert editor._dirty
    saved = editor.document.to_dict()
    assert saved["_mah_config_editor"]["saved_fight"] == battle_config["fight"]
    assert "fight" not in saved


def test_unsupported_default_layout_does_not_change_document(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    document.resize_grid(4, 3)
    before = document.to_dict()
    positions = dict(document.positions)
    with pytest.raises(editor_module.ValidationError):
        document.apply_default_positions()
    assert document.to_dict() == before
    assert document.positions == positions


@pytest.mark.parametrize("dark", [False, True])
def test_combobox_chevrons_are_painted_in_both_themes(editor, dark):
    editor._apply_theme(dark)
    controls = [editor.config_combo, editor.grid_preset_combo,
                editor.support_combo, editor.rows[0].character_combo]
    for combo in controls:
        combo.ensurePolished()
        arrow = combo._arrow_rect()
        image = combo.grab().toImage()
        scale = image.devicePixelRatio()
        center_x = round(arrow.center().x() * scale)
        center_y = round(arrow.center().y() * scale)
        foreground = combo.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.ButtonText)
        radius = max(5, round(6 * scale))
        matches = 0
        for x in range(max(0, center_x - radius), min(image.width(), center_x + radius + 1)):
            for y in range(max(0, center_y - radius), min(image.height(), center_y + radius + 1)):
                pixel = image.pixelColor(x, y)
                distance = (abs(pixel.red() - foreground.red())
                            + abs(pixel.green() - foreground.green())
                            + abs(pixel.blue() - foreground.blue()))
                if distance <= 90:
                    matches += 1
        assert matches >= 6, f"No visible arrow pixels in {type(combo).__name__}, dark={dark}"


@pytest.mark.parametrize("kind,prefix,expected_key", [
    ("character", "04", ("moritaka", 4, None)),
    ("ar", "horkeukamui", "ar_moritaka_horkeukamui"),
])
def test_search_completion_preserves_thumbnail_geometry_and_option_data(
        editor, qt_app, battle_config, tmp_path, kind, prefix, expected_key):
    editor.load_file(write_config(tmp_path / "team.json", battle_config), check_unsaved=False)
    combo = (editor.rows[0].character_combo if kind == "character"
             else editor.rows[0].ar_combo)
    options = editor.catalog.characters if kind == "character" else editor.catalog.ars
    before = editor.document.to_dict()

    def check_completion():
        selected_key = combo.currentData().key
        completer = combo.completer()
        combo.showPopup()
        qt_app.processEvents()
        normal_icon_size = combo.view().iconSize()
        combo.hidePopup()
        combo.setEditText(prefix)
        completer.setCompletionPrefix(prefix)
        completer.complete()
        qt_app.processEvents()
        model = completer.completionModel()
        assert model.rowCount() == 1
        item = model.index(0, 0)
        assert item.data(Qt.ItemDataRole.UserRole).key == expected_key
        assert not item.data(Qt.ItemDataRole.DecorationRole).isNull()
        popup = completer.popup()
        assert popup.iconSize() == normal_icon_size == combo.iconSize()
        assert popup.iconSize().width() == popup.iconSize().height() == 42
        assert popup.visualRect(item).height() >= 42
        assert completer.maxVisibleItems() == 9
        popup.hide()
        combo._restore_selected_text()
        assert combo.currentData().key == selected_key

    try:
        editor._apply_theme(True)
        check_completion()
        editor._apply_theme(False)
        combo.set_options(options, "选择角色" if kind == "character" else "未指定 AR")
        editor._sync_ui()
        check_completion()
        assert editor.document.to_dict() == before and not editor._dirty
    finally:
        combo.hidePopup()
        combo.completer().popup().hide()
