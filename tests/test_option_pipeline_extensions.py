from copy import deepcopy
from types import SimpleNamespace

import pytest

from tests.option_extension_support import memory_crypto, SECRET_OPTION, HOTKEY_OPTION
from app.common.constants import _CONTROLLER_, _RESOURCE_
from app.core.service.Task_Service import TaskService
from app.core.utils.pipeline_helper import get_pipeline_override_from_task_option
from app.core.utils.option_secret import encrypt_option_tree


@pytest.mark.parametrize("controller,primary,modifier", [("Adb", 29, 113), ("Win32", 65, 17)])
def test_hotkey_mapping_in_binding_and_children(controller, primary, modifier):
    interface = {"option": {"hotkey": HOTKEY_OPTION, "target": {"type": "input", "inputs": []},
                            "parent": {"type": "select", "cases": [{"name": "on", "option": ["hotkey"]}]}}}
    bound = {"target": [
        {"value": {"name": "one"}, "hotkey": {"value": {"key": "Ctrl+B"}}},
        {"value": {"name": "two"}, "hotkey": {"value": {"key": "Ctrl+A"}}},
    ], "_binding_active": {"target": {"name": "two"}}}
    expected = {"Press": {"key": primary, "primary": primary, "mod1": modifier, "mod2": 0}}
    assert get_pipeline_override_from_task_option(interface, bound, controller_type=controller) == expected
    children = {"parent": {"value": "on", "children": {"hotkey": {"value": {"key": "Ctrl+A"}, "hidden": True}}}}
    assert get_pipeline_override_from_task_option(interface, children, controller_type=controller) == expected
    assert get_pipeline_override_from_task_option(interface, {"resource_options": bound}, _RESOURCE_, controller) == expected


def test_pipeline_decrypts_only_at_evaluation_and_no_conversion_secret_log(memory_crypto, monkeypatch):
    from app.core.utils import pipeline_helper
    schema = deepcopy(SECRET_OPTION)
    schema["inputs"][0]["pipeline_type"] = "int"
    interface = {"option": {"secret": schema}}
    data = encrypt_option_tree({"secret": {"value": {"password": "not-a-number-secret", "user": "guest"}}}, interface["option"])
    messages = []
    monkeypatch.setattr(pipeline_helper.logger, "warning", lambda *args: messages.append(repr(args)))
    result = get_pipeline_override_from_task_option(interface, data)
    assert result["Login"]["text"] == "not-a-number-secret"
    assert "not-a-number-secret" not in repr(messages)
    assert data["secret"]["value"]["password"] != "not-a-number-secret"


def test_checkbox_validation_ignores_inactive_child():
    options = {
        "check": {"type": "checkbox", "min_count": 1, "max_count": 1,
                  "cases": [{"name": "a", "pipeline_override": {"N": {"x": 1}}}, {"name": "b"}]},
        "parent": {"type": "select", "cases": [{"name": "off"}, {"name": "on", "option": ["check"]}]},
    }
    for value in ([], ["a", "b"]):
        with pytest.raises(ValueError, match="min_count/max_count"):
            get_pipeline_override_from_task_option({"option": options}, {"check": {"value": value}})
    data = {"parent": {"value": "off", "children": {"check": {"value": []}}}}
    assert get_pipeline_override_from_task_option({"option": options}, data) == {}
    data["parent"]["value"] = "on"
    with pytest.raises(ValueError):
        get_pipeline_override_from_task_option({"option": options}, data)


def test_defaults_and_presets_keep_password_blank_and_update_active_sources(memory_crypto):
    service = TaskService.__new__(TaskService)
    options = {"secret": SECRET_OPTION, "hotkey": HOTKEY_OPTION,
               "check": {"type": "checkbox", "min_count": 1, "max_count": 1,
                         "default_case": ["a", "b"], "cases": [{"name": "a"}, {"name": "b"}]}}
    service.interface = {"option": options}
    generated = service.gen_single_task_default_option({"name": "Task", "option": list(options)})
    assert generated["secret"]["value"]["password"] == ""
    assert generated["hotkey"]["value"] == {"key": "Ctrl+A"}
    assert generated["check"]["value"] == ["a"]
    task = SimpleNamespace(task_option={"target": [
        {"value": "a", "secret": {"value": {"password": "", "user": "first"}},
         "hotkey": {"value": {"key": "Ctrl+A"}}},
        {"value": "b", "secret": {"value": {"password": "", "user": "second"}},
         "hotkey": {"value": {"key": "Ctrl+A"}}},
    ], "_binding_active": {"target": "b"}})
    service._apply_preset_option(task, {"secret": {"password": "forbidden", "user": "preset"},
                                        "hotkey": {"key": "Alt+B"}}, options)
    first, second = task.task_option["target"]
    assert first["secret"]["value"]["user"] == "first"
    assert second["secret"]["value"] == {"password": "", "user": "preset"}
    assert first["hotkey"]["value"]["key"] == "Ctrl+A"
    assert second["hotkey"]["value"]["key"] == "Alt+B"


def test_task_service_uses_controller_type_for_execution():
    service = TaskService.__new__(TaskService)
    service.interface = {"controller": [{"name": "Phone", "type": "Adb"}],
                         "task": [{"name": "Task", "entry": "Start"}], "option": {"hotkey": HOTKEY_OPTION}}
    task = SimpleNamespace(item_id="task", name="Task", task_option={"hotkey": {"value": {"key": "Ctrl+A"}}})
    controller = SimpleNamespace(task_option={"controller_type": {"value": "Phone"}})
    service.get_task = lambda task_id: controller if task_id == _CONTROLLER_ else task
    assert service.get_task_execution_info("task")["pipeline_override"]["Press"]["key"] == 29


def test_runner_default_pipeline_uses_controller_type_without_runtime():
    from app.core.runner.task_flow import TaskFlowRunner
    holder = SimpleNamespace(task_service=SimpleNamespace(interface={
        "controller": [{"name": "Phone", "type": "Adb"}], "option": {"hotkey": HOTKEY_OPTION}
    }))
    # Only this pure builder is invoked. No runner or MaaFw instance is created.
    TaskFlowRunner._build_default_pipeline_override(
        holder, {"controller_type": "Phone"},
        {"resource_options": {"hotkey": {"value": {"key": "Ctrl+A"}}}},
    )
    assert holder._default_pipeline_override["Press"]["key"] == 29
