"""First-run preset failures over memory stores; no coordinator/runtime construction."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.common.constants import _CONTROLLER_, _RESOURCE_, POST_ACTION
from app.core.core import ServiceCoordinator
from app.core.service.Config_Service import ConfigService
from tests.option_extension_support import memory_crypto
from tests.task_catalog_support import MemoryRepository, interface_fixture, signals, task_service


BASE_IDS = {_CONTROLLER_, _RESOURCE_, POST_ACTION}
EXPECTED_ROWS = {"Plan": ["Work", "Work"], "Plan (2)": ["Special", "Other", "Other"]}


def bootstrap_interface():
    interface = interface_fixture()
    interface["preset"] = [
        {"name": "same", "label": "Plan", "task": [
            {"name": "Work", "option": {
                "secret": {"password": "must-not-be-imported", "user": "preset-user"},
                "check": ["x", "y"],
            }},
            {"name": "Work", "enabled": False},
        ]},
        {"name": "same", "label": "Plan", "task": [
            {"name": "Special", "enabled": False}, {"name": "Other"}, {"name": "Other"},
        ]},
    ]
    return interface


def assert_complete_config(data):
    rows = [task for task in data["tasks"] if task["item_id"] not in BASE_IDS]
    assert [task["name"] for task in rows] == EXPECTED_ROWS[data["name"]]
    assert [task["item_id"] for task in data["tasks"] if task["item_id"] in BASE_IDS] == [
        _CONTROLLER_, _RESOURCE_, POST_ACTION,
    ]
    assert set(data["know_task"]) == {"Work", "Other", "Extra", "Special"}
    if data["name"] == "Plan":
        assert rows[0]["task_option"]["secret"]["value"] == {
            "password": "", "user": "preset-user",
        }
        assert rows[0]["task_option"]["check"]["value"] == ["x"]
        assert rows[1]["is_checked"] is False
    else:
        assert rows[0]["is_special"] and rows[0]["item_id"].startswith("s_")
        assert rows[0]["is_checked"] is False


class FailOnceRepository(MemoryRepository):
    def __init__(self, stage, failure):
        super().__init__(bootstrap_interface())
        self.stage = stage
        self.failure = failure
        self.failure_pending = True
        self.child_attempts = []
        self.main_attempts = []
        self.before_child_save = None

    def fail_once(self):
        self.failure_pending = False
        if self.failure == "oserror":
            raise OSError("one in-memory write failed")
        return False

    def save_config(self, config_id, data):
        assert self.main["config_list"] == [] and self.main["curr_config_id"] == ""
        assert_complete_config(data)
        if self.before_child_save is not None:
            self.before_child_save()
        self.child_attempts.append(config_id)
        if self.failure_pending and self.stage == "child" and len(self.child_attempts) == 2:
            return self.fail_once()
        return super().save_config(config_id, data)

    def save_main_config(self, data):
        for config_id in data["config_list"]:
            assert_complete_config(self.configs[config_id])
        self.main_attempts.append(deepcopy(data))
        if self.failure_pending and self.stage == "main":
            return self.fail_once()
        return super().save_main_config(data)


def prepare_bootstrap(repo):
    bus, _ = signals()
    configs = ConfigService(repo, bus)
    service = task_service(repo.interface, configs)
    # Exercise the same load/known-task path used by TaskService.__init__.
    service.on_config_changed(configs.current_config_id)

    def all_presets_ready():
        for config_id, _ in configs.get_bootstrap_presets():
            assert_complete_config(configs.get_config(config_id).to_dict())

    repo.before_child_save = all_presets_ready
    return SimpleNamespace(config_service=configs, task_service=service)


def assert_published_once_and_user_edits_survive(repo, holder, expected_ids):
    assert repo.main["config_list"] == expected_ids
    assert len(expected_ids) == len(set(expected_ids)) == 2
    assert repo.main["curr_config_id"] == holder.config_service.current_config_id == expected_ids[0]
    for config_id in expected_ids:
        assert_complete_config(repo.configs[config_id])
    assert holder.config_service.get_bootstrap_presets() == []
    attempts = (list(repo.child_attempts), deepcopy(repo.main_attempts))
    ServiceCoordinator._initialize_bootstrap_presets(holder)
    assert (repo.child_attempts, repo.main_attempts) == attempts

    repo.configs[expected_ids[0]]["name"] = "User edited plan"
    repo.configs[expected_ids[0]]["tasks"][2]["is_checked"] = False
    stored = deepcopy(repo.configs)
    bus, _ = signals()
    reloaded = ConfigService(repo, bus)
    reloaded_service = task_service(repo.interface, reloaded)
    reloaded_holder = SimpleNamespace(config_service=reloaded, task_service=reloaded_service)
    ServiceCoordinator._initialize_bootstrap_presets(reloaded_holder)
    assert reloaded.get_bootstrap_presets() == []
    assert reloaded.current_config_id == expected_ids[0]
    assert reloaded_service.current_tasks[2].is_checked is False
    assert repo.configs == stored and repo.main["config_list"] == expected_ids
    assert (repo.child_attempts, repo.main_attempts) == attempts


@pytest.mark.parametrize("failure", ["false", "oserror"])
@pytest.mark.parametrize("restart", [False, True])
def test_child_write_failure_keeps_presets_unpublished_and_retryable(memory_crypto, failure, restart):
    repo = FailOnceRepository("child", failure)
    holder = prepare_bootstrap(repo)
    ids = [config_id for config_id, _ in holder.config_service.get_bootstrap_presets()]
    assert repo.configs == {} and repo.saves == [] and repo.main_attempts == []
    with pytest.raises(OSError):
        ServiceCoordinator._initialize_bootstrap_presets(holder)
    assert repo.main["config_list"] == [] and repo.main["curr_config_id"] == ""
    assert repo.main_attempts == []
    assert [config_id for config_id, _ in holder.config_service.get_bootstrap_presets()] == ids
    written_before_failure = deepcopy(repo.configs)
    assert list(written_before_failure) == [ids[0]]
    assert_complete_config(written_before_failure[ids[0]])

    if restart:
        holder = prepare_bootstrap(repo)
        ids = [config_id for config_id, _ in holder.config_service.get_bootstrap_presets()]
    ServiceCoordinator._initialize_bootstrap_presets(holder)
    if restart:
        # Completed but unpublished files are not mistaken for published user configs.
        for old_id, data in written_before_failure.items():
            assert old_id not in repo.main["config_list"] and repo.configs[old_id] == data
    else:
        assert set(repo.configs) == set(ids)
    assert len(repo.main_attempts) == 1
    assert_published_once_and_user_edits_survive(repo, holder, ids)


@pytest.mark.parametrize("failure", ["false", "oserror"])
def test_main_publication_failure_retains_pending_complete_configs(memory_crypto, failure):
    repo = FailOnceRepository("main", failure)
    holder = prepare_bootstrap(repo)
    ids = [config_id for config_id, _ in holder.config_service.get_bootstrap_presets()]
    with pytest.raises(OSError):
        ServiceCoordinator._initialize_bootstrap_presets(holder)
    assert repo.main["config_list"] == [] and repo.main["curr_config_id"] == ""
    assert set(repo.configs) == set(ids)
    assert [config_id for config_id, _ in holder.config_service.get_bootstrap_presets()] == ids
    ServiceCoordinator._initialize_bootstrap_presets(holder)
    assert len(repo.main_attempts) == 2
    assert_published_once_and_user_edits_survive(repo, holder, ids)
