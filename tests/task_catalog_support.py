"""In-memory collaborators for T1; no coordinator, runner or installed files."""
from copy import deepcopy
from types import SimpleNamespace

from app.common.constants import _CONTROLLER_, _RESOURCE_, POST_ACTION
from app.core.Item import ConfigItem, TaskItem
from app.core.service.Task_Service import TaskService
from app.core.utils.option_secret import encrypt_option_tree
from tests.option_extension_support import SECRET_OPTION, HOTKEY_OPTION


def interface_fixture():
    return {
        "name": "Bundle", "controller": [{"name": "Desktop", "type": "Win32"}],
        "resource": [{"name": "Main"}],
        "task": [
            {"name": "Work", "label": "Same", "group": ["one", "two"],
             "option": ["target", "hotkey", "secret", "check"]},
            {"name": "Other", "label": "Same"},
            {"name": "Extra"},
            {"name": "Special", "spt": True, "default_check": True},
        ],
        "option": {
            "target": {"type": "select", "cases": [{"name": "a"}, {"name": "b"}]},
            "hotkey": {**deepcopy(HOTKEY_OPTION), "binding": ["target"]},
            "secret": {**deepcopy(SECRET_OPTION), "binding": ["target"]},
            "check": {"type": "checkbox", "min_count": 1, "max_count": 1,
                      "cases": [{"name": "x"}, {"name": "y"}], "default_case": ["x"]},
        },
    }


def base_tasks():
    return [
        TaskItem("Controller", _CONTROLLER_, True, {"controller_type": "Desktop"}),
        TaskItem("Resource", _RESOURCE_, True, {"resource": "Main"}),
        TaskItem("Post-Action", POST_ACTION, True, {}),
    ]


def signals():
    events = []
    emit = lambda *args: events.append(args)
    return SimpleNamespace(tasks_loaded=SimpleNamespace(emit=emit),
                           config_changed=SimpleNamespace(emit=emit)), events


class MemoryConfigService:
    def __init__(self, config):
        self.stored = deepcopy(config)
        self.current_config_id = config.item_id
        self.saved = []
        self.fail_save = False

    def get_config(self, config_id):
        return deepcopy(self.stored) if config_id == self.stored.item_id else None

    def update_config(self, config_id, config):
        if self.fail_save:
            return False
        assert config_id == config.item_id
        self.stored = deepcopy(config)
        self.saved.append(deepcopy(config))
        return True


def task_service(interface=None, config_service=None):
    interface = interface or interface_fixture()
    if config_service is None:
        config_service = MemoryConfigService(ConfigItem("Test", "c_test", base_tasks(), [], "Bundle"))
    service = TaskService.__new__(TaskService)
    service.interface = interface
    service.config_service = config_service
    service.signal_bus, service.events = signals()
    config = config_service.get_config(config_service.current_config_id)
    service.current_tasks = deepcopy(config.tasks)
    service.know_task = list(config.know_task)
    service.default_option = service.gen_default_option()
    return service


class MemoryRepository:
    def __init__(self, interface):
        self.interface = interface
        self.main = {"curr_config_id": "", "config_list": [],
                     "bundle": {"Bundle": {"name": "Bundle", "path": "./"}}}
        self.configs = {}
        self.saves = []

    def load_main_config(self):
        return deepcopy(self.main)

    def save_main_config(self, data):
        self.main = deepcopy(data)
        return True

    def load_config(self, config_id):
        return deepcopy(self.configs[config_id])

    def save_config(self, config_id, data):
        data = deepcopy(data)
        for task in data["tasks"]:
            task["task_option"] = encrypt_option_tree(task["task_option"], self.interface["option"])
        self.configs[config_id] = data
        self.saves.append(config_id)
        return True
