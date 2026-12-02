"""Exercise the single-file editor in isolation, with Qt kept offscreen.

No MAH application, game controller, update worker or user configuration is
started. The host-loader fixture executes the production PluginManager while
isolating only its application-language dependency.
"""

from contextlib import contextmanager
from copy import deepcopy
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
from string import Formatter
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QPoint, QPointF, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QImage, QPalette, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget
import qfluentwidgets as fluent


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
def isolated_host_loader(language_code="zh_cn"):
    """Load the real host interfaces without importing its global settings."""
    names = (
        "app", "app.common", "app.common.config", "app.common.__version__",
        "app.core", "app.core.plugins", "app.core.plugins.plugin_base",
        "app.core.plugins.i18n", "mah_config_editor_test_plugin_manager",
    )
    previous = {name: sys.modules.get(name) for name in names}
    try:
        for name, path in (
            ("app", ROOT / "app"),
            ("app.common", ROOT / "app/common"),
            ("app.core", ROOT / "app/core"),
            ("app.core.plugins", ROOT / "app/core/plugins"),
        ):
            package = ModuleType(name)
            package.__path__ = [str(path)]
            sys.modules[name] = package
        settings = ModuleType("app.common.config")
        settings.Language = SimpleNamespace(
            CHINESE_TRADITIONAL="traditional", ENGLISH="english", JAPANESE="japanese",
        )
        selected_language = {
            "zh_tw": settings.Language.CHINESE_TRADITIONAL,
            "en_us": settings.Language.ENGLISH,
            "ja_jp": settings.Language.JAPANESE,
        }.get(language_code, "simplified")
        settings.cfg = SimpleNamespace(language=object(), get=lambda _: selected_language)
        sys.modules[settings.__name__] = settings
        load_file_module(
            "app.core.plugins.i18n", ROOT / "app/core/plugins/i18n.py", register=True,
        )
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
        ("ui", {"community": {"summoners": "fight/community/summoners_badge.png"}}),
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
        ("fight/community/summoners_badge.png", "#607ac0"),
        ("fight/community/community_crafters.png", "#6a9163"),
        ("fight/community/community_empty.png", "#eeeeee"),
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


def write_config(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def ordered_config(*, support=4, count=6):
    """Distinct cards expose accidental swapping, copying and lost extras."""
    team = {}
    for slot in range(1, count + 1):
        key = "LEADER" if slot == 1 else "SUPPORT" if slot == support else str(slot)
        team[key] = {"name": f"member_{slot}", "id": slot,
                     "future": {"original_slot": slot}}
    team["community"] = "test community"
    return {"team": team, "future_root": {"original": True}}


def members(document):
    return [document.get_slot(slot)["name"]
            for slot in range(1, document.member_count + 1)]


def assert_rejected_unchanged(module, document, operation):
    before = deepcopy(document.to_dict())
    support, count, source = document.support_slot, document.member_count, document.source_path
    with pytest.raises(module.ValidationError):
        operation()
    assert document.to_dict() == before
    assert (document.support_slot, document.member_count, document.source_path) == (
        support, count, source,
    )


def test_new_document_has_only_team_and_no_implicit_support(editor_module, tmp_path):
    document = editor_module.ConfigDocument.new()
    assert document.to_dict() == {"team": {}}
    assert document.member_count == 0 and document.support_slot is None
    assert not document.has_scripted_combat
    assert all(document.get_slot(slot) is None for slot in range(1, 7))
    assert document.validate()
    target = tmp_path / "empty.json"
    assert_rejected_unchanged(editor_module, document, lambda: document.save(target))
    assert not target.exists()


def test_new_team_appends_members_and_requires_explicit_support(editor_module, tmp_path):
    document = editor_module.ConfigDocument.new()
    for slot in range(1, 5):
        document.set_character(slot, "moritaka", variant_id=3)
        assert document.member_count == slot and document.support_slot is None
    document.set_ar(1, "ar_shino_moritaka")
    assert document.validate()
    document.set_support_slot(4)
    assert document.validate() == []
    destination = tmp_path / "new.json"
    document.save(destination)
    saved = json.loads(destination.read_text(encoding="utf-8"))
    assert list(saved) == ["team"]
    assert list(saved["team"]) == ["LEADER", "2", "3", "SUPPORT"]
    assert saved["team"]["LEADER"]["AR"] == "ar_shino_moritaka"
    assert saved["team"]["SUPPORT"] == {"name": "moritaka", "id": 3}
    assert document.source_path == destination


def test_existing_config_roundtrip_preserves_script_and_unknown_data(
        editor_module, battle_config, tmp_path):
    battle_config["_mah_config_editor"] = {"legacy": "opaque root data"}
    battle_config["team"]["SUPPORT"]["future_filter"] = {"keep": [True, None]}
    source = write_config(tmp_path / "existing.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    assert document.validate() == []
    assert document.member_count == 6 and document.support_slot == 4
    assert document.has_scripted_combat
    assert document.to_dict() == battle_config
    document.save(source)
    result = json.loads(source.read_text(encoding="utf-8"))
    assert result == battle_config
    assert list(result["team"]) == list(battle_config["team"])
    assert editor_module.ConfigDocument.load(source).to_dict() == battle_config


@pytest.mark.parametrize("fight", [None, {}, [], {"opaque": [1, None]}, "legacy"])
def test_fight_is_opaque_and_script_detection_tracks_runtime_truthiness(editor_module, fight):
    data = ordered_config()
    data["fight"] = deepcopy(fight)
    document = editor_module.ConfigDocument(data)
    assert document.has_scripted_combat is bool(fight)
    document.reorder_slot(2, 5)
    assert document.to_dict()["fight"] == fight


def test_combat_preview_replays_a_prefix_from_the_original_formation(editor_module, battle_config):
    battle_config["fight"]["action"] = {
        "10": {"char": 1, "action": ["R", "R"]},
        "2": {"char": "4", "action": ["U"]},
        "loop": {"3": {"char": 2, "action": ["L"]}, "7": {"char": 3, "action": ["S"]}},
    }
    document = editor_module.ConfigDocument(battle_config)
    plan = document.combat
    start = plan.positions()
    first = {1: (0, 0), 2: (1, 1), 3: (0, 1), 4: (1, 0)}
    second = {**first, 1: (2, 0), 4: (0, 0)}
    loop = {**second, 2: (0, 1), 3: (1, 1)}
    for phase, index, expected in (("opening", 1, second), ("opening", 0, first),
                                   ("loop", 0, loop), ("loop", 1, loop), ("loop", 1, loop)):
        assert plan.preview(phase, index) == (expected, (phase, index), "")
    assert plan.positions() == start
    assert document.to_dict() == battle_config
    plan.remove_step("opening", 0, 0)
    assert plan.preview("loop", 1) == (start, None, "开场 01 还没有动作。")


def test_editing_sparse_turns_preserves_other_fields_and_survives_save(editor_module, battle_config, tmp_path):
    action = {"10": {"char": 2, "action": ["U"], "tag": {"id": 7}},
              "02": {"char": "1", "action": ["S"]}, "extension": ["keep"],
              "loop": {"15": {"char": 4, "action": ["L"]}, "metadata": {"n": 3}}}
    battle_config["fight"]["action"] = deepcopy(action)
    document = editor_module.ConfigDocument(battle_config)
    plan = document.combat
    plan.add_step("opening", 0, "R")
    expected = deepcopy(battle_config)
    expected["fight"]["action"]["02"]["action"].append("R")
    assert document.to_dict() == expected
    assert battle_config["fight"]["action"] == action
    plan.move_turn("opening", 1, 0)
    plan.remove_turn("loop", 0)
    plan.add_turn("loop", 3)
    plan.set_actor("loop", 0, 2)
    path = tmp_path / "team.json"
    document.save(path)
    loaded = editor_module.ConfigDocument.load(path)
    assert loaded.to_dict() == document.to_dict()
    saved = loaded.to_dict()["fight"]
    assert saved["action"]["0"] == action["10"]
    assert saved["action"]["extension"] == ["keep"]
    assert saved["action"]["loop"] == {"0": {"char": 2, "action": ["S"]}, "metadata": {"n": 3}}
    assert saved["future_behavior"] == battle_config["fight"]["future_behavior"]


def test_loop_only_formation_and_official_auto_roundtrip(editor_module, tmp_path):
    document = editor_module.ConfigDocument(ordered_config())
    plan = document.combat
    plan.set_enabled(True, 4)
    assert document.validate()
    plan.add_turn("loop", 2)
    points = {1: (1, 0), 2: (0, 0), 3: (0, 1), 4: (1, 1)}
    assert plan.set_formation(points)
    assert not plan.set_formation({i: (x + 1, y + 1) for i, (x, y) in points.items()})
    saved = document.to_dict()["fight"]
    assert saved["pos"] == {"1": [0, 0], "2": [-1, 0], "3": [-1, 1], "4": [0, 1]}
    assert saved["action"] == {"loop": {"0": {"char": 2, "action": ["S"]}}}
    assert plan.preview("loop", 0) == (plan.positions(), ("loop", 0), "")
    plan.set_enabled(False, 4)
    path = tmp_path / "auto.json"
    document.save(path)
    assert "fight" not in editor_module.ConfigDocument.load(path).to_dict()
    plan.set_enabled(True, 4)
    assert document.to_dict()["fight"] == saved


def test_vacated_frontline_reference_requires_reassignment(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    for slot in (6, 5, 3):
        document.remove_character(slot)
    assert document.combat.turns["opening"][0]["char"] == 4
    assert "4 号位已空" in document.validate()[0]
    document.combat.set_actor("opening", 0, 3)
    assert not document.validate()
    document.set_character(4, "moritaka", 3)
    assert len(set(document.combat.positions().values())) == 4


def test_unknown_action_identifies_turn_and_allows_team_only_save(editor_module, battle_config, tmp_path):
    battle_config["fight"]["action"]["loop"]["9"] = {"char": 4, "action": ["future"]}
    document = editor_module.ConfigDocument(battle_config)
    assert "循环 02 · fight.action.loop.9" in document.combat.read_only_reason
    with pytest.raises(editor_module.ValidationError):
        document.combat.set_enabled(False, 4)
    document.set_ar(1, "ar_new")
    path = tmp_path / "future.json"
    document.save(path)
    assert json.loads(path.read_text(encoding="utf-8"))["fight"] == battle_config["fight"]


def test_team_only_save_can_roundtrip_an_already_incomplete_turn(editor_module, battle_config, tmp_path):
    battle_config["fight"]["action"]["0"]["action"] = []
    document = editor_module.ConfigDocument(battle_config)
    document.set_ar(1, "ar_new")
    path = tmp_path / "unfinished.json"
    document.save(path)
    assert json.loads(path.read_text(encoding="utf-8"))["fight"] == battle_config["fight"]
    assert document.combat.error() == "开场 01 还没有动作。"
    document.combat.set_actor("opening", 0, 2)
    with pytest.raises(editor_module.ValidationError, match="开场 01"):
        document.save(path)
    document.combat.add_step("opening", 0, "S")
    document.save(path)


def test_original_numeric_keys_are_interpreted_in_insertion_order(editor_module):
    original = {"team": {
        "LEADER": {"name": "leader", "id": 1},
        "6": {"name": "second", "id": 2},
        "SUPPORT": {"name": "support", "id": 3},
        "2": {"name": "fourth", "id": 4},
        "community": "unchanged",
    }}
    document = editor_module.ConfigDocument(original)
    assert members(document) == ["leader", "second", "support", "fourth"]
    assert document.support_slot == 3
    document.set_ar(2, "unknown_existing_ar")
    expected = deepcopy(original)
    expected["team"]["6"]["AR"] = "unknown_existing_ar"
    assert document.to_dict() == expected
    assert list(document.to_dict()["team"]) == list(original["team"])


@pytest.mark.parametrize("variant", [3, "3", "03"])
def test_runtime_compatible_ids_roundtrip_without_coercion(editor_module, variant, tmp_path):
    data = ordered_config(count=2, support=2)
    data["team"]["LEADER"]["id"] = variant
    source = write_config(tmp_path / "id.json", data)
    document = editor_module.ConfigDocument.load(source)
    document.save(source)
    assert json.loads(source.read_text(encoding="utf-8")) == data


@pytest.mark.parametrize("data", [None, [], "team", {}, {"team": []}, {"team": None}])
def test_malformed_root_or_team_is_rejected_at_load_time(editor_module, tmp_path, data):
    source = write_config(tmp_path / "invalid.json", data)
    before = source.read_bytes()
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)
    assert source.read_bytes() == before


@pytest.mark.parametrize("role", ["LEADER", "2", "3", "SUPPORT", "5", "6"])
@pytest.mark.parametrize("value", [None, [], "moritaka", 4])
def test_every_present_role_requires_a_character_object(
        editor_module, battle_config, tmp_path, role, value):
    battle_config["team"][role] = value
    source = write_config(tmp_path / "invalid-role.json", battle_config)
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)


@pytest.mark.parametrize("character", [
    {}, {"id": 3}, {"name": None, "id": 3}, {"name": 4, "id": 3},
    {"name": " ", "id": 3}, {"name": "moritaka"},
    {"name": "moritaka", "id": None}, {"name": "moritaka", "id": True},
    {"name": "moritaka", "id": 0}, {"name": "moritaka", "id": -1},
    {"name": "moritaka", "id": 3.0}, {"name": "moritaka", "id": "3.0"},
    {"name": "moritaka", "id": "x"}, {"name": "mob", "element": ""},
    {"name": "mob", "element": True},
    {"name": "mob", "id": 3, "element": "wood"},
    {"name": "moritaka", "id": 3, "AR": []},
])
def test_invalid_character_fields_are_rejected_at_load_time(
        editor_module, battle_config, tmp_path, character):
    battle_config["team"]["LEADER"] = character
    source = write_config(tmp_path / "invalid-character.json", battle_config)
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)


