from copy import deepcopy
from types import SimpleNamespace

import pytest

from tests.option_extension_support import memory_crypto
from tests.task_catalog_support import task_service, interface_fixture, MemoryRepository, signals
from app.common.constants import _CONTROLLER_, _RESOURCE_, POST_ACTION
from app.core.Item import TaskItem
from app.core.service.Config_Service import ConfigService
from app.core.core import ServiceCoordinator
from app.core.utils.option_secret import decrypt_option_tree


def ordinary(service):
    return [task for task in service.current_tasks if not task.is_base_task()]


def test_same_name_preset_consumes_rows_and_appends_in_declared_order(memory_crypto):
    service = task_service()
    assert service.init_new_config()
    definitions = service._interface_tasks_by_name()
    first = service.current_tasks[2]
    first.task_option = {"target": [
        {"value": "a", "secret": {"value": {"password": "inactive", "user": "old-a"}}},
        {"value": "b", "secret": {"value": {"password": "kept", "user": "old-b"}}},
    ], "_binding_active": {"target": "b"}, "check": {"value": ["x"]}}
    second = service._new_interface_task(definitions["Work"])
    config = service.config_service.get_config("c_test")
    config.tasks[2] = first
    config.tasks.insert(3, second)
    service.config_service.stored = deepcopy(config)
    service.config_service.saved.clear()
    preset = {"task": [
        {"name": "Work", "option": {"secret": {"password": "forbidden", "user": "first"}}},
        {"name": "Work", "enabled": False, "option": {"secret": {"user": "second"}}},
        {"name": "Extra"}, {"name": "Work", "option": {"secret": {"user": "third"}}},
        {"name": "Extra", "enabled": False},
    ]}
    assert service.apply_preset(preset)
    assert len(service.config_service.saved) == 1
    rows = ordinary(service)
    assert [row.name for row in rows] == ["Work", "Work", "Other", "Extra", "Special", "Work", "Extra"]
    assert rows[0].item_id == first.item_id and rows[1].item_id == second.item_id
    plain = decrypt_option_tree(rows[0].task_option, service.interface["option"])
    assert plain["target"][0]["secret"]["value"] == {"password": "inactive", "user": "old-a"}
    assert plain["target"][1]["secret"]["value"] == {"password": "kept", "user": "first"}
    assert rows[0].task_option["target"][1]["secret"]["value"]["password"] != "kept"
    assert rows[1].is_checked is False and rows[2].is_checked is False
    assert rows[4].is_special and rows[4].is_checked
    assert rows[-1].is_checked is False


def test_preset_initialization_keeps_bases_and_known_names_but_discovers_future_tasks(memory_crypto):
    service = task_service()
    preset = {"task": [
        {"name": "Work", "option": {"secret": {"password": "forbidden", "user": "one"}, "check": ["x", "y"]}},
        {"name": "Work", "enabled": False}, {"name": "Special", "enabled": False},
        {"name": "Missing"}, {"name": []},
    ]}
    assert service.init_config_from_preset(preset)
    assert len(service.config_service.saved) == 1
    assert [task.item_id for task in service.current_tasks if task.is_base_task()] == [_CONTROLLER_, _RESOURCE_, POST_ACTION]
    assert [task.name for task in ordinary(service)] == ["Work", "Work", "Special"]
    first = ordinary(service)[0]
    assert first.task_option["secret"]["value"]["password"] == ""
    assert first.task_option["check"]["value"] == ["x"]
    assert ordinary(service)[2].item_id.startswith("s_")
    assert set(service.know_task) == {"Work", "Other", "Extra", "Special"}
    service.on_config_changed("c_test")
    assert [task.name for task in ordinary(service)] == ["Work", "Work", "Special"]
    service.interface["task"].append({"name": "Future"})
    service._check_know_task()
    assert [task.name for task in ordinary(service)] == ["Work", "Work", "Special", "Future"]


@pytest.mark.parametrize("index", [-2, 0, 3])
def test_batch_insert_preserves_order_base_positions_encryption_and_defaults(memory_crypto, index):
    service = task_service()
    incoming = [TaskItem("Work", f"t_new{i}", True,
                        {"secret": {"value": {"password": f"secret-{i}", "user": "guest"}}}) for i in range(2)]
    before = deepcopy(incoming)
    inserted = service.insert_tasks(incoming, index)
    assert [task.item_id for task in service.current_tasks] == [_CONTROLLER_, _RESOURCE_, "t_new0", "t_new1", POST_ACTION]
    assert [task.item_id for task in inserted] == ["t_new0", "t_new1"]
    assert len(service.config_service.saved) == 1
    assert incoming == before
    assert "secret-0" not in repr(inserted[0].task_option)
    assert service.insert_tasks([incoming[0]]) == []
    assert service.insert_tasks([service.current_tasks[0]]) == []
    assert len(service.config_service.saved) == 1


def test_batch_delete_ignores_base_ids_and_save_failure_returns_no_changes(memory_crypto):
    service = task_service()
    service.insert_tasks([TaskItem("Other", "t_one", True, {}), TaskItem("Other", "t_two", True, {})])
    service.config_service.saved.clear()
    before = deepcopy(service.current_tasks)
    service.config_service.fail_save = True
    assert service.delete_tasks(["t_two", _RESOURCE_, "unknown"]) == []
    assert service.current_tasks == before
    assert service.insert_tasks([TaskItem("Other", "t_fail", True, {})]) == []
    service.config_service.fail_save = False
    assert service.delete_tasks(["t_two", _RESOURCE_, "t_one", "t_two", "unknown"]) == ["t_one", "t_two"]
    assert len(service.config_service.saved) == 1
    assert [task.item_id for task in service.current_tasks] == [_CONTROLLER_, _RESOURCE_, POST_ACTION]


def test_first_bootstrap_distinguishes_same_name_presets_and_runs_once(memory_crypto):
    interface = interface_fixture()
    interface["preset"] = [
        {"name": "default", "task": []},
        {"name": "same", "label": "Plan", "task": [{"name": "Work"}]},
        {"name": "same", "label": "Plan", "task": [{"name": "Other"}, {"name": "Other"}]},
    ]
    repo = MemoryRepository(interface)
    bus, _ = signals()
    configs = ConfigService(repo, bus)
    assert repo.main["config_list"] == [] and repo.main["curr_config_id"] == ""
    assert repo.configs == {} and repo.saves == []
    service = task_service(interface, configs)
    holder = SimpleNamespace(config_service=configs, task_service=service)
    ServiceCoordinator._initialize_bootstrap_presets(holder)
    ids = repo.main["config_list"]
    assert len(ids) == 2
    assert [repo.configs[config_id]["name"] for config_id in ids] == ["Plan", "Plan (2)"]
    assert [[task["name"] for task in repo.configs[config_id]["tasks"]
             if task["item_id"].startswith(("t_", "s_"))] for config_id in ids] == [["Work"], ["Other", "Other"]]
    assert configs.current_config_id == ids[0]
    saves = len(repo.saves)
    ServiceCoordinator._initialize_bootstrap_presets(holder)
    assert len(repo.saves) == saves
    reloaded = ConfigService(repo, bus)
    assert reloaded.get_bootstrap_presets() == []
    assert repo.main["config_list"] == ids
