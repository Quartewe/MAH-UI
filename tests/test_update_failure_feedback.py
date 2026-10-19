"""Exercise update state and temporary error files without loading an updater.

Only named production functions are compiled from their AST. Network, process,
archive application, Qt and configuration persistence boundaries are substitutes.
"""

import ast
import json
import logging
import os
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
LOGGER = logging.getLogger(__name__)


def load_functions(relative, names, namespace, owner=None):
    path = ROOT / relative
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = tree.body
    if owner:
        body = next(node.body for node in body
                    if isinstance(node, ast.ClassDef) and node.name == owner)
    selected = [node for node in body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in selected} == set(names)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    return {name: namespace[name] for name in names}


def updater_state():
    names = {
        "_begin_check_state", "_mark_check_no_update", "_record_check_error",
        "_stop_after_check_failure", "_stop_for_missing_bundle", "_emit_info_bar",
        "_stop_with_notice", "check_update", "_run_check_only", "_run_check_only_ui",
    }
    namespace = {"logger": LOGGER, "cfg": SimpleNamespace(force_github="force", get=lambda _: False)}
    methods = load_functions("app/utils/update.py", names, namespace, owner="Update")
    state = type("UpdateMethods", (), methods)()
    state.tr = lambda text: text
    state._init_run_context = Mock()
    state._save_latest_update_version = Mock()
    state.info_bar_signal = Mock()
    state.stop_signal = Mock()
    state.check_result_ready = Mock()
    state.service_coordinator = object()
    state.check_only = state.suppress_info_bar = False
    state.force_full_download = False
    state.current_res_id = "MAH"
    state.current_version = "1"
    state.current_channel = "stable"
    state.current_os_type = "win"
    state.current_arch = "x86_64"
    state.mirror_cdk = ""
    state.latest_update_version = ""
    state.interface = {"name": "MAH"}
    state.update_target = "resource"
    state.url = "https://example.invalid/MAH"
    state._form_github_url = Mock(return_value="https://example.invalid/release")
    state.mirror_check = Mock(return_value={"status": "failed_info", "msg": "mirror unavailable"})
    state.github_check = Mock(return_value={"status": "failed", "msg": "GitHub unavailable"})
    state._select_resource_github_asset = Mock(return_value=(
        {"browser_download_url": "https://example.invalid/package.zip"}, "full"
    ))
    state._begin_check_state()
    return state


@pytest.mark.parametrize("response,status,error", [
    ({"status": "failed", "msg": "rate limit"}, "failed", "rate limit"),
    ({"status": "no_need"}, "no_update", ""),
])
def test_check_only_distinguishes_failure_from_current_version(response, status, error):
    state = updater_state()
    state.check_only = True
    state.github_check.return_value = response
    state._run_check_only()
    result = state.check_result_ready.emit.call_args.args[0]
    assert result["status"] == status and result["error"] == error
    assert result["enable"] is False
    state.info_bar_signal.emit.assert_not_called()


def test_mirror_failure_can_fall_back_without_warning_or_stale_error():
    state = updater_state()
    state._last_check_error = "old attempt"
    state.github_check.return_value = {"tag_name": "2", "assets": []}
    result = state.check_update()
    assert result["source"] == "github" and result["version"] == "2"
    assert state._last_check_error is None and not state._check_no_update
    assert [call.args[0] for call in state.info_bar_signal.emit.call_args_list] == ["info"]


def test_missing_asset_is_an_error_instead_of_already_up_to_date():
    state = updater_state()
    state.github_check.return_value = {"tag_name": "2", "assets": []}
    state._select_resource_github_asset.return_value = (None, "full")
    result = state.check_update()
    state._stop_after_check_failure(result)
    assert state.info_bar_signal.emit.call_args.args[0] == "error"
    assert state.info_bar_signal.emit.call_args.args[1] != "Already up to date"
    state.stop_signal.emit.assert_called_once_with(0)


def test_missing_bundle_is_failure_and_batch_mode_suppresses_individual_notice():
    state = updater_state()
    state.suppress_info_bar = True
    state._stop_for_missing_bundle()
    state.stop_signal.emit.assert_called_once_with(0)
    assert 'bundle "MAH"' in state._last_check_error
    state.info_bar_signal.emit.assert_not_called()


@pytest.mark.parametrize("method", ["_run_check_only", "_run_check_only_ui"])
def test_missing_service_reports_failed_check(method):
    state = updater_state()
    state.service_coordinator = None
    getattr(state, method)()
    result = state.check_result_ready.emit.call_args.args[0]
    assert result["status"] == "failed" and result["error"]