@pytest.mark.parametrize("text", [
    '{"team":{"LEADER":{"name":"a","id":1},"LEADER":{"name":"b","id":2}}}',
    '{"team":{},"team":{}}',
    '{"team":{},"future":NaN}',
    '{"team":',
])
def test_ambiguous_or_invalid_json_never_touches_source(editor_module, tmp_path, text):
    source = tmp_path / "invalid.json"
    source.write_text(text, encoding="utf-8")
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)
    assert source.read_text(encoding="utf-8") == text


def test_utf8_bom_configuration_is_readable(editor_module, battle_config, tmp_path):
    source = tmp_path / "bom.json"
    source.write_text(json.dumps(battle_config), encoding="utf-8-sig")
    assert editor_module.ConfigDocument.load(source).to_dict() == battle_config


@pytest.mark.parametrize("quoted", [False, True])
def test_oversized_numeric_id_is_reported_as_validation_error(editor_module, tmp_path, quoted):
    digits = "3" * 5000
    value = '"' + digits + '"' if quoted else digits
    source = tmp_path / "oversized.json"
    source.write_text('{"team":{"LEADER":{"name":"moritaka","id":' + value + '}}}',
                      encoding="utf-8")
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)


@pytest.mark.parametrize("team", [
    {"2": {"name": "orphan", "id": 2}},
    {"LEADER": {"name": "leader", "id": 1}, "unexpected": {"opaque": True}},
    {"LEADER": {"name": "leader", "id": 1},
     "SUPPORT": {"name": "mob", "element": "wood"}},
])
def test_unsafe_team_shapes_are_rejected_instead_of_reinterpreted(editor_module, tmp_path, team):
    source = write_config(tmp_path / "unsafe.json", {"team": team})
    with pytest.raises(editor_module.ValidationError):
        editor_module.ConfigDocument.load(source)


def test_no_support_draft_loads_but_cannot_be_saved(editor_module, tmp_path):
    data = ordered_config(count=3, support=None)
    source = write_config(tmp_path / "draft.json", data)
    original = source.read_bytes()
    document = editor_module.ConfigDocument.load(source)
    assert document.member_count == 3 and document.support_slot is None
    assert document.to_dict() == data and document.validate()
    assert_rejected_unchanged(editor_module, document, lambda: document.save(source))
    assert source.read_bytes() == original


def test_lowstar_owned_card_and_ar_edits_preserve_unrelated_fields(editor_module, battle_config):
    original = deepcopy(battle_config)
    document = editor_module.ConfigDocument(battle_config)
    document.set_character(1, "mob", element="fire")
    lowstar = document.get_slot(1)
    assert lowstar["name"] == "mob" and lowstar["element"] == "fire"
    assert "id" not in lowstar and lowstar["future_seed"] == {"atk": 10}
    document.set_ar(1, "future_ar_name")
    document.set_character(1, "moritaka", variant_id=4)
    highstar = document.get_slot(1)
    assert highstar["id"] == 4 and "element" not in highstar
    assert highstar["AR"] == "future_ar_name"
    document.set_ar(1, None)
    assert document.get_slot(1).get("AR") is None
    assert document.to_dict()["fight"] == original["fight"]
    assert document.to_dict()["future_root"] == original["future_root"]
    assert battle_config == original


def test_support_extras_are_inspectable_without_mutating_document(editor_module, battle_config):
    battle_config["team"]["SUPPORT"]["future_filter"] = {"keep": [True, None]}
    document = editor_module.ConfigDocument(battle_config)
    expected = {key: value for key, value in battle_config["team"]["SUPPORT"].items()
                if key not in ("name", "id", "AR")}
    extras = document.support_extra_fields()
    assert extras == expected
    extras["future_filter"]["keep"].append("changed outside document")
    assert document.to_dict() == battle_config


def test_legacy_support_fields_follow_member_then_clear_on_identity_replacement(
        editor_module, battle_config):
    battle_config["team"]["SUPPORT"].update({
        "Level": 80, "S.A.Lv": 5, "select_mode": "first",
        "future_filter": {"keep": [None, 0]},
    })
    document = editor_module.ConfigDocument(battle_config)
    support = deepcopy(document.get_slot(4))
    document.set_support_slot(2)
    assert document.support_slot == 2 and document.get_slot(2) == support
    document.reorder_slot(2, 5)
    assert document.support_slot == 5 and document.get_slot(5) == support
    document.set_character(5, "moritaka", variant_id=4)
    assert document.get_slot(5) == support
    document.set_character(5, "moritaka", variant_id=3)
    assert document.get_slot(5) == {"name": "moritaka", "id": 3, "AR": support["AR"]}
    assert document.to_dict()["fight"] == battle_config["fight"]
    assert document.to_dict()["future_root"] == battle_config["future_root"]


def test_reselecting_same_support_keeps_every_legacy_filter(editor_module, battle_config, tmp_path):
    document = editor_module.ConfigDocument(battle_config)
    document.set_character(4, "moritaka", variant_id=4)
    destination = tmp_path / "same-support.json"
    document.save(destination)
    assert json.loads(destination.read_text(encoding="utf-8")) == battle_config


