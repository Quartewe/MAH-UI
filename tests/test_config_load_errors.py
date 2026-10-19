"""Persisted-read errors and reset dispatch, with no application imports.

Only named source definitions are compiled. The coordinator's collaborators,
reset handler, runner, scheduler and signal wiring are fixed mocks. Repository
reads use pytest temporary files; no real user configuration is loaded/reset.
"""
import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import Mock

import jsonc
import pytest


ROOT = Path(__file__).resolve().parents[1]


def definitions(path, selections, namespace):
    source = ast.parse(path.read_text(encoding="utf-8"))
    selected = []
    for name, methods in selections.items():
        owner = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == name)
        if methods is not None:
            owner.bases = []
            owner.body = [node for node in owner.body
                          if isinstance(node, ast.FunctionDef) and node.name in methods]
            assert {node.name for node in owner.body} == methods
        selected.append(owner)
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])),
                 str(path), "exec"), namespace)


@pytest.fixture
def config_types():
    namespace = {"Path": Path, "Any": Any, "Dict": Dict, "jsonc": jsonc}
    definitions(ROOT / "app/core/service/Config_Service.py", {
        "ConfigLoadError": None,
        "JsonConfigRepository": {"_load_json", "load_main_config", "load_config"},
        "ConfigService": {"load_main_config"},
    }, namespace)
    return namespace


def repository(namespace, tmp_path):
    repo = namespace["JsonConfigRepository"]()
    repo.main_config_path = tmp_path / "main.json"
    repo.configs_dir = tmp_path
    return repo


@pytest.mark.parametrize("target", ["main", "child"])
@pytest.mark.parametrize("kind", ["missing", "invalid-json", "invalid-utf8"])
def test_read_failure_preserves_path_cause_and_file(config_types, tmp_path, target, kind):
    repo = repository(config_types, tmp_path)
    path = tmp_path / ("main.json" if target == "main" else "child.json")
    original = {"invalid-json": b"{broken", "invalid-utf8": b"\xff\xfe"}.get(kind)
    if original is not None:
        path.write_bytes(original)
    with pytest.raises(config_types["ConfigLoadError"]) as result:
        repo.load_main_config() if target == "main" else repo.load_config("child")
    error = result.value
    assert error.path == path and error.__cause__ is error.cause
    assert isinstance(error.cause, {"missing": FileNotFoundError,
                                   "invalid-json": jsonc.JSONDecodeError,
                                   "invalid-utf8": UnicodeDecodeError}[kind])
    assert str(path) in str(error)
    assert (path.read_bytes() if path.exists() else None) == original


def test_jsonc_success_keeps_comments_and_service_value(config_types, tmp_path):
    repo = repository(config_types, tmp_path)
    original = b'{/* keep */"curr_config_id":"abc",}'
    repo.main_config_path.write_bytes(original)
    service = config_types["ConfigService"]()
    service.repo = repo
    assert service.load_main_config() is True
    assert service._main_config == {"curr_config_id": "abc"}
    assert repo.main_config_path.read_bytes() == original


def test_service_propagates_original_error_without_replacing_current_state(config_types, tmp_path):
    error = config_types["ConfigLoadError"](tmp_path / "bad.json", OSError("fake IO error"))
    service = config_types["ConfigService"]()
    service._main_config = {"previous": True}
    service.repo = SimpleNamespace(load_main_config=Mock(side_effect=error))
    with pytest.raises(config_types["ConfigLoadError"]) as result:
        service.load_main_config()
    assert result.value is error
    assert service._main_config == {"previous": True}


@pytest.mark.parametrize("error", [PermissionError("fake denied"), ValueError("fake code bug")])
def test_only_read_errors_are_wrapped(config_types, error):
    path = SimpleNamespace(open=Mock(side_effect=error))
    expected = config_types["ConfigLoadError"] if isinstance(error, OSError) else ValueError
    with pytest.raises(expected) as result:
        config_types["JsonConfigRepository"]._load_json(path)
    assert (result.value.cause if isinstance(error, OSError) else result.value) is error


def coordinator_probe(config_types):
    service = SimpleNamespace(register_on_change=Mock())
    namespace = {**config_types, "CoreSignalBus": Mock(), "FromeServiceCoordinator": Mock(),
                 "get_interface_manager": Mock(return_value=SimpleNamespace(get_interface=lambda: {})),
                 "JsonConfigRepository": Mock(), "ConfigService": Mock(return_value=service),
                 "TaskService": Mock(), "OptionService": Mock(), "TaskFlowRunner": Mock(),
                 "ScheduleService": Mock(), "CallbackLogProcessor": Mock(),
                 "logger": Mock()}
    definitions(ROOT / "app/core/core.py", {"ServiceCoordinator": {"__init__"}}, namespace)
    cls = namespace["ServiceCoordinator"]
    cls._resolve_interface_path = Mock(return_value=None)
    cls._handle_config_load_error = Mock(return_value=True)
    cls._on_config_changed = Mock()
    cls._initialize_bootstrap_presets = Mock()
    cls._connect_signals = Mock()
    cls._cleanup_invalid_bundles = Mock()
    return cls, namespace, service


@pytest.mark.parametrize("error_type", [ValueError, IndexError, KeyError, RuntimeError, FileNotFoundError])
def test_coordinator_does_not_reset_for_business_or_programming_errors(config_types, tmp_path, error_type):
    cls, namespace, _ = coordinator_probe(config_types)
    error = error_type("fake service failure")
    namespace["TaskService"].side_effect = error
    with pytest.raises(error_type) as result:
        cls(tmp_path / "main.json")
    assert result.value is error
    cls._handle_config_load_error.assert_not_called()
    namespace["TaskFlowRunner"].assert_not_called()
    namespace["ScheduleService"].assert_not_called()


@pytest.mark.parametrize("recovery", [True, False])
def test_persisted_read_error_dispatches_to_existing_reset_once(config_types, tmp_path, recovery):
    cls, namespace, service = coordinator_probe(config_types)
    path = tmp_path / "main.json"
    error = config_types["ConfigLoadError"](path, OSError("fake read error"))
    namespace["ConfigService"].side_effect = [error, service]
    cls._handle_config_load_error.return_value = recovery
    if recovery:
        cls(path)
        assert namespace["ConfigService"].call_count == 2
    else:
        with pytest.raises(config_types["ConfigLoadError"]) as result:
            cls(path)
        assert result.value is error
        assert namespace["ConfigService"].call_count == 1
    cls._handle_config_load_error.assert_called_once_with(path, tmp_path / "configs", error)


def test_failed_recovery_retains_retry_error_without_second_reset(config_types, tmp_path):
    cls, namespace, _ = coordinator_probe(config_types)
    first = config_types["ConfigLoadError"](tmp_path / "main.json", OSError("fake read error"))
    retry = ValueError("fake retry bug")
    namespace["ConfigService"].side_effect = [first, retry]
    with pytest.raises(ValueError) as result:
        cls(tmp_path / "main.json")
    assert result.value is retry
    cls._handle_config_load_error.assert_called_once()
    namespace["logger"].exception.assert_called_once()
