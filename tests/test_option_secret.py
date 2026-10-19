from copy import deepcopy

import pytest
from cryptography.fernet import Fernet

from tests.option_extension_support import memory_crypto, SECRET_OPTION
from app.core.utils.option_secret import (
    encrypt_option_tree, decrypt_option_tree, mask_option_tree, PASSWORD_MASK,
)
from app.core.utils.option_binding import get_active_target_entry
from app.core.service.Config_Service import JsonConfigRepository


def test_encrypts_all_hidden_children_and_binding_buckets(memory_crypto):
    schema = {"secret": SECRET_OPTION, "target": {"type": "select"}}
    data = {
        "target": [
            {"value": "a", "secret": {"value": {"password": "first-secret", "user": "one"}}},
            {"value": "b", "secret": {"password": "second-secret", "user": "two"}},
        ],
        "_binding_active": {"target": "b"},
        "parent": {"value": "off", "children": {
            "parent_child_on_secret_0": {"value": {"password": "hidden-secret"}, "hidden": True}
        }},
        "resource_options": {"secret": {"value": {"password": "resource-secret"}}},
        "controller_options": {"secret": {"value": {"password": "controller-secret"}}},
    }
    before = deepcopy(data)
    encrypted = encrypt_option_tree(data, schema)
    assert data == before
    assert decrypt_option_tree(encrypted, schema) == before
    for plaintext in ("first-secret", "second-secret", "hidden-secret", "resource-secret", "controller-secret"):
        assert plaintext not in repr(encrypted)
    masked = mask_option_tree(encrypted, schema)
    assert masked["target"][0]["secret"]["value"]["password"] == PASSWORD_MASK
    assert masked["target"][1]["secret"]["password"] == PASSWORD_MASK
    assert masked["target"][1]["secret"]["user"] == "two"
    assert encrypt_option_tree(encrypted, schema) == encrypted


def test_password_target_keeps_active_identity(memory_crypto):
    schema = {"secret": SECRET_OPTION}
    data = {"secret": [{"value": {"password": "a"}}, {"value": {"password": "b"}}],
            "_binding_active": {"secret": {"password": "b"}}}
    encrypted = encrypt_option_tree(data, schema)
    active = get_active_target_entry(encrypted, "secret")
    assert active["value"] == encrypted["_binding_active"]["secret"]
    assert memory_crypto.decrypt_text(active["value"]["password"]) == "b"
    assert decrypt_option_tree(encrypted, schema) == data


def test_plain_fields_never_decrypt_fernet_shaped_values(memory_crypto):
    foreign = Fernet(Fernet.generate_key()).encrypt(b"foreign").decode()
    data = {"secret": {"value": {"password": "", "user": foreign}}}
    assert encrypt_option_tree(data, {"secret": SECRET_OPTION}) == data
    assert decrypt_option_tree(data, {"secret": SECRET_OPTION}) == data
    with pytest.raises(ValueError, match="installation's key"):
        encrypt_option_tree({"secret": {"value": {"password": foreign}}},
                            {"secret": SECRET_OPTION})


def test_repository_encrypts_before_open_and_reload(memory_crypto, tmp_path):
    repo = JsonConfigRepository(tmp_path / "main.json", tmp_path / "configs",
                                {"name": "test", "option": {"secret": SECRET_OPTION}})
    data = {"tasks": [{"task_option": {"secret": {"value": {"password": "private"}}}}]}
    assert repo.save_config("one", data)
    saved = repo.load_config("one")
    assert saved != data
    assert data["tasks"][0]["task_option"]["secret"]["value"]["password"] == "private"
    assert decrypt_option_tree(saved["tasks"][0]["task_option"], repo.interface["option"]) == data["tasks"][0]["task_option"]
    previous = (tmp_path / "configs" / "one.json").read_bytes()
    foreign = Fernet(Fernet.generate_key()).encrypt(b"foreign").decode()
    data["tasks"][0]["task_option"]["secret"]["value"]["password"] = foreign
    with pytest.raises(ValueError):
        repo.save_config("one", data)
    assert (tmp_path / "configs" / "one.json").read_bytes() == previous


def test_list_summary_masks_after_selecting_password_target(memory_crypto):
    # Call the pure summary method on a stand-in; no ListItem window/service exists.
    from app.view.task_interface.components.ListItem import TaskListItem
    class Summary:
        _extract_option_values = TaskListItem._extract_option_values
        interface = {"option": {"secret": SECRET_OPTION,
                                 "source": {"type": "input", "inputs": [{"name": "text"}]}}}
    data = {"secret": [
        {"value": {"password": "a"}, "source": {"value": {"text": "first"}}},
        {"value": {"password": "b"}, "source": {"value": {"text": "second"}}},
    ], "_binding_active": {"secret": {"password": "b"}}}
    summary = Summary()._extract_option_values(data)
    assert summary == [PASSWORD_MASK, "second"]