def bundle_state():
    signal = Mock()
    namespace = {"logger": LOGGER, "signalBus": SimpleNamespace(info_bar_requested=signal),
                 "QTimer": SimpleNamespace(singleShot=Mock())}
    methods = load_functions(
        "app/view/bundle_interface/bundle_interface.py",
        {"_start_next_update", "_on_update_stopped", "_on_update_check_result"},
        namespace, owner="BundleInterface",
    )
    state = type("BundleMethods", (), methods)()
    state.tr = lambda text: text
    state._update_queue = []
    state._bulk_update_errors = []
    state._bundle_data = {}
    state._is_updating_all = True
    return state, signal


def test_bulk_failures_have_one_summary_and_no_success():
    state, signal = bundle_state()
    state._bulk_update_errors = ["first failure"]
    state._current_bundle_name = "second"
    state._current_updater = SimpleNamespace(_last_check_error="second failure", _check_no_update=False)
    state._on_update_stopped(0)
    signal.emit.assert_called_once_with("error", "2 bundle update(s) failed")
    assert not state._is_updating_all and state._current_updater is None


def test_single_missing_bundle_reports_one_error():
    state, signal = bundle_state()
    state._is_updating_all = False
    state._update_queue = ["missing"]
    state._start_next_update()
    signal.emit.assert_called_once_with("error", "Bundle configuration not found: missing")


def test_cancelled_single_update_does_not_report_success():
    state, signal = bundle_state()
    state._is_updating_all = False
    state._current_bundle_name = "MAH"
    state._current_updater = SimpleNamespace(_last_check_error=None, _check_no_update=False)
    state._on_update_stopped(0)
    signal.emit.assert_called_once_with("warning", "Update cancelled: MAH")


def test_failed_bundle_check_preserves_last_known_version():
    state, signal = bundle_state()
    state._latest_versions = {"MAH": "2"}
    state._update_bundle_item_version = Mock()
    state._on_update_check_result("MAH", {"error": "network unavailable"})
    assert state._latest_versions == {"MAH": "2"}
    state._update_bundle_item_version.assert_not_called()


@pytest.mark.parametrize("failure", ["generic", "specific", "full-extraction"])
def test_failed_apply_keeps_reason_cleans_only_temporary_package_and_requests_restart(tmp_path, monkeypatch, failure):
    monkeypatch.chdir(tmp_path)
    package_dir = tmp_path / "update" / "new_version"
    package_dir.mkdir(parents=True)
    package = package_dir / "fixture.zip"
    metadata_file = package_dir / "update_metadata.json"
    package.write_bytes(b"not a real archive: application is substituted")
    metadata_file.write_text("{}", encoding="utf-8")
    metadata = {"package_name": package.name, "source": "github", "mode": "hotfix", "version": "2"}

    def restart_after_cleanup():
        assert (tmp_path / "update" / "update_error.json").is_file()
        assert not package.exists() and not metadata_file.exists()

    restart = Mock(side_effect=restart_after_cleanup)
    namespace = {
        "Path": Path, "os": os, "json": json, "update_logger": LOGGER,
        "time": SimpleNamespace(time=lambda: 123.0, sleep=Mock()),
        "UPDATE_ERROR_FILENAME": "update_error.json",
        "ensure_mfw_not_running": Mock(return_value=True),
        "ensure_update_directories": Mock(return_value=(str(package_dir), str(tmp_path / "backup"))),
        "load_update_metadata": Mock(return_value=metadata),
        "save_update_metadata": Mock(), "read_file_list": Mock(return_value=[]),
        "start_mfw_process": restart,
        "find_latest_zip_file": Mock(side_effect=AssertionError("fixture package should exist")),
        "List": list, "Tuple": tuple,
    }
    load_functions("updater.py", {"standard_update", "write_failure_reason", "cleanup_update_artifacts"}, namespace)

    def apply_stub(*args):
        if failure == "specific":
            namespace["write_failure_reason"]("fixture checksum failed")
        return False

    namespace["apply_github_hotfix"] = Mock(side_effect=apply_stub)
    if failure == "full-extraction":
        metadata["mode"] = "full"
        namespace["_extract_zip_to_temp"] = Mock(return_value=None)
        namespace["_increment_attempts"] = Mock()
        load_functions("updater.py", {"perform_full_update", "_handle_full_update_failure"}, namespace)
    namespace["standard_update"]()
    error = json.loads((tmp_path / "update" / "update_error.json").read_text(encoding="utf-8"))
    assert error["error"] == ("fixture checksum failed" if failure == "specific" else "更新文件处理失败")
    assert not package.exists() and not metadata_file.exists()
    restart.assert_called_once_with()
    assert namespace["ensure_mfw_not_running"].call_count == (2 if failure == "full-extraction" else 1)