def test_replacing_support_card_keeps_visible_ar_and_clears_hidden_filters(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    document.set_character(4, "moritaka", variant_id=3)
    assert document.support_extra_fields() == {}
    expected = deepcopy(battle_config)
    expected["team"]["SUPPORT"] = {"name": "moritaka", "id": 3, "AR": "ar_moritaka_horkeukamui"}
    assert document.to_dict() == expected


def test_first_support_selection_keeps_existing_ar(editor_module):
    document = editor_module.ConfigDocument(ordered_config(count=4, support=None))
    document.set_ar(3, "an_owned_ar")
    assert document.support_extra_fields(3) == {
        "future": {"original_slot": 3},
    }
    document.set_support_slot(3)
    assert document.member_count == 4 and document.support_slot == 3
    assert members(document) == ["member_1", "member_2", "member_3", "member_4"]
    assert document.get_slot(3) == {"name": "member_3", "id": 3, "AR": "an_owned_ar"}
    assert document.get_slot(2)["future"] == {"original_slot": 2}
    assert document.validate() == []


def test_clearing_support_keeps_member_as_owned_draft(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    before = deepcopy(document.get_slot(4))
    document.set_support_slot(None)
    assert document.member_count == 6 and document.support_slot is None
    assert document.get_slot(4) == before
    assert "SUPPORT" not in document.to_dict()["team"] and document.validate()


def test_support_rejects_lowstar_card(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    assert_rejected_unchanged(editor_module, document, lambda: document.set_character(4, "mob", element="wood"))


def test_lowstar_owned_member_cannot_be_converted_to_support(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    document.set_support_slot(None)
    assert_rejected_unchanged(editor_module, document, lambda: document.set_support_slot(3))


@pytest.mark.parametrize("source,target,expected,support", [
    (1, 3, [2, 3, 1, 4, 5, 6], 4),
    (1, 6, [2, 3, 4, 5, 6, 1], 3),
    (2, 1, [2, 1, 3, 4, 5, 6], 4),
    (3, 5, [1, 2, 4, 5, 3, 6], 3),
    (6, 1, [6, 1, 2, 3, 4, 5], 5),
    (4, 2, [1, 4, 2, 3, 5, 6], 2),
    (4, 6, [1, 2, 3, 5, 6, 4], 6),
])
def test_reordering_removes_and_inserts_whole_members(
        editor_module, source, target, expected, support):
    data = ordered_config()
    original = deepcopy(data)
    document = editor_module.ConfigDocument(data)
    document.reorder_slot(source, target)
    assert members(document) == [f"member_{slot}" for slot in expected]
    assert document.support_slot == support and document.member_count == 6
    for index, original_slot in enumerate(expected, 1):
        assert document.get_slot(index)["future"] == {"original_slot": original_slot}
    assert document.validate() == []
    assert document.to_dict()["future_root"] == original["future_root"]
    assert document.to_dict()["team"]["community"] == original["team"]["community"]
    assert data == original


def test_support_selector_moves_legacy_node_instead_of_swapping(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    expected = [deepcopy(document.get_slot(slot)) for slot in range(1, 7)]
    expected.insert(1, expected.pop(3))
    document.set_support_slot(2)
    assert document.support_slot == 2
    assert [document.get_slot(slot) for slot in range(1, 7)] == expected
    assert document.get_slot(2) == battle_config["team"]["SUPPORT"]
    assert document.to_dict()["fight"] == battle_config["fight"]


@pytest.mark.parametrize("slot", [0, 7, -1, True, 2.0, "2", None])
def test_invalid_reorder_indices_never_change_document(editor_module, slot):
    document = editor_module.ConfigDocument(ordered_config())
    for source, target in ((slot, 2), (2, slot)):
        assert_rejected_unchanged(
            editor_module, document, lambda: document.reorder_slot(source, target),
        )


def test_reorder_cannot_put_support_in_leader_position(editor_module):
    document = editor_module.ConfigDocument(ordered_config(support=2))
    for source, target in ((2, 1), (1, 2), (1, 6)):
        assert_rejected_unchanged(
            editor_module, document, lambda: document.reorder_slot(source, target),
        )


def test_reorder_rejects_empty_destination_and_identity_move_is_noop(editor_module):
    document = editor_module.ConfigDocument(ordered_config(count=3, support=3))
    assert_rejected_unchanged(editor_module, document, lambda: document.reorder_slot(2, 4))
    before = deepcopy(document.to_dict())
    document.reorder_slot(2, 2)
    assert document.to_dict() == before


@pytest.mark.parametrize("slot,expected,support", [
    (2, [1, 3, 4, 5, 6], 3), (3, [1, 2, 4, 5, 6], 3),
    (5, [1, 2, 3, 4, 6], 4), (6, [1, 2, 3, 4, 5], 4),
    (1, [2, 3, 4, 5, 6], 3),
])
def test_remove_compacts_slots_and_tracks_support(editor_module, slot, expected, support):
    document = editor_module.ConfigDocument(ordered_config())
    document.remove_character(slot)
    assert members(document) == [f"member_{number}" for number in expected]
    assert document.member_count == 5 and document.support_slot == support
    assert document.get_slot(6) is None and document.validate() == []
    assert list(document.to_dict()["team"]) == [
        "LEADER" if index == 1 else "SUPPORT" if index == support else str(index)
        for index in range(1, 6)
    ] + ["community"]


def test_remove_support_does_not_reassign_another_member(editor_module):
    document = editor_module.ConfigDocument(ordered_config())
    document.remove_character(4)
    assert members(document) == ["member_1", "member_2", "member_3", "member_5", "member_6"]
    assert document.member_count == 5 and document.support_slot is None
    assert "SUPPORT" not in document.to_dict()["team"] and document.validate()


def test_removing_only_member_returns_to_empty_draft(editor_module):
    document = editor_module.ConfigDocument.new()
    document.set_character(1, "moritaka", variant_id=3)
    document.remove_character(1)
    assert document.to_dict() == {"team": {}}
    assert document.member_count == 0 and document.support_slot is None


def test_leader_removal_requires_choice_when_next_member_is_support(editor_module):
    document = editor_module.ConfigDocument(ordered_config(support=2))
    assert_rejected_unchanged(editor_module, document, lambda: document.remove_character(1))
    for candidate in (1, 2, 7, True, "3"):
        assert_rejected_unchanged(
            editor_module, document,
            lambda: document.remove_character(1, new_leader_slot=candidate),
        )
    document.remove_character(1, new_leader_slot=4)
    assert members(document) == ["member_4", "member_2", "member_3", "member_5", "member_6"]
    assert document.support_slot == 2 and document.member_count == 5
    assert document.get_slot(1)["future"] == {"original_slot": 4}
    assert document.validate() == []


def test_leader_support_only_team_cannot_delete_leader(editor_module):
    document = editor_module.ConfigDocument(ordered_config(count=2, support=2))
    assert_rejected_unchanged(editor_module, document, lambda: document.remove_character(1))


@pytest.mark.parametrize("slot", [0, 7, True, 1.0, "1"])
def test_invalid_member_slots_reject_without_mutation(editor_module, slot):
    document = editor_module.ConfigDocument(ordered_config())
    for operation in (
        lambda: document.set_character(slot, "moritaka", variant_id=3),
        lambda: document.set_ar(slot, "some_ar"),
        lambda: document.set_support_slot(slot),
        lambda: document.remove_character(slot),
    ):
        assert_rejected_unchanged(editor_module, document, operation)


def test_members_can_only_be_added_at_filled_tail(editor_module):
    document = editor_module.ConfigDocument.new()
    assert_rejected_unchanged(
        editor_module, document, lambda: document.set_character(2, "moritaka", variant_id=3),
    )
    document.set_character(1, "moritaka", variant_id=3)
    assert_rejected_unchanged(
        editor_module, document, lambda: document.set_character(3, "moritaka", variant_id=4),
    )
    for operation in (
        lambda: document.set_support_slot(2),
        lambda: document.set_ar(2, "some_ar"),
    ):
        assert_rejected_unchanged(editor_module, document, operation)
    before = deepcopy(document.to_dict())
    document.remove_character(2)
    assert document.to_dict() == before


@pytest.mark.parametrize("fields", [
    {"name": 4, "variant_id": 3}, {"name": "moritaka", "variant_id": True},
    {"name": "moritaka", "variant_id": 0}, {"name": "moritaka", "variant_id": 3.5},
    {"name": "moritaka", "variant_id": "invalid"}, {"name": "mob", "element": True},
    {"name": "mob", "element": "wood", "variant_id": 3},
])
def test_invalid_card_edit_leaves_original_fields_intact(editor_module, battle_config, fields):
    document = editor_module.ConfigDocument(battle_config)
    assert_rejected_unchanged(
        editor_module, document, lambda: document.set_character(1, **fields),
    )


def test_returned_serialization_cannot_modify_document(editor_module, battle_config):
    document = editor_module.ConfigDocument(battle_config)
    exported = document.to_dict()
    exported["team"]["LEADER"]["future_seed"]["atk"] = -100
    exported["fight"]["action"].clear()
    exported["future_root"]["sequence"].append("external")
    assert document.to_dict() == battle_config


def test_save_is_scoped_to_selected_root_and_accepts_nested_directory(
        editor_module, battle_config, tmp_path):
    root = tmp_path / "runtime/data/auto_combat"
    destination = root / "nested/team.JSON"
    destination.parent.mkdir(parents=True)
    document = editor_module.ConfigDocument(battle_config)
    document.save(destination, config_root=root)
    assert document.source_path == destination
    assert json.loads(destination.read_text(encoding="utf-8")) == battle_config


@pytest.mark.parametrize("relative", ["../outside.json", "nested/../../outside.json", "team.txt"])
def test_save_rejects_outside_root_or_wrong_extension_without_changing_source(
        editor_module, battle_config, tmp_path, relative):
    root = tmp_path / "configs"
    source = write_config(root / "source.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    document.set_ar(1, "pending_ar")
    original = source.read_bytes()
    assert_rejected_unchanged(
        editor_module, document, lambda: document.save(root / relative, config_root=root),
    )
    assert source.read_bytes() == original
    assert not (tmp_path / "outside.json").exists()
    assert not list(root.rglob("*.tmp"))


@pytest.mark.parametrize("existing_name", ["team.json", "TEAM.JSON"])
def test_save_rejects_recursive_basename_collision_ignoring_case(
        editor_module, battle_config, tmp_path, existing_name):
    root = tmp_path / "configs"
    duplicate = write_config(root / "nested" / existing_name, battle_config)
    document = editor_module.ConfigDocument(battle_config)
    original = duplicate.read_bytes()
    assert_rejected_unchanged(
        editor_module, document, lambda: document.save(root / "team.json", config_root=root),
    )
    assert duplicate.read_bytes() == original and not (root / "team.json").exists()


def test_save_can_replace_selected_target_without_another_basename_collision(
        editor_module, battle_config, tmp_path):
    destination = write_config(tmp_path / "selected.json", {"keep": "old bytes"})
    document = editor_module.ConfigDocument(battle_config)
    document.save(destination, config_root=tmp_path)
    assert json.loads(destination.read_text(encoding="utf-8")) == battle_config


def test_failed_atomic_save_keeps_original_bytes_pending_edits_and_source(
        editor_module, battle_config, tmp_path, monkeypatch):
    source = write_config(tmp_path / "source.json", battle_config)
    original = source.read_bytes()
    document = editor_module.ConfigDocument.load(source)
    document.set_ar(1, "pending_ar")
    monkeypatch.setattr(os, "replace", Mock(side_effect=OSError("disk failure")))
    assert_rejected_unchanged(
        editor_module, document, lambda: document.save(source, config_root=tmp_path),
    )
    assert source.read_bytes() == original and list(tmp_path.iterdir()) == [source]


def test_failed_first_save_leaves_no_partial_file_or_claimed_source(
        editor_module, battle_config, tmp_path, monkeypatch):
    destination = tmp_path / "new.json"
    document = editor_module.ConfigDocument(battle_config)
    monkeypatch.setattr(os, "replace", Mock(side_effect=OSError("disk failure")))
    assert_rejected_unchanged(editor_module, document, lambda: document.save(destination))
    assert document.source_path is None and not list(tmp_path.iterdir())


def test_rename_moves_original_bytes_without_saving_pending_edits(
        editor_module, battle_config, tmp_path):
    source = write_config(tmp_path / "before.json", battle_config)
    original = source.read_bytes()
    document = editor_module.ConfigDocument.load(source)
    document.set_ar(1, "unsaved_ar")
    pending = deepcopy(document.to_dict())
    target = tmp_path / "after.json"
    document.rename(target, config_root=tmp_path)
    assert not source.exists() and target.read_bytes() == original
    assert document.source_path == target and document.to_dict() == pending
    document.save(target, config_root=tmp_path)
    assert json.loads(target.read_text(encoding="utf-8")) == pending


def test_case_only_rename_updates_source_spelling(editor_module, battle_config, tmp_path):
    source = write_config(tmp_path / "MixedCase.json", battle_config)
    original = source.read_bytes()
    document = editor_module.ConfigDocument.load(source)
    target = tmp_path / "mixedcase.JSON"
    document.rename(target, config_root=tmp_path)
    assert target.read_bytes() == original
    assert document.source_path.name == "mixedcase.JSON"
    assert [path.name for path in tmp_path.iterdir()] == ["mixedcase.JSON"]


@pytest.mark.parametrize("kind", [
    "existing", "duplicate-in-subfolder", "wrong-extension", "outside-root", "different-directory",
])
def test_rename_rejects_unsafe_target_and_keeps_source(
        editor_module, battle_config, tmp_path, kind):
    root = tmp_path / "configs"
    source = write_config(root / "source.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    original = source.read_bytes()
    target, other = root / "target.json", None
    if kind == "existing":
        other = target
    elif kind == "duplicate-in-subfolder":
        other = root / "nested/TARGET.JSON"
    elif kind == "wrong-extension":
        target = root / "target.txt"
    elif kind == "outside-root":
        target = tmp_path / "outside.json"
    elif kind == "different-directory":
        target = root / "other/target.json"
        target.parent.mkdir()
    if other is not None:
        write_config(other, {"keep": "existing"})
        other_bytes = other.read_bytes()
    assert_rejected_unchanged(
        editor_module, document, lambda: document.rename(target, config_root=root),
    )
    assert source.read_bytes() == original
    if other is not None:
        assert other.read_bytes() == other_bytes
    else:
        assert not target.exists()


def test_unsaved_document_cannot_be_renamed(editor_module, battle_config, tmp_path):
    document = editor_module.ConfigDocument(battle_config)
    assert_rejected_unchanged(
        editor_module, document,
        lambda: document.rename(tmp_path / "new.json", config_root=tmp_path),
    )
    assert not list(tmp_path.iterdir())


def test_failed_rename_preserves_original_file_and_source_path(
        editor_module, battle_config, tmp_path, monkeypatch):
    source = write_config(tmp_path / "source.json", battle_config)
    document = editor_module.ConfigDocument.load(source)
    document.set_ar(1, "pending_ar")
    original = source.read_bytes()
    target = tmp_path / "renamed.json"
    failure = Mock(side_effect=OSError("simulated rename failure"))
    monkeypatch.setattr(os, "rename", failure)
    monkeypatch.setattr(os, "link", failure)
    assert_rejected_unchanged(
        editor_module, document, lambda: document.rename(target, config_root=tmp_path),
    )
    assert source.read_bytes() == original and not target.exists()


def make_symlink_or_skip(link, destination, *, directory=False):
    try:
        link.symlink_to(destination, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"This platform cannot create test symlinks: {exc}")


@pytest.mark.parametrize("points_outside", [False, True])
def test_save_rejects_symlink_directory_even_when_target_is_inside_root(
        editor_module, battle_config, tmp_path, points_outside):
    root = tmp_path / "configs"
    root.mkdir()
    actual = (tmp_path / "external") if points_outside else (root / "actual")
    actual.mkdir()
    linked = root / "linked"
    make_symlink_or_skip(linked, actual, directory=True)
    document = editor_module.ConfigDocument(battle_config)
    assert_rejected_unchanged(
        editor_module, document, lambda: document.save(linked / "team.json", config_root=root),
    )
    assert not (actual / "team.json").exists()


def test_save_and_rename_reject_symlink_source_file(editor_module, battle_config, tmp_path):
    root = tmp_path / "configs"
    root.mkdir()
    actual = write_config(tmp_path / "actual.json", battle_config)
    original = actual.read_bytes()
    linked = root / "linked.json"
    make_symlink_or_skip(linked, actual)
    document = editor_module.ConfigDocument.load(linked)
    assert_rejected_unchanged(
        editor_module, document, lambda: document.save(linked, config_root=root),
    )
    assert_rejected_unchanged(
        editor_module, document, lambda: document.rename(root / "renamed.json", config_root=root),
    )
    assert linked.is_symlink() and actual.read_bytes() == original
    assert not (root / "renamed.json").exists()


def test_config_discovery_is_recursive_sorted_and_accepts_extension_case(editor_module, tmp_path):
    directory = tmp_path / "data/auto_combat"
    for relative in ("z.json", "a.JSON", "nested/b.json", "nested/ignored.txt"):
        write_config(directory / relative, {})
    assert [path.relative_to(directory).as_posix()
            for path in editor_module.discover_config_files(directory)] == [
                "a.JSON", "nested/b.json", "z.json",
            ]


def test_module_has_no_standalone_preview_entrypoint(editor_module):
    assert not hasattr(editor_module, "main")


def test_discovery_excludes_linked_files_and_linked_trees(editor_module, tmp_path):
    directory = tmp_path / "configs"
    ordinary = write_config(directory / "ordinary.json", {})
    external = write_config(tmp_path / "external/hidden.json", {})
    make_symlink_or_skip(directory / "linked.json", external)
    make_symlink_or_skip(directory / "linked-tree", external.parent, directory=True)
    assert editor_module.discover_config_files(directory) == [ordinary]


def test_real_host_loader_accepts_plugin_without_module_registration(qt_app, tmp_path):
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
            from app.common.__version__ import __version__
            assert plugin.meta.version == __version__
            widget = plugin.create_widget(parent)
            assert isinstance(widget, QWidget)
            assert plugin.create_widget(parent) is widget
            assert QApplication.instance() is qt_app
            assert manager.set_enabled(result.plugin_id, False)
            assert manager.set_enabled(result.plugin_id, True)
            plugin.on_unload()
        finally:
            if widget is not None:
                widget.close()
                widget.deleteLater()
            parent.close()
            parent.deleteLater()
            qt_app.processEvents()
            if original is not None:
                sys.modules[module_name] = original


@pytest.fixture(params=["zh_cn", "zh_tw", "en_us", "ja_jp"])
def localized_editor(request, qt_app, resources, tmp_path, monkeypatch):
    """Exercise host metadata and ctx.tr against the production resolver."""
    with isolated_host_loader(request.param) as (base, host):
        bundle, _, _ = bundle_context(resources)
        context = base.PluginContext(
            logger=Mock(), signal_bus=bundle.signal_bus,
            service_coordinator=bundle.service_coordinator,
        )
        manager = host.PluginManager(tmp_path / "plugins", context)
        result = manager.load_one(PLUGIN_PATH)
        assert result.ok, manager.failed_plugins
        plugin = manager.loaded_plugins[result.plugin_id]
        widget = plugin.create_widget()
        monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
        monkeypatch.setattr(widget, "_confirm_scripted", lambda *args, **kwargs: True)
        monkeypatch.setattr(widget, "_show_error", Mock())
        widget._ensure_initialized()
        try:
            yield widget, plugin, manager, context
        finally:
            widget.dispose()
            widget.close()
            plugin.on_unload()
            qt_app.processEvents()


def test_host_localizes_navigation_editor_controls_and_dynamic_text(
        localized_editor, battle_config, monkeypatch):
    widget, plugin, manager, context = localized_editor
    table = plugin.meta.i18n[context.language_code]
    title = {
        "zh_cn": "作战配置", "zh_tw": "作戰配置",
        "en_us": "Combat Config", "ja_jp": "戦闘設定",
    }[context.language_code]
    assert plugin.meta.name == title == widget.windowTitle()
    assert plugin.meta.description == table["编辑队伍、初始站位和作战回合"]
    assert manager.pop_pending_nav_entries() == [(plugin.meta.plugin_id, plugin)]
    assert context.tr("$作战配置", plugin.meta.i18n) == title
    for source, translated in table.items():
        assert context.tr("$" + source, plugin.meta.i18n) == translated, source
    toolbar = widget.layout().itemAt(0).layout()
    assert toolbar.itemAt(0).widget().text() == title
    widgets = (toolbar.itemAt(index).widget() for index in range(toolbar.count()))
    buttons = [item for item in widgets if isinstance(item, fluent.PushButton)]
    assert [button.text() for button in buttons] == [
        table[key] for key in ("新建", "导入", "另存为", "重命名", "保存")
    ]
    save = buttons[-1]
    assert isinstance(save, fluent.PrimaryPushButton)
    assert save.toolTip() == table["保存当前配置（Ctrl+S）"]
    assert widget.config_search.placeholderText() == table["筛选配置名称"]
    assert widget.rows[0].up_button.toolTip() == table["上移一位"]
    assert widget.file_label.text() == table["新配置（尚未保存）"]
    assert widget.guild_picker.toolTip() == table["未指定公会"]
    assert widget.support_filters.accessibleName() == table["助战筛选"]
    assert widget.support_filters.inputs["Level"].placeholderText() == table["不限"]
    assert widget.support_filters.mode.currentText() == table["默认（best）"]
    assert widget.resource_label.text() == table["当前资源：{p0} 个角色卡面，{p1} 张 AR"].format(p0=4, p1=2)
    empty_ar = {
        "zh_cn": "未指定 AR", "zh_tw": "未選擇 AR",
        "en_us": "No AR assigned", "ja_jp": "AR の指定なし",
    }[context.language_code]
    assert all(row.ar_combo.accessibleName() == empty_ar for row in widget.rows)
    widget._prepare_picker(widget.rows[0].ar_combo)
    assert widget.rows[0].ar_combo.picker.choices.item(0).text() == empty_ar
    source = write_config(widget.data_dir / "team.json", battle_config)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))
    buttons[1].click()
    assert widget.document.source_path == source
    assert widget.guild_picker.toolTip() == "summoners"
    assert widget.support_filters.inputs["Level"].text() == "70"
    assert widget.support_filters.reset_button.text() == table["恢复默认"]
    assert [row.role_label.text() for row in widget.rows] == [
        table[key] for key in ("队长", "队员", "队员", "助战", "候补", "候补")
    ]
    assert widget.status_label.text() == table["已打开配置。"]
    picker_button = widget.rows[0].character_combo
    widget._prepare_picker(picker_button)
    picker = picker_button.picker
    assert picker.search.placeholderText() == table["输入英文名筛选角色"]
    picker.search.setText("moritaka")
    assert picker.count.text() == table["{p0} 个结果"].format(p0=2)
    assert {picker.choices.item(index).text() for index in range(picker.choices.count())} == {
        "moritaka / 03 · 5★ · wood · longslash", "moritaka / 04 · 5★ · fire · shoot",
    }
    picker.search.setText("no_such_character")
    assert picker.count.text() == table["没有匹配结果，请修改关键词。"]
    widget._ar_changed(1, widget.catalog.find_ar("ar_moritaka_horkeukamui"))
    assert widget.file_label.text() == table["● 未保存修改 ·"] + " team.json"


def test_translated_model_load_catalog_and_save_errors_use_host_language(
        localized_editor, editor_module, battle_config, tmp_path, monkeypatch):
    widget, plugin, _, context = localized_editor
    table = plugin.meta.i18n[context.language_code]
    source = load_editor_data(widget, battle_config)
    before = deepcopy(widget.document.to_dict())
    with pytest.raises(ValueError) as invalid_ar:
        widget.document.set_ar(1, 42)
    assert str(invalid_ar.value) == table["AR 名称必须是文字或 null。"]
    with pytest.raises(ValueError) as invalid_path:
        widget.save_file(widget.data_dir / "bad.txt")
    assert str(invalid_path.value) == table["配置文件名必须以 .json 结尾。"]
    malformed = widget.data_dir / "malformed.json"
    malformed.write_text('{"team": {}, "team": {}}', encoding="utf-8")
    with pytest.raises(ValueError) as invalid_json:
        widget.load_file(malformed, check_unsaved=False)
    assert str(invalid_json.value) == table["JSON 中存在重复字段：{p0}"].format(p0="team")
    missing = tmp_path / "missing-resource"
    with pytest.raises(editor_module.CatalogError) as invalid_catalog:
        editor_module.ResourceCatalog.from_root(missing, translate=widget._t)
    assert str(invalid_catalog.value) == table["资源目录不存在或不是文件夹：{p0}"].format(p0=missing)
    (widget.catalog.root / "index/characters.json").write_text("[]", encoding="utf-8")
    with pytest.raises(editor_module.CatalogError) as invalid_index:
        editor_module.ResourceCatalog.from_root(widget.catalog.root, translate=widget._t)
    assert str(invalid_index.value) == table[
        "资源索引 {p0} 格式错误：顶层必须是 JSON 对象。"
    ].format(p0="characters.json")
    original = source.read_bytes()
    monkeypatch.setattr(os, "replace", Mock(side_effect=OSError("disk failure")))
    with pytest.raises(ValueError) as failed_save:
        widget.save_file(source)
    assert str(failed_save.value) == table["配置保存失败，原文件未改动：{p0}"].format(p0="disk failure")
    assert source.read_bytes() == original
    assert widget.document.to_dict() == before and widget.document.source_path == source


def test_localized_edit_save_keeps_runtime_identifiers_and_opaque_json(
        localized_editor, battle_config):
    widget, plugin, _, context = localized_editor
    table = plugin.meta.i18n[context.language_code]
    load_editor_data(widget, battle_config)
    assert [widget.support_combo.itemData(index) for index in range(widget.support_combo.count())] == [None, 2, 3, 4, 5, 6]
    assert [widget.support_combo.itemText(index) for index in range(1, widget.support_combo.count())] == [
        "2 · moritaka", "3 · mob", "4 · moritaka", "5 · moritaka", "6 · moritaka",
    ]
    assert widget.catalog.find_character("mob", element="wood").key == ("mob", None, "wood")
    option = widget.catalog.find_character("moritaka", 3)
    assert (option.key, option.element, option.weapon) == (("moritaka", 3, None), "wood", "longslash")
    assert widget.catalog.find_ar("ar_shino_moritaka").label == "ar_shino_moritaka"
    widget._ar_changed(1, widget.catalog.find_ar("ar_moritaka_horkeukamui"))
    destination = widget.data_dir / "localized.json"
    assert widget.save_file(destination)
    expected = deepcopy(battle_config)
    expected["team"]["LEADER"]["AR"] = "ar_moritaka_horkeukamui"
    assert json.loads(destination.read_text(encoding="utf-8")) == expected
    assert widget.document.to_dict() == expected
    assert widget.status_label.text() == table["已保存：{p0}"].format(p0="localized.json")


def test_all_locales_cover_every_source_and_preserve_format_fields(editor_module):
    translations = editor_module._PLUGIN_I18N
    assert set(translations) == {"zh_cn", "zh_tw", "en_us", "ja_jp"}
    sources = set(translations["zh_cn"])
    assert sources
    formatter = Formatter()

    def placeholders(value):
        return {(field, conversion, spec) for _, field, spec, conversion in formatter.parse(value)
                if field is not None}

    for locale, table in translations.items():
        assert set(table) == sources, locale
        for source, translated in table.items():
            assert isinstance(translated, str) and translated.strip(), (locale, source)
            assert placeholders(source) == placeholders(translated), (locale, source)
            if locale == "zh_cn":
                assert translated == source

    tree = ast.parse(PLUGIN_PATH.read_text(encoding="utf-8"))
    protected = set()
    translated_sources = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "_PLUGIN_I18N"
                for target in node.targets):
            protected.update(id(child) for child in ast.walk(node.value))
        if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id == "_t"
                or isinstance(node.func, ast.Attribute) and node.func.attr == "_t"):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                translated_sources.add(node.args[0].value)
                protected.add(id(node.args[0]))
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and node.value.startswith("$") and len(node.value) > 1):
            translated_sources.add(node.value[1:])
            protected.add(id(node))
    assert translated_sources == sources
    unlocalized = [(node.lineno, node.value) for node in ast.walk(tree)
                   if isinstance(node, ast.Constant) and isinstance(node.value, str)
                   and re.search(r"[\u3400-\u9fff]", node.value) and id(node) not in protected]
    assert not unlocalized, unlocalized


def test_production_resolver_maps_hong_kong_to_traditional(editor_module):
    with isolated_host_loader():
        from app.core.plugins.i18n import resolve_plugin_i18n_text
        assert resolve_plugin_i18n_text(
            "$作战配置", editor_module._PLUGIN_I18N, language_code="zh-HK",
        ) == "作戰配置"


def test_editor_without_host_keeps_simplified_chinese(editor, editor_module):
    assert editor.windowTitle() == "作战配置"
    assert editor.file_label.text() == "新配置（尚未保存）"
    assert editor.resource_label.text() == "当前资源：4 个角色卡面，2 张 AR"
    with pytest.raises(editor_module.ValidationError) as error:
        editor.document.set_ar(1, "ar_shino_moritaka")
    assert str(error.value) == "请先为该槽位选择角色，再设置 AR。"


@pytest.fixture
def editor(editor_module, qt_app, resources, tmp_path, monkeypatch):
    widget = editor_module.ConfigEditorWidget(
        resource_root=resources, data_dir=tmp_path / "data/auto_combat",
    )
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    monkeypatch.setattr(widget, "_confirm_scripted", lambda *args, **kwargs: True)
    monkeypatch.setattr(widget, "_confirm_support_replacement", lambda *args, **kwargs: True)
    monkeypatch.setattr(widget, "_show_error", Mock())
    widget._ensure_initialized()
    yield widget
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    widget.dispose()
    widget.close()
    widget.deleteLater()
    qt_app.processEvents()


def load_editor_data(editor, data, name="team.json"):
    path = write_config(editor.data_dir / name, data)
    assert editor.load_file(path, check_unsaved=False)
    return path


def test_combat_controls_update_one_document_and_preserve_readonly_preview(editor, battle_config, qt_app):
    source = load_editor_data(editor, battle_config)
    editor.resize(1084, 810)
    editor.show()
    editor.team_fold.click()
    qt_app.processEvents()
    card = editor.combat_card
    assert not editor.rows[0].character_combo.isVisible()
    assert card.workspace.isVisible() and card.board.focusPolicy() == Qt.NoFocus
    first_step = card.step_bar.itemAt(0).widget()
    assert isinstance(first_step, fluent.PrimaryPushButton)
    assert any(type(button) is fluent.PushButton and button.text() == first_step.text()
               for button in card.turn_editor.findChildren(fluent.PushButton))
    assert card.phase_buttons["opening"].width() == pytest.approx(card.phase_buttons["loop"].width(), abs=1)
    original = deepcopy(editor.document.to_dict())
    QTest.mouseClick(card.board, Qt.LeftButton, pos=card.board._tile(0, 0).center())
    card.phase_buttons["loop"].click()
    assert not editor._dirty and card.board.selected is None and original == editor.document.to_dict()
    card.fold.click()
    assert not card.workspace.isVisible()
    editor.team_fold.click()
    assert editor.rows[0].character_combo.isVisible()
    card.fold.click()
    card.add_turn.click()
    assert editor._dirty and card.active["loop"] == 1
    card.actor.activated.emit(card.actor.findData(2))
    move_right = next(b for b in card.turn_editor.findChildren(fluent.PushButton) if b.text() == "→ 右")
    move_right.click()
    card.step_bar.itemAt(0).widget().click()
    card.earlier.click()
    assert editor.document.to_dict()["fight"]["action"]["loop"]["0"] == {"char": 2, "action": ["R"]}
    assert card.board.positions[2] == (2, 1)
    qt_app.processEvents()
    width, height = card.board.size().toTuple()
    right_height = card.turn_editor.height()
    stay = next(b for b in card.turn_editor.findChildren(fluent.PushButton) if b.text() == "· 原地")
    for _ in range(24):
        stay.click()
    qt_app.processEvents()
    assert card.board.size().toTuple() == (width, height)
    assert card.turn_editor.height() > right_height
    last_step = card.step_bar.itemAt(24).widget()
    assert isinstance(last_step, fluent.PrimaryPushButton)
    assert last_step.geometry().bottom() < card.step_bar.parentWidget().height()
    card.later.click()
    card.remove.click()
    assert editor.document.to_dict() == original
    card.phase_buttons["opening"].click()
    card.step_bar.itemAt(0).widget().click()
    assert "开场 01" in card.issue.text()
    with pytest.raises(ValueError, match="开场 01"):
        editor.save_file(source)
    assert json.loads(source.read_text(encoding="utf-8")) == original
    move_right.click()
    expected = editor.document.to_dict()
    assert editor.save_file(source) and editor.load_file(source)
    assert editor.document.to_dict() == expected and not editor._dirty
    card.mode_buttons[False].click()
    assert not card.workspace.isVisible() and "fight" not in editor.document.to_dict()
    card.mode_buttons[True].click()
    assert editor.document.to_dict() == expected


def test_formation_dialog_stages_grid_size_and_drag_until_apply(editor, editor_module, battle_config, qt_app, monkeypatch):
    source = load_editor_data(editor, battle_config)
    editor.resize(1084, 810)
    editor.show()
    editor.team_fold.click()
    qt_app.processEvents()
    card = editor.combat_card
    before = editor.document.to_dict()

    def size_only(dialog):
        dialog.show()
        qt_app.processEvents()
        picker = dialog.sizes
        title = dialog.findChild(fluent.SubtitleLabel)
        assert picker.mapTo(dialog, QPoint()).x() == title.mapTo(dialog, QPoint()).x()
        assert picker.width() >= 84 and picker.height() >= 36
        board = dialog.board
        assert abs(board.mapTo(dialog.widget, board.rect().center()).x() - dialog.widget.rect().center().x()) <= 1
        picker.setCurrentIndex(picker.findData((3, 3)))
        return 1

    monkeypatch.setattr(editor_module._FormationDialog, "exec", size_only)
    card.edit_formation.click()
    assert card.field == (3, 3) and not editor._dirty and editor.document.to_dict() == before

    def swap(dialog):
        dialog.show()
        qt_app.processEvents()
        board = dialog.board
        first, second = (board._tile(i, 0).center() for i in (0, 1))
        grab_point = first - QPoint(7, 5)
        crossed = board._tile(0, 1).center()
        empty = board._tile(2, 0).center()
        start_positions = board.positions.copy()
        changes = []
        board.positionChanged.connect(lambda: changes.append(board.positions.copy()))
        source_color = board.grab().toImage().pixelColor(first)
        QTest.mousePress(board, Qt.LeftButton, pos=grab_point)
        QTest.mouseMove(board, crossed)
        frame = board.grab().toImage()
        assert board.cursor().shape() == Qt.ClosedHandCursor
        assert frame.pixelColor(crossed + (first - grab_point)) == source_color
        swap_preview = frame.pixelColor(first)
        QTest.mouseMove(board, empty)
        assert board.grab().toImage().pixelColor(first) != swap_preview
        QTest.mouseMove(board, second)
        assert board.positions == start_positions and changes == []
        QTest.mouseRelease(board, Qt.LeftButton, pos=second)
        assert board.positions == {**start_positions, 1: (1, 0), 2: (0, 0)}
        assert changes == [board.positions]

    def cancel_swap(dialog):
        swap(dialog)
        return 0

    monkeypatch.setattr(editor_module._FormationDialog, "exec", cancel_swap)
    card.edit_formation.click()
    assert not editor._dirty and editor.document.to_dict() == before

    def apply_swap(dialog):
        swap(dialog)
        return 1

    monkeypatch.setattr(editor_module._FormationDialog, "exec", apply_swap)
    card.edit_formation.click()
    assert editor._dirty and editor.save_file(source)
    assert editor.load_file(source)
    assert card.field == (2, 3) and card.origin == (1, 0)
    assert editor.document.to_dict()["fight"]["pos"] == {"1": [0, 0], "2": [-1, 0], "3": [-1, 1], "4": [0, 1]}


@pytest.mark.parametrize("cancel", ["escape", "outside"])
def test_cancel_formation_drag_then_click_to_place(editor, editor_module, battle_config, qt_app, cancel):
    load_editor_data(editor, battle_config)
    editor.resize(1084, 810)
    editor.show()
    initial = editor.document.combat.positions()
    dialog = editor_module._FormationDialog(editor, initial, (2, 5))
    dialog.show()
    qt_app.processEvents()
    assert dialog.isVisible()
    board = dialog.board
    first = board._tile(0, 0).center()
    empty = board._tile(4, 0).center()
    QTest.mousePress(board, Qt.LeftButton, pos=first)
    QTest.mouseMove(board, empty)
    assert board.cursor().shape() == Qt.ClosedHandCursor
    if cancel == "escape":
        QTest.keyClick(board, Qt.Key_Escape)
        QTest.mouseRelease(board, Qt.LeftButton, pos=empty)
    else:
        QTest.mouseRelease(board, Qt.LeftButton, pos=QPoint(-10, first.y()))
    assert dialog.isVisible() and board.positions == initial
    assert board.selected is None and board.cursor().shape() != Qt.ClosedHandCursor

    QTest.mousePress(board, Qt.LeftButton, pos=first)
    jitter = first + QPoint(max(0, QApplication.startDragDistance() - 1), 0)
    QTest.mouseMove(board, jitter)
    assert board.cursor().shape() != Qt.ClosedHandCursor
    QTest.mouseRelease(board, Qt.LeftButton, pos=jitter)
    assert board.selected == 1
    QTest.mouseClick(board, Qt.LeftButton, pos=empty)
    assert board.positions == {**initial, 1: (4, 0)}
    assert not editor._dirty and editor.document.combat.positions() == initial
    dialog.reject()


def test_unsupported_combat_shows_location_and_still_allows_team_edit(editor, battle_config):
    battle_config["fight"]["action"]["loop"]["0"]["action"] = ["future"]
    path = load_editor_data(editor, battle_config)
    card = editor.combat_card
    assert card.summary.text() == "原脚本（只读）" and "循环 01" in card.issue.text()
    assert all(not button.isEnabled() and not button.isChecked() for button in card.mode_buttons.values())
    assert editor.rows[0].ar_combo.isEnabled()
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    assert editor.save_file(path)
    assert json.loads(path.read_text(encoding="utf-8"))["fight"] == battle_config["fight"]


def choose_guild(editor, key):
    picker = editor.guild_picker
    picker.click()
    assert picker.popup.isVisible()
    choices = picker.choices
    item = next(choices.item(i) for i in range(choices.count()) if choices.item(i).data(Qt.UserRole) == key)
    choices.scrollToItem(item)
    QTest.mouseClick(choices.viewport(), Qt.LeftButton, pos=choices.visualItemRect(item).center())
    assert not picker.popup.isVisible()


def test_team_footer_shows_guild_icons_and_inline_filters(editor, battle_config, qt_app):
    editor.resize(900, 800)
    editor.show()
    qt_app.processEvents()
    picker, panel = editor.guild_picker, editor.support_filters
    controls = [*panel.inputs.values(), panel.mode]
    assert editor.team_card.layout().itemAt(editor.team_card.layout().count() - 1).widget() is editor.team_footer
    assert picker.geometry().right() < panel.geometry().left()
    assert all(a.geometry().right() < b.geometry().left() for a, b in zip(controls, controls[1:]))
    assert len({control.geometry().center().y() for control in controls}) == 1
    assert abs(controls[-1].geometry().right() - panel.rect().right()) <= 1
    assert not panel.isEnabled() and not picker.icon().isNull()
    editor.team_fold.click()
    assert all(not control.isVisible() for control in [picker, *controls])
    editor.team_fold.click()
    assert all(control.isVisible() for control in [picker, *controls])

    battle_config["team"]["community"] = "old_guild"
    path = load_editor_data(editor, battle_config)
    assert picker.toolTip() == "[索引缺失] old_guild" and not editor._dirty
    assert editor.save_file(path) and json.loads(path.read_text(encoding="utf-8")) == battle_config
    QTest.keyClick(picker, Qt.Key_Return)
    items = [picker.choices.item(i) for i in range(picker.choices.count())]
    assert [item.data(Qt.UserRole) for item in items] == [None, "crafters", "summoners", "old_guild"]
    assert all(not item.text() and not item.icon().isNull() and item.toolTip() for item in items)
    assert all(picker.choices.visualItemRect(item).height() >= picker.choices.iconSize().height() for item in items)
    assert picker.choices.currentItem().data(Qt.UserRole) == "old_guild"
    picker.choices.setCurrentRow(1)
    QTest.keyClick(picker.choices, Qt.Key_Return)
    assert not picker.popup.isVisible()
    assert editor._dirty and editor.document.community == "crafters" and picker.toolTip() == "crafters"
    assert picker.icon().cacheKey() == editor._icon(editor.catalog.communities["crafters"]).cacheKey()
    choose_guild(editor, "summoners")
    assert picker.choices.count() == 3 and editor.catalog.communities["summoners"].name == "summoners_badge.png"
    choose_guild(editor, None)
    assert editor.save_file(path)
    del battle_config["team"]["community"]
    assert json.loads(path.read_text(encoding="utf-8")) == battle_config


def test_inline_support_filters_and_guild_round_trip_without_changing_combat(
        editor, battle_config, qt_app):
    member = battle_config["team"]["SUPPORT"]
    member.update({"S.A.Lv": 1, "future_filter": {"keep": True}})
    path = load_editor_data(editor, battle_config)
    editor.show()
    qt_app.processEvents()
    panel = editor.support_filters
    assert panel.inputs["Level"].text() == "70" and panel.mode.currentData() is None
    panel.inputs["Level"].clearButton.click()
    QTest.keyClicks(panel.inputs["Skill"], "0")
    panel.mode.setCurrentIndex(panel.mode.findData("first"))
    choose_guild(editor, "crafters")
    panel.inputs["ATK"].setFocus()
    QTest.keyClicks(panel.inputs["ATK"], "123")
    assert editor._dirty and editor.document.get_slot(4)["ATK"] == 123
    assert json.loads(path.read_text(encoding="utf-8")) == battle_config
    QTest.keyClick(panel.inputs["ATK"], Qt.Key_S, Qt.ControlModifier)
    qt_app.processEvents()
    assert not editor._dirty
    del member["Level"]
    member.update({"Skill": 0, "select_mode": "first", "ATK": 123})
    battle_config["team"]["community"] = "crafters"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == battle_config and list(stored["team"]["SUPPORT"]) == list(member)
    assert editor.load_file(path, check_unsaved=False) and editor.document.to_dict() == stored
    assert panel.inputs["ATK"].text() == "123" and panel.inputs["Skill"].text() == "0"
    assert panel.inputs["Level"].text() == "" and panel.mode.currentData() == "first"


def test_inline_filters_preserve_legacy_values_and_reset_only_known_filters(editor, battle_config):
    member = battle_config["team"]["SUPPORT"]
    member.update({"Skill": "legacy", "SLevel": 5, "select_mode": "future_mode", "extension": [7]})
    path = load_editor_data(editor, battle_config)
    panel = editor.support_filters
    assert panel.inputs["Skill"].text() == "legacy"
    assert panel.mode.currentData() == "future_mode" and "SLevel=5" in panel.seed_note.text()
    QTest.keyClicks(panel.inputs["HP"], "-")
    assert panel.inputs["HP"].text() == "" and not editor._dirty
    QTest.keyClicks(panel.inputs["HP"], "1")
    assert "种子" in editor.status_label.text() and panel.inputs["HP"].text() == ""
    assert editor.document.to_dict() == battle_config and not editor._dirty

    QTest.keyClicks(panel.inputs["S.A.Lv"], "7")
    member["S.A.Lv"] = 7
    assert editor.document.to_dict() == battle_config
    panel.reset_button.click()
    for key in ("Level", "Skill", "SLevel", "select_mode", "S.A.Lv"):
        del member[key]
    assert all(not field.text() for field in panel.inputs.values())
    assert panel.mode.count() == 3 and panel.mode.currentIndex() == 0 and panel.seed_note.isHidden()
    assert not panel.reset_button.isEnabled()
    assert editor.save_file(path) and json.loads(path.read_text(encoding="utf-8")) == battle_config


def test_support_ar_picker_writes_and_clears_only_ar(editor, battle_config):
    source = load_editor_data(editor, battle_config)
    button = editor.rows[3].ar_combo
    assert button.isEnabled() and button.accessibleName() == "ar_moritaka_horkeukamui"
    editor._prepare_picker(button)
    picker = button.picker
    picker.search.setText("ar_shino")
    picker.search.returnPressed.emit()
    assert editor.save_file(source)
    expected = deepcopy(battle_config)
    expected["team"]["SUPPORT"]["AR"] = "ar_shino_moritaka"
    assert json.loads(source.read_text(encoding="utf-8")) == expected
    editor._prepare_picker(button)
    picker.search.returnPressed.emit()
    assert editor.save_file(source)
    del expected["team"]["SUPPORT"]["AR"]
    assert json.loads(source.read_text(encoding="utf-8")) == expected


@pytest.mark.parametrize("conditions", [
    {"Level": 0, "SLevel": None, "Skill": "legacy", "select_mode": "future_mode"},
    {"Skill": 100, "S.A.Lv": 0, "HP": 0, "select_mode": "first", "future_filter": None},
])
def test_team_edits_and_save_preserve_legacy_support_fields_and_order(
        editor, battle_config, conditions):
    battle_config["team"]["SUPPORT"].update(conditions)
    source = load_editor_data(editor, battle_config)
    before = deepcopy(editor.document.get_slot(4))
    editor._reorder_character(4, 2)
    assert editor.document.support_slot == 2
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    assert editor.save_file(source)
    saved = json.loads(source.read_text(encoding="utf-8"))
    assert saved["team"]["SUPPORT"] == before
    assert list(saved["team"]["SUPPORT"].items()) == list(before.items())
    assert saved["fight"] == battle_config["fight"]
    assert saved["future_root"] == battle_config["future_root"]


def test_editor_uses_existing_fluent_controls_and_contiguous_add_rows(editor):
    assert type(editor.config_combo) is fluent.ComboBox
    assert type(editor.support_combo) is fluent.ComboBox
    assert type(editor.config_search) is fluent.SearchLineEdit
    assert type(editor.team_card) is fluent.SimpleCardWidget
    assert editor.support_combo.currentData() is None
    assert not editor.support_combo.isEnabled()
    assert [row.character_combo.isEnabled() for row in editor.rows] == [True] + [False] * 5
    for row in editor.rows:
        assert isinstance(row.character_combo, fluent.DropDownPushButton)
        assert isinstance(row.ar_combo, fluent.DropDownPushButton)
        assert type(row.character_combo.picker.search) is fluent.SearchLineEdit
        assert type(row.character_combo.picker.choices) is fluent.ListWidget
        assert type(row.up_button) is fluent.ToolButton
        assert type(row.down_button) is fluent.ToolButton
        assert type(row.remove_button) is fluent.ToolButton
    editor._character_changed(1, editor.catalog.find_character("moritaka", 3))
    assert editor.document.member_count == 1
    assert [row.character_combo.isEnabled() for row in editor.rows] == [True, True] + [False] * 4
    assert not editor.rows[0].up_button.isEnabled()
    assert not editor.rows[0].down_button.isEnabled()


def test_wheel_over_closed_selectors_never_changes_the_team(
        editor, qt_app, battle_config):
    load_editor_data(editor, battle_config)
    before = deepcopy(editor.document.to_dict())
    selected = (editor.config_combo.currentData(), editor.support_combo.currentData())
    labels = [(row.character_combo.accessibleName(), row.ar_combo.accessibleName())
              for row in editor.rows]
    editor.show()
    qt_app.processEvents()
    targets = [editor.config_combo, editor.support_combo, editor.guild_picker, editor.support_filters.mode]
    for row in editor.rows:
        for button in (row.character_combo, row.ar_combo):
            assert not button.picker.menu.isVisible()
            targets.extend((button, button.picker.image, button.picker.label))
    for target in targets:
        position = target.rect().center()
        for delta in (-120, 120):
            event = QWheelEvent(
                QPointF(position), QPointF(target.mapToGlobal(position)),
                QPoint(), QPoint(0, delta), Qt.NoButton, Qt.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(target, event)
    qt_app.processEvents()
    assert editor.document.to_dict() == before and not editor._dirty
    assert (editor.config_combo.currentData(), editor.support_combo.currentData()) == selected
    assert [(row.character_combo.accessibleName(), row.ar_combo.accessibleName())
            for row in editor.rows] == labels
    assert all(not button.picker.menu.isVisible() for row in editor.rows
               for button in (row.character_combo, row.ar_combo))


@pytest.mark.parametrize("existing_source", [False, True])
def test_ctrl_s_saves_from_editor_children_and_is_scoped_to_the_page(
        editor, qt_app, battle_config, monkeypatch, existing_source):
    if existing_source:
        source = load_editor_data(editor, battle_config)
        editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
        pending = deepcopy(editor.document.to_dict())
    save_as = Mock(return_value=False)
    monkeypatch.setattr(editor, "_save_as_clicked", save_as)
    save = Mock(wraps=editor._save_clicked)
    monkeypatch.setattr(editor, "_save_clicked", save)
    other_page = QWidget()
    other_page.setFocusPolicy(Qt.StrongFocus)
    try:
        assert editor.save_shortcut.context() == Qt.WidgetWithChildrenShortcut
        assert editor.save_shortcut.key().toString() == "Ctrl+S"
        editor.show()
        editor.activateWindow()
        editor.rows[0].character_combo.setFocus()
        qt_app.processEvents()
        QTest.keyClick(editor.rows[0].character_combo, Qt.Key_S, Qt.ControlModifier)
        qt_app.processEvents()
        save.assert_called_once()
        if existing_source:
            assert json.loads(source.read_text(encoding="utf-8")) == pending
            assert not editor._dirty
            save_as.assert_not_called()
        else:
            save_as.assert_called_once()
        other_page.show()
        other_page.activateWindow()
        other_page.setFocus()
        qt_app.processEvents()
        QTest.keyClick(other_page, Qt.Key_S, Qt.ControlModifier)
        qt_app.processEvents()
        save.assert_called_once()
    finally:
        other_page.close()
        other_page.deleteLater()


@pytest.mark.parametrize("theme", [fluent.Theme.LIGHT, fluent.Theme.DARK])
@pytest.mark.parametrize("kind,query,key", [
    ("character", "moritaka 04", ("moritaka", 4, None)),
    ("ar", "horkeukamui", "ar_moritaka_horkeukamui"),
])
def test_picker_reopening_resets_query_and_keeps_large_icons_and_typed_selection(
        editor, battle_config, kind, query, key, theme):
    load_editor_data(editor, battle_config)
    button = editor.rows[0].character_combo if kind == "character" else editor.rows[0].ar_combo
    previous_theme = fluent.theme()
    before = deepcopy(editor.document.to_dict())
    try:
        fluent.setTheme(theme)
        editor._prepare_picker(button)
        picker = button.picker
        icon_size = picker.choices.iconSize()
        assert icon_size.width() == icon_size.height() and icon_size.width() >= 44
        picker.search.setText(query)
        editor._prepare_picker(button)
        assert picker.search.text() == "" and picker.choices.count() > 1
        picker.search.setText(query)
        assert picker.choices.count() == 1
        item = picker.choices.item(0)
        assert item.data(Qt.UserRole).key == key
        assert not item.icon().isNull()
        assert item.sizeHint().height() >= icon_size.height()
        assert editor.document.to_dict() == before and not editor._dirty
        picker.choices.itemClicked.emit(item)
        if kind == "character":
            assert editor.document.get_slot(1)["id"] == 4
        else:
            assert editor.document.get_slot(1)["AR"] == key
        assert editor._dirty
        assert editor.document.to_dict()["fight"] == battle_config["fight"]
    finally:
        fluent.setTheme(previous_theme)


@pytest.mark.parametrize("themes", [
    (fluent.Theme.DARK,),
    (fluent.Theme.LIGHT, fluent.Theme.DARK, fluent.Theme.LIGHT),
], ids=["dark-startup", "light-dark-light"])
def test_team_list_theme_follows_fluent_theme_with_a_light_native_palette(
        editor_module, qt_app, resources, tmp_path, themes):
    previous_theme = fluent.theme()
    host = QWidget()
    host.resize(1200, 1100)
    host.setAutoFillBackground(True)
    widget = None
    try:
        fluent.setTheme(themes[0])
        widget = editor_module.ConfigEditorWidget(
            host, resource_root=resources, data_dir=tmp_path / "data/auto_combat",
        )
        widget.setGeometry(host.rect())
        # The host paints its themed background while native Qt controls can
        # still retain the operating system's light palette.
        native_palette = QPalette(widget.palette())
        native_palette.setColor(QPalette.Window, QColor("#efefef"))
        widget.setPalette(native_palette)
        first_card = widget.rows[0].role_label.parentWidget()
        contents = first_card.parentWidget()
        assert widget.page_scroll.widget().isAncestorOf(contents)
        for theme in themes:
            palette = QPalette(host.palette())
            palette.setColor(
                QPalette.Window,
                QColor("#252525") if theme == fluent.Theme.DARK else QColor("#f6f8fc"),
            )
            host.setPalette(palette)
            fluent.setTheme(theme)
            host.show()
            qt_app.processEvents()
            QTest.qWait(160)  # Allow the framework's theme color animation to settle.
            image = host.grab().toImage()
            ratio = image.devicePixelRatio()
            points = {
                "list margin": contents.mapTo(host, QPoint(contents.width() // 2, 1)),
                "row background": first_card.mapTo(
                    host, QPoint(first_card.width() - 6, first_card.height() // 2),
                ),
            }
            for area, point in points.items():
                color = image.pixelColor(round(point.x() * ratio), round(point.y() * ratio))
                brightness = max(color.red(), color.green(), color.blue())
                if theme == fluent.Theme.DARK:
                    assert brightness < 100, (area, color.name(), theme)
                else:
                    assert brightness > 180, (area, color.name(), theme)
    finally:
        if widget is not None:
            widget.dispose()
        host.close()
        host.deleteLater()
        qt_app.processEvents()
        fluent.setTheme(previous_theme)


def test_unspecified_ar_is_a_real_clear_selection_and_never_written_as_label(editor, battle_config):
    source = load_editor_data(editor, battle_config)
    button = editor.rows[0].ar_combo
    editor._prepare_picker(button)
    first = button.picker.choices.item(0)
    assert first.text() == "未指定 AR" and first.data(Qt.UserRole) is None
    button.picker.choices.itemClicked.emit(first)
    assert editor.document.get_slot(1).get("AR") is None
    assert editor.save_file(source)
    saved = json.loads(source.read_text(encoding="utf-8"))
    assert saved["team"]["LEADER"].get("AR") is None
    assert "未指定 AR" not in source.read_text(encoding="utf-8")
    assert "fight" in saved and not editor._dirty


@pytest.mark.parametrize("next_document", ["new", "open"])
def test_document_switch_resets_picker_search_and_discards_missing_resource_options(
        editor, battle_config, next_document):
    battle_config["team"]["LEADER"].update(name="unavailable_card", id=99, AR="unavailable_ar")
    source = load_editor_data(editor, battle_config)
    catalog_keys = [option.key for option in editor.catalog.characters]
    for button, missing_key in (
        (editor.rows[0].character_combo, ("unavailable_card", 99, None)),
        (editor.rows[0].ar_combo, "unavailable_ar"),
    ):
        editor._prepare_picker(button)
        assert missing_key in [option.key for option in button.picker.options]
        button.picker.search.setText("unavailable")
        assert "[索引缺失]" in button.accessibleName()
        assert "[索引缺失]" in button.picker.choices.item(0).text()
    editor.config_search.setText("team")
    assert editor.save_file(source)
    assert json.loads(source.read_text(encoding="utf-8")) == battle_config
    if next_document == "new":
        assert editor.new_document()
        expected = {"team": {}}
    else:
        expected = ordered_config()
        other = write_config(editor.data_dir / "team-other.json", expected)
        editor._refresh_config_files()
        index = editor.config_combo.findData(other)
        assert index >= 0
        editor._config_selected(index)
        assert editor.document.source_path == other
    for button in (editor.rows[0].character_combo, editor.rows[0].ar_combo):
        assert button.picker.search.text() == ""
        editor._prepare_picker(button)
        assert not any("unavailable" in str(option.key) for option in button.picker.options)
    assert editor.config_search.text() == "team"
    assert [option.key for option in editor.catalog.characters] == catalog_keys
    assert editor.document.to_dict() == expected


def test_support_replacement_confirmation_runs_before_any_mutation(
        editor, battle_config, monkeypatch):
    load_editor_data(editor, battle_config)
    before = deepcopy(editor.document.to_dict())
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_support_replacement", confirm)
    option = editor.catalog.find_character("moritaka", 3)
    editor._character_changed(4, option)
    assert editor.document.to_dict() == before and not editor._dirty
    assert confirm.call_args.args[0] == {"Level": 70}
    confirm.return_value = True
    editor._character_changed(4, option)
    assert editor.document.get_slot(4) == {"name": "moritaka", "id": 3, "AR": "ar_moritaka_horkeukamui"}
    assert editor._dirty


def test_initial_support_conversion_can_be_cancelled_and_restores_dropdown(
        editor, monkeypatch):
    data = ordered_config(count=3, support=None)
    load_editor_data(editor, data)
    before = deepcopy(editor.document.to_dict())
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_support_replacement", confirm)
    index = editor.support_combo.findData(2)
    editor.support_combo.setCurrentIndex(index)
    assert editor.document.to_dict() == before and not editor._dirty
    assert editor.support_combo.currentData() is None
    assert confirm.call_args.args[0] == {"future": {"original_slot": 2}}
    confirm.return_value = True
    editor.support_combo.setCurrentIndex(index)
    assert editor.document.support_slot == 2 and editor._dirty
    assert editor.document.get_slot(2) == {"name": "member_2", "id": 2}
    assert not editor.rows[0].down_button.isEnabled()
    assert not editor.rows[1].up_button.isEnabled()
    assert editor.rows[1].ar_combo.isEnabled()


def test_reorder_and_remove_buttons_follow_member_identity(editor, monkeypatch):
    load_editor_data(editor, ordered_config(support=2))
    before = deepcopy(editor.document.to_dict())
    monkeypatch.setattr(editor, "_choose_new_leader", lambda: None)
    assert not editor._remove_character(1)
    assert editor.document.to_dict() == before and not editor._dirty
    monkeypatch.setattr(editor, "_choose_new_leader", lambda: 4)
    editor.rows[0].remove_button.click()
    assert members(editor.document) == ["member_4", "member_2", "member_3", "member_5", "member_6"]
    assert editor.document.support_slot == 2
    editor.rows[1].down_button.click()
    assert members(editor.document) == ["member_4", "member_3", "member_2", "member_5", "member_6"]
    assert editor.document.support_slot == 3


@pytest.mark.parametrize("operation", ["open", "select", "new", "close"])
def test_cancel_discard_preserves_document_source_and_dirty_state(
        editor, battle_config, monkeypatch, operation):
    source = load_editor_data(editor, battle_config)
    other = write_config(editor.data_dir / "other.json", ordered_config())
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    editor.config_search.setText("json")
    editor.rows[0].character_combo.picker.search.setText("moritaka")
    current, before = editor.document, deepcopy(editor.document.to_dict())
    monkeypatch.setattr(editor, "_confirm_discard", lambda: False)
    if operation == "open":
        assert not editor.load_file(other)
    elif operation == "select":
        editor._config_selected(editor.config_combo.findData(other))
    elif operation == "new":
        assert not editor.new_document()
    else:
        event = QCloseEvent()
        editor.closeEvent(event)
        assert not event.isAccepted()
    assert editor.document is current and editor.document.to_dict() == before
    assert editor.document.source_path == source and editor._dirty
    assert editor.config_search.text() == "json"
    assert editor.rows[0].character_combo.picker.search.text() == "moritaka"


def test_cancel_scripted_open_or_save_preserves_current_document_and_file(
        editor, battle_config, monkeypatch):
    source = load_editor_data(editor, ordered_config(), "current.json")
    scripted = write_config(editor.data_dir / "scripted.json", battle_config)
    current = editor.document
    before = deepcopy(current.to_dict())
    confirm = Mock(return_value=False)
    monkeypatch.setattr(editor, "_confirm_scripted", confirm)
    assert not editor.load_file(scripted)
    assert editor.document is current and editor.document.to_dict() == before
    assert editor.document.source_path == source and not editor._dirty
    assert confirm.call_args.args[0] == "open"
    assert confirm.call_args.args[1].to_dict() == battle_config
    confirm.return_value = True
    assert editor.load_file(scripted)
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    pending = deepcopy(editor.document.to_dict())
    original = scripted.read_bytes()
    confirm.return_value = False
    assert not editor.save_file(scripted)
    assert editor.document.to_dict() == pending and editor._dirty
    assert scripted.read_bytes() == original
    assert confirm.call_args.args[0] == "save"
    confirm.return_value = True
    assert editor.save_file(scripted)
    assert json.loads(scripted.read_text(encoding="utf-8")) == pending
    assert not editor._dirty


def test_invalid_open_leaves_current_document_and_never_prompts_discard(
        editor, battle_config, editor_module, monkeypatch):
    source = load_editor_data(editor, battle_config)
    current = editor.document
    invalid = write_config(editor.data_dir / "invalid.json", {"team": {"LEADER": None}})
    editor.config_search.setText("json")
    editor.rows[0].character_combo.picker.search.setText("moritaka")
    confirm = Mock(return_value=True)
    monkeypatch.setattr(editor, "_confirm_discard", confirm)
    with pytest.raises(editor_module.ValidationError):
        editor.load_file(invalid)
    editor._config_selected(editor.config_combo.findData(invalid))
    assert editor.document is current and editor.document.source_path == source
    assert editor.config_search.text() == "json"
    assert editor.rows[0].character_combo.picker.search.text() == "moritaka"
    confirm.assert_not_called()


def test_overly_nested_json_open_keeps_the_current_draft_and_reports_the_error(
        editor, battle_config, editor_module, monkeypatch):
    source = load_editor_data(editor, battle_config)
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    current = editor.document
    pending = deepcopy(current.to_dict())
    original = source.read_bytes()
    depth = sys.getrecursionlimit() + 100
    invalid = editor.data_dir / "nested.json"
    invalid.write_text('{"team": {}, "fight": ' + '[' * depth + '0'
                       + ']' * depth + '}', encoding="utf-8")
    editor.config_search.setText("json")
    editor.rows[0].character_combo.picker.search.setText("moritaka")
    confirm = Mock(return_value=True)
    monkeypatch.setattr(editor, "_confirm_discard", confirm)
    with pytest.raises(editor_module.ValidationError, match="无法读取配置文件"):
        editor.load_file(invalid)
    index = editor.config_combo.findData(invalid)
    assert index >= 0
    editor._config_selected(index)
    editor._show_error.assert_called_once()
    assert editor._show_error.call_args.args[0] == "无法打开配置"
    assert "无法读取配置文件" in editor._show_error.call_args.args[1]
    assert editor.document is current and current.source_path == source
    assert current.to_dict() == pending and editor._dirty
    assert source.read_bytes() == original
    assert editor.config_search.text() == "json"
    assert editor.rows[0].character_combo.picker.search.text() == "moritaka"
    confirm.assert_not_called()


def test_widget_rejects_symlink_save_before_resolving_away_the_link(
        editor, battle_config, editor_module):
    load_editor_data(editor, battle_config)
    actual = editor.data_dir / "actual"
    actual.mkdir()
    linked = editor.data_dir / "linked"
    make_symlink_or_skip(linked, actual, directory=True)
    with pytest.raises(editor_module.ValidationError):
        editor.save_file(linked / "forbidden.json")
    assert not (actual / "forbidden.json").exists()


class ConfigBus(QObject):
    config_changed = Signal()


def bundle_context(bundle):
    state = {"bundle": bundle}
    bus = ConfigBus()
    service = SimpleNamespace(
        get_current_config=lambda: "selected",
        get_bundle_info_for_config=lambda _: (
            {"path": str(state["bundle"])} if state["bundle"] is not None else None
        ),
    )
    return SimpleNamespace(signal_bus=bus, service_coordinator=SimpleNamespace(
        config_service=service, signal_bus=bus,
    )), state, bus


@pytest.fixture
def context_editor(editor_module, qt_app, resources, tmp_path, monkeypatch):
    bundles = [tmp_path / "first", tmp_path / "second"]
    for bundle in bundles:
        shutil.copytree(resources, bundle / "resource")
    context, state, bus = bundle_context(bundles[0])
    widget = editor_module.ConfigEditorWidget(context=context)
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    monkeypatch.setattr(widget, "_confirm_scripted", lambda *args, **kwargs: True)
    monkeypatch.setattr(widget, "_show_error", Mock())
    widget._ensure_initialized()
    yield widget, state, bus, bundles
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    widget.dispose()
    widget.close()
    widget.deleteLater()
    qt_app.processEvents()


@pytest.mark.parametrize("cancel_at", ["file-picker", "invalid-file", "script-warning"])
def test_cancelled_cross_bundle_open_keeps_old_scope_and_dirty_document(
        context_editor, editor_module, battle_config, monkeypatch, cancel_at):
    widget, state, bus, bundles = context_editor
    source = load_editor_data(widget, ordered_config())
    widget._ar_changed(1, widget.catalog.find_ar("ar_shino_moritaka"))
    current, pending, old_dir = widget.document, deepcopy(widget.document.to_dict()), widget.data_dir
    state["bundle"] = bundles[1]
    bus.config_changed.emit()
    if cancel_at == "file-picker":
        monkeypatch.setattr(editor_module.QFileDialog, "getOpenFileName", Mock(return_value=("", "")))
        assert not widget._open_clicked()
    elif cancel_at == "invalid-file":
        candidate = write_config(bundles[1] / "data/auto_combat/invalid.json",
                                 {"team": {"LEADER": None}})
        with pytest.raises(editor_module.ValidationError):
            widget.load_file(candidate)
    else:
        candidate = write_config(bundles[1] / "data/auto_combat/scripted.json", battle_config)
        monkeypatch.setattr(widget, "_confirm_scripted", lambda *args, **kwargs: False)
        assert not widget.load_file(candidate)
    assert widget.document is current and widget.document.to_dict() == pending
    assert widget.document.source_path == source and widget._dirty
    assert widget.data_dir == old_dir and widget.catalog.root == bundles[0]
    assert not widget.team_card.isEnabled()


def test_switching_bundle_during_script_save_confirmation_cannot_write(
        context_editor, editor_module, battle_config, monkeypatch):
    widget, state, bus, bundles = context_editor
    source = load_editor_data(widget, battle_config)
    widget._ar_changed(1, widget.catalog.find_ar("ar_moritaka_horkeukamui"))
    current, pending, original = widget.document, deepcopy(widget.document.to_dict()), source.read_bytes()

    def switch_while_confirming(*args, **kwargs):
        state["bundle"] = bundles[1]
        bus.config_changed.emit()
        return True

    monkeypatch.setattr(widget, "_confirm_scripted", switch_while_confirming)
    with pytest.raises(editor_module.ValidationError):
        widget.save_file(source)
    assert widget.document is current and widget.document.to_dict() == pending
    assert source.read_bytes() == original and widget.document.source_path == source
    assert widget._dirty and not (bundles[1] / "data/auto_combat").exists()


def test_switching_bundle_closes_guild_picker_and_disables_inline_filters(context_editor, battle_config):
    widget, state, bus, bundles = context_editor
    source = load_editor_data(widget, battle_config)
    panel = widget.support_filters
    QTest.keyClicks(panel.inputs["ATK"], "5")
    before, original = widget.document.to_dict(), source.read_bytes()
    widget.guild_picker.click()
    assert widget.guild_picker.popup.isVisible()
    state["bundle"] = bundles[1]
    bus.config_changed.emit()
    assert not widget.guild_picker.popup.isVisible() and not panel.isEnabled()
    panel.inputs["ATK"].setText("51")
    assert widget.document.to_dict() == before and source.read_bytes() == original
    state["bundle"] = bundles[0]
    bus.config_changed.emit()
    assert panel.isEnabled() and panel.inputs["ATK"].text() == "5"


def test_switching_bundle_during_formation_edit_rejects_stale_result(
        context_editor, editor_module, battle_config, monkeypatch):
    widget, state, bus, bundles = context_editor
    source = load_editor_data(widget, battle_config)
    widget._ar_changed(1, widget.catalog.find_ar("ar_moritaka_horkeukamui"))
    before = widget.document.to_dict()
    original = source.read_bytes()

    def switch_while_editing(dialog):
        dialog.board.positions[1], dialog.board.positions[2] = dialog.board.positions[2], dialog.board.positions[1]
        state["bundle"] = bundles[1]
        bus.config_changed.emit()
        return 1

    monkeypatch.setattr(editor_module._FormationDialog, "exec", switch_while_editing)
    widget.combat_card.edit_formation.click()
    assert widget.document.to_dict() == before and source.read_bytes() == original
    assert widget._dirty and not widget.combat_card.isEnabled()
    assert "已取消本次操作" in widget.status_label.text()


@pytest.mark.parametrize("highlighted_row", [0, 1])
def test_picker_search_enter_selects_first_or_highlighted_result(editor, highlighted_row):
    load_editor_data(editor, ordered_config())
    button = editor.rows[0].character_combo
    editor._prepare_picker(button)
    picker = button.picker
    picker.search.setText("moritaka")
    assert picker.choices.count() == 2 and picker.choices.currentRow() == 0
    expected = picker.choices.item(highlighted_row).data(Qt.UserRole)
    if highlighted_row:
        picker.choices.setCurrentRow(highlighted_row)
    picker.search.returnPressed.emit()
    assert editor.document.get_slot(1)["name"] == expected.name
    assert editor.document.get_slot(1)["id"] == expected.variant_id
    assert editor._dirty


@pytest.mark.parametrize("key", [Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, None],
                         ids=["space", "return", "enter", "mouse"])
def test_picker_opens_with_panel_fully_visible_and_search_focused(editor, qt_app, key):
    editor.show()
    qt_app.processEvents()
    button = editor.rows[0].character_combo
    button.setFocus()
    if key is None:
        QTest.mouseClick(button, Qt.LeftButton)
    else:
        QTest.keyClick(button, key)
    qt_app.processEvents()
    popup = button.picker.menu
    assert popup.isVisible() and button.picker.search.hasFocus()
    assert popup.rect().contains(popup.view.geometry())
    assert popup.view.geometry().left() == popup.width() - popup.view.geometry().right() - 1
    QTest.keyClick(button.picker.search, Qt.Key_Escape)
    assert not popup.isVisible()


@pytest.mark.parametrize("choice", ["save", "discard", "save-as"])
def test_reopen_current_file_uses_result_of_unsaved_prompt(
        editor, editor_module, battle_config, monkeypatch, choice):
    source = load_editor_data(editor, battle_config)
    if choice == "save-as":
        assert editor.new_document()
        editor.document = editor_module.ConfigDocument(ordered_config())
        monkeypatch.setattr(editor_module.QFileDialog, "getSaveFileName", lambda *args: (str(source), ""))
    editor._ar_changed(1, editor.catalog.find_ar("ar_moritaka_horkeukamui"))
    edited = editor.document.to_dict()
    assert edited != battle_config
    monkeypatch.setattr(editor, "_confirm_discard",
                        editor_module.ConfigEditorWidget._confirm_discard.__get__(editor))
    original_exec = fluent.MessageBoxBase.exec

    def choose(dialog):
        button = dialog.yesButton if choice != "discard" else next(
            b for b in dialog.findChildren(fluent.PushButton) if b.text() == "放弃修改")
        QTimer.singleShot(0, button.click)
        return original_exec(dialog)

    monkeypatch.setattr(fluent.MessageBoxBase, "exec", choose)
    editor._config_selected(editor.config_combo.findData(source))
    expected = battle_config if choice == "discard" else edited
    assert not editor._dirty and editor.document.to_dict() == expected
    assert editor._save_clicked()
    assert json.loads(source.read_text(encoding="utf-8")) == expected


@pytest.mark.parametrize("new_name", ["team.one", "team.one.json"])
def test_open_duplicate_and_rename_to_resolve_collision(editor, battle_config, monkeypatch, new_name):
    first = write_config(editor.data_dir / "a/team.json", battle_config)
    second = write_config(editor.data_dir / "b/team.json", ordered_config())
    editor._refresh_config_files()
    editor._config_selected(editor.config_combo.findData(first))
    assert editor.document.source_path == first
    with pytest.raises(ValueError, match="同名"):
        editor.save_file(first)

    def rename_dialog(dialog):
        field = dialog.findChild(fluent.LineEdit)
        assert dialog.widget.minimumWidth() >= 400
        assert field.selectedText() == field.text() == "team"
        field.setText(new_name)
        return True

    monkeypatch.setattr(fluent.MessageBoxBase, "exec", rename_dialog)
    assert editor._rename_clicked()
    assert editor.document.source_path == first.with_name("team.one.json")
    assert not first.exists() and editor._save_clicked()
    assert json.loads(second.read_text(encoding="utf-8")) == ordered_config()


def test_source_bundle_uses_agent_data_directory_and_assets_images(
        editor_module, qt_app, resources, tmp_path, battle_config):
    project = tmp_path / "MAH"
    assets = project / "assets"
    shutil.copytree(resources / "index", assets / "index")
    shutil.copytree(resources / "base", assets / "resource/base")
    portrait = assets / "resource/base/image/character/mob/wood/default.png"
    nested = portrait.parent / "01/default"
    nested.mkdir(parents=True)
    portrait.rename(nested / portrait.name)
    (project / "agent").mkdir()
    (project / "agent/main.py").touch()
    interface = assets / "interface.json"
    write_config(interface, {"agent": {"child_args": ["../agent/main.py"]}})
    context, _, _ = bundle_context(assets)
    widget = editor_module.ConfigEditorWidget(context=context)
    try:
        directory = project / "data/auto_combat"
        source = write_config(directory / "team.json", battle_config)
        widget._ensure_initialized()
        assert widget.data_dir == directory and widget.config_combo.findData(source) >= 0
        assert len(widget.catalog.characters) == 4 and len(widget.catalog.ars) == 2
        assert all(option.image_path.is_file() for option in [*widget.catalog.characters, *widget.catalog.ars])
        assert not (assets / "data").exists()
        write_config(interface, {"agent": {"child_args": ["agent/main.py"]}})
        assert editor_module.default_config_dir(context) == assets / "data/auto_combat"
    finally:
        widget.dispose()
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


def test_host_widget_defers_catalog_loading_and_uses_selected_bundle_for_both_paths(
        editor_module, qt_app, resources, tmp_path, monkeypatch):
    bundle = tmp_path / "selected bundle"
    shutil.copytree(resources, bundle / "resource")
    context, state, bus = bundle_context(bundle)
    load_catalog = Mock(wraps=editor_module.ResourceCatalog.from_root)
    monkeypatch.setattr(editor_module.ResourceCatalog, "from_root", load_catalog)
    widget = editor_module.ConfigEditorWidget(context=context, resource_root=tmp_path / "unrelated")
    try:
        load_catalog.assert_not_called()
        assert widget.catalog is None
        assert widget.data_dir == bundle / "data/auto_combat"
        widget._ensure_initialized()
        widget._ensure_initialized()
        load_catalog.assert_called_once_with(bundle, translate=widget._t)
        assert widget.catalog.root == bundle
        assert widget.catalog.find_character("moritaka", 3) is not None
    finally:
        widget.dispose()
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


def test_unavailable_host_bundle_does_not_guess_resources_from_working_directory(
        editor_module, qt_app, resources, monkeypatch):
    context, state, bus = bundle_context(None)
    monkeypatch.chdir(resources)
    assert editor_module.default_config_dir(context) is None
    widget = editor_module.ConfigEditorWidget(context=context, resource_root=resources)
    try:
        widget._ensure_initialized()
        assert widget.catalog is None and widget.data_dir is None
        assert not widget.team_card.isEnabled()
    finally:
        widget.dispose()
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


def test_bundle_switch_preserves_dirty_draft_blocks_writes_and_can_resume_old_scope(
        editor_module, qt_app, resources, tmp_path, monkeypatch):
    bundles = [tmp_path / "first", tmp_path / "second"]
    for bundle in bundles:
        shutil.copytree(resources, bundle / "resource")
    context, state, bus = bundle_context(bundles[0])
    widget = editor_module.ConfigEditorWidget(context=context)
    monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
    try:
        widget._ensure_initialized()
        widget._character_changed(1, widget.catalog.find_character("moritaka", 3))
        current, pending = widget.document, deepcopy(widget.document.to_dict())
        old_dir = widget.data_dir
        state["bundle"] = bundles[1]
        bus.config_changed.emit()
        assert widget.document is current and widget.document.to_dict() == pending
        assert widget._dirty and widget.data_dir == old_dir
        assert not widget.team_card.isEnabled()
        with pytest.raises(editor_module.ValidationError):
            widget.save_file(bundles[1] / "data/auto_combat/wrong.json")
        state["bundle"] = bundles[0]
        bus.config_changed.emit()
        assert widget.team_card.isEnabled() and widget.document is current
        state["bundle"] = bundles[1]
        bus.config_changed.emit()
        assert widget.new_document()
        assert widget.data_dir == bundles[1] / "data/auto_combat"
        assert widget.catalog.root == bundles[1]
        assert widget.document.to_dict() == {"team": {}} and not widget._dirty
        widget.dispose()
        state["bundle"] = bundles[0]
        bus.config_changed.emit()
        assert widget.data_dir == bundles[1] / "data/auto_combat"
    finally:
        widget.dispose()
        widget.close()
        widget.deleteLater()
        qt_app.processEvents()


class TwoPhaseHost(QWidget):
    """Model the real host's close flags without any actual cleanup workers."""

    def __init__(self):
        super().__init__()
        self._shutdown_cleanup_started = False
        self._shutdown_cleanup_completed = False
        self.close_attempts = 0

    def closeEvent(self, event):
        self.close_attempts += 1
        if not self._shutdown_cleanup_completed:
            self._shutdown_cleanup_started = True
            event.ignore()
        else:
            event.accept()


def test_two_phase_host_close_prompts_once_and_reprompts_after_cleanup_failure(
        editor_module, qt_app, resources, tmp_path, monkeypatch):
    host = TwoPhaseHost()
    widget = editor_module.ConfigEditorWidget(host, resource_root=resources, data_dir=tmp_path)
    confirm = Mock(return_value=True)
    monkeypatch.setattr(widget, "_confirm_discard", confirm)
    try:
        host.show()
        widget.show()
        qt_app.processEvents()
        widget._ensure_initialized()
        widget._character_changed(1, widget.catalog.find_character("moritaka", 3))
        assert widget._dirty
        QApplication.sendEvent(host, QCloseEvent())
        confirm.assert_called_once()
        assert host.close_attempts == 1 and widget._dirty
        # A failed cleanup restores the flags and allows a second user attempt.
        host._shutdown_cleanup_started = False
        confirm.return_value = False
        QApplication.sendEvent(host, QCloseEvent())
        assert confirm.call_count == 2 and host.close_attempts == 1 and widget._dirty
        confirm.return_value = True
        QApplication.sendEvent(host, QCloseEvent())
        assert confirm.call_count == 3 and host.close_attempts == 2
        # Duplicate Close while cleaning, and final Close after success, bypass
        # the prompt while preserving the dirty draft until the host is gone.
        QApplication.sendEvent(host, QCloseEvent())
        host._shutdown_cleanup_completed = True
        QApplication.sendEvent(host, QCloseEvent())
        assert confirm.call_count == 3 and host.close_attempts == 4
    finally:
        widget.dispose()
        monkeypatch.setattr(widget, "_confirm_discard", lambda: True)
        widget.close()
        host.close()
        host.deleteLater()
        qt_app.processEvents()
