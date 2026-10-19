from copy import deepcopy
import json
from types import SimpleNamespace

from app.core.utils.task_catalog import grouped_task_catalog, read_bundle_presets, usable_presets
from app.core.service.interface_manager import InterfaceManager


def test_group_order_membership_and_duplicate_labels_use_names():
    interface = {"group": [{"name": "two", "label": "Group"}, {"name": "one"}],
                 "task": [{"name": "a", "label": "Same", "group": ["one", "two", "one"]},
                          {"name": "b", "label": "Same", "group": "inferred"},
                          {"name": "c"}]}
    before = deepcopy(interface)
    groups = grouped_task_catalog(interface, ["a", "b", "c", "legacy"])
    assert [group["name"] for group, _ in groups] == ["two", "one", "inferred", "__default_group__"]
    assert [[task["name"] for task in tasks] for _, tasks in groups] == [["a"], ["a"], ["b"], ["c", "legacy"]]
    groups[0][1][0]["label"] = "edited"
    assert interface == before


def test_group_import_retains_primary_definition_and_existing_option_model(tmp_path):
    imported = {"group": [{"name": "one", "label": "Imported"}, {"name": "two"}, {"name": "two"}],
                "task": [{"name": "Imported", "group": "two"}],
                "option": {"field": {"binding": ["target"], "children": {}, "shows": ["doc"]}},
                "preset": [{"name": "p", "task": []}], "setting": [{"name": "excluded"}]}
    (tmp_path / "part.json").write_text(json.dumps(imported), encoding="utf-8")
    holder = SimpleNamespace(_interface_dir=tmp_path,
        _original_interface={"import": ["part.json"], "group": [{"name": "one", "label": "Primary"}]})
    holder._deep_merge_option = InterfaceManager._deep_merge_option.__get__(holder)
    InterfaceManager._resolve_imports(holder)
    result = holder._original_interface
    assert result["group"] == [{"name": "one", "label": "Primary"}, {"name": "two"}]
    assert result["option"]["field"] == imported["option"]["field"]
    assert result["preset"] == imported["preset"]
    assert "setting" not in result
    assert "import" not in result


def test_other_bundle_preset_catalog_reads_relative_imports_and_preserves_duplicates(tmp_path):
    part = {"preset": [{"name": "same", "label": "Second", "task": [{"name": "b"}]}]}
    (tmp_path / "part.json").write_text(json.dumps(part), encoding="utf-8")
    path = tmp_path / "interface.json"
    interface = {"import": ["missing.json", "part.json"], "preset": [None, {"name": "bad"},
        {"name": "same", "label": "First", "task": [{"name": "a"}]}]}
    path.write_text(json.dumps(interface), encoding="utf-8")
    assert [preset["label"] for preset in read_bundle_presets(path)] == ["First", "Second"]
    assert usable_presets({"preset": [{"name": "default", "task": []}]}) == []