@pytest.mark.parametrize("owner,method", [("Update", "_run_normal"), ("MultiResourceUpdate", "_run_multi_resource_update")])
@pytest.mark.parametrize("failure", ["extract", "missing-bundle", "apply"])
def test_hotfix_failure_discards_package_and_metadata_before_error(tmp_path, monkeypatch, owner, method, failure):
    monkeypatch.chdir(tmp_path)
    download_dir = tmp_path / "update" / "new_version"
    download_dir.mkdir(parents=True)
    package = download_dir / "fixture.zip"
    package.write_bytes(b"fixture only; extraction is substituted")
    metadata = download_dir / "update_metadata.json"
    metadata.write_text("{}", encoding="utf-8")
    hotfix = tmp_path / "fixture-hotfix"
    hotfix.mkdir()
    bundle = tmp_path / "fixture-bundle"
    bundle.mkdir()
    state = updater_state()
    namespace = {"logger": LOGGER, "Path": Path, "shutil": Mock(),
                 "signalBus": SimpleNamespace(fs_reinit_requested=Mock())}
    methods = load_functions("app/utils/update.py", {method}, namespace, owner=owner)
    methods.update(load_functions("app/utils/update.py", {"_cleanup_update_artifacts"}, namespace, owner="BaseUpdate"))
    for name, function in methods.items():
        setattr(state, name, MethodType(function, state))
    state.check_update = Mock(return_value={"url": "https://example.invalid/fixture", "source": "github", "update_type": "incremental"})
    state.download_attempts = 0
    state.progress_signal = Mock()
    state.get_proxy_data = Mock(return_value=None)
    state.download_file = Mock(return_value=(package, None))
    state._write_update_metadata = Mock(side_effect=lambda *args: metadata.write_text("{}", encoding="utf-8"))
    state.extract_zip = Mock(return_value=None if failure == "extract" else hotfix)
    state._resolve_payload_root = Mock(return_value=hotfix)
    state._is_resource_package = Mock(return_value=True)
    state._get_bundle_path = Mock(return_value=None if failure == "missing-bundle" else str(bundle))
    state._apply_resource_hotfix = Mock(side_effect=ValueError("fixture apply failure"))

    def stopped(code):
        assert code == 0
        assert not package.exists() and not metadata.exists()

    state.stop_signal.emit.side_effect = stopped
    getattr(state, method)()
    state.stop_signal.emit.assert_called_once_with(0)
    state.extract_zip.assert_called_once()
    if failure == "apply":
        state._apply_resource_hotfix.assert_called_once_with(hotfix, bundle)
    if failure == "missing-bundle":
        assert 'bundle "MAH"' in state._last_check_error
    assert state.info_bar_signal.emit.call_args.args[0] == "error"
    namespace["signalBus"].fs_reinit_requested.emit.assert_not_called()


def test_ui_consumes_failure_file_once_and_skips_automatic_retry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    error_file = tmp_path / "update" / "update_error.json"
    error_file.parent.mkdir()
    error_file.write_text(json.dumps({"error": "fixture failure"}), encoding="utf-8")
    signal = Mock()
    namespace = {"Path": Path, "json": json, "logger": LOGGER,
                 "signalBus": SimpleNamespace(info_bar_requested=signal),
                 "cfg": SimpleNamespace(auto_update="auto", get=lambda _: True)}
    methods = load_functions(
        "app/view/setting_interface/setting_interface.py",
        {"_read_and_clear_updater_error", "_is_auto_update_enabled", "start_auto_update"},
        namespace, owner="SettingInterface",
    )
    state = type("SettingMethods", (), methods)()
    state.tr = lambda text: text
    state._previous_update_failed = True
    state._read_and_clear_updater_error()
    state._read_and_clear_updater_error()
    assert not error_file.exists()
    signal.emit.assert_called_once_with("error", "fixture failure")
    assert not state._is_auto_update_enabled()
    assert not state.start_auto_update()
