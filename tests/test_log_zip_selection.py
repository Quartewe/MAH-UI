"""Log packaging selections use temporary files and AST-loaded production methods.

No application/Qt imports, no real screenshots, archive cleanup or threads.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import ast
import logging
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_log_methods():
    namespace = {
        "__name__": __name__, "dataclass": dataclass, "datetime": datetime,
        "timedelta": timedelta, "TimeRangeValue": timedelta | None, "Path": Path,
        "logger": logging.getLogger(__name__),
    }
    dialog_tree = ast.parse((ROOT / "app/view/main_window/log_zip_dialog.py").read_text(encoding="utf-8"))
    definitions = [node for node in dialog_tree.body
                   if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                   and node.name in {"LogZipOptions", "LogZipPreview", "build_time_cutoff"}]
    assert len(definitions) == 3
    exec(compile(ast.Module(body=definitions, type_ignores=[]), "log_options", "exec"), namespace)
    main_tree = ast.parse((ROOT / "app/view/main_window/main_window.py").read_text(encoding="utf-8"))
    entries = [node for node in main_tree.body if isinstance(node, ast.ClassDef)
               and node.name in {"LogZipFileEntry", "LogZipLiveEntry"}]
    assert len(entries) == 2
    exec(compile(ast.Module(body=entries, type_ignores=[]), "log_entries", "exec"), namespace)
    main_class = next(node for node in main_tree.body
                      if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    names = {
        "_collect_log_zip_entries", "_collect_image_files", "_collect_other_image_files",
        "_collect_other_files", "_is_maa_log_file", "_is_gui_log_file", "_is_custom_log_file",
        "_build_log_zip_preview", "_collect_live_images_for_zip", "_sanitize_archive_name",
        "_start_log_zip_from_dialog",
    }
    methods = [node for node in main_class.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == names
    exec(compile(ast.Module(body=methods, type_ignores=[]), "log_collection", "exec"), namespace)
    constants = [node for node in main_class.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id in {"_IMAGE_SUFFIXES", "_LOCKED_LOG_NAMES"}
                         for target in node.targets)]
    exec(compile(ast.Module(body=constants, type_ignores=[]), "log_constants", "exec"), namespace)
    state = type("LogMethods", (), {name: namespace[name] for name in names})()
    state._IMAGE_SUFFIXES = namespace["_IMAGE_SUFFIXES"]
    state._LOCKED_LOG_NAMES = namespace["_LOCKED_LOG_NAMES"]
    state.tr = lambda value: value
    return state, namespace, dialog_tree


def select_only(options_class, **selected):
    options = options_class()
    for name in options.__dataclass_fields__:
        if name.startswith("include_"):
            setattr(options, name, False)
    for name, value in selected.items():
        setattr(options, name, value)
    return options


def write_fixture(debug, relative, age_hours=0):
    path = debug / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture log or image bytes")
    timestamp = (datetime.now() - timedelta(hours=age_hours)).timestamp()
    os.utime(path, (timestamp, timestamp))
    return path


def test_all_hour_ranges_are_available_without_creating_qt_objects():
    state, namespace, tree = load_log_methods()
    dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "LogZipDialog")
    method = next(node for node in dialog.body if isinstance(node, ast.FunctionDef) and node.name == "_populate_time_range_combo")
    namespace["ComboBox"] = object
    exec(compile(ast.Module(body=[method], type_ignores=[]), "time_ranges", "exec"), namespace)
    items = []
    combo = SimpleNamespace(addItem=lambda text, userData: items.append(userData))
    namespace[method.name](state, combo)
    assert items == [None] + [timedelta(hours=hours) for hours in (1, 6, 12, 24, 48, 72)]


def test_disabled_log_categories_do_not_reenter_through_other_files(tmp_path):
    state, namespace, _ = load_log_methods()
    debug = tmp_path / "debug"
    for name in ("maa.log", "maa.bak.log", "maafw_1.log.bak", "gui.log.1", "custom_1.log", "nested/report.txt", "data.json", "debug.zip"):
        write_fixture(debug, name)
    options = select_only(namespace["LogZipOptions"], include_other_files=True)
    entries, live = state._collect_log_zip_entries(debug, options)
    assert [entry.arcname for entry in entries] == ["debug/data.json"]
    assert not live


@pytest.mark.parametrize("category,field,relative", [
    ("maafw_logs", "maafw_logs", "maafw_worker.log.bak"),
    ("gui_logs", "gui_logs", "gui.log.1"),
    ("custom_logs", "custom_logs", "custom_1.log"),
    ("other_text_logs", "other_text_logs", "nested/report.txt"),
    ("on_error_images", "on_error", "on_error/picture.png"),
    ("vision_images", "vision", "vision/picture.png"),
    ("screenshot_images", "screenshot", "screenshot/picture.png"),
    ("stop_images", "stop", "stop/picture.png"),
    ("other_images", "other_images", "misc/picture.webp"),
])
def test_hour_filter_applies_to_each_category_without_other_files_bypass(tmp_path, category, field, relative):
    state, namespace, _ = load_log_methods()
    debug = tmp_path / "debug"
    path = write_fixture(debug, relative, age_hours=12)
    options = select_only(namespace["LogZipOptions"], include_other_files=True,
                          **{"include_" + category: True, field + "_time_range": timedelta(hours=1)})
    assert state._collect_log_zip_entries(debug, options)[0] == []
    timestamp = datetime.now().timestamp()
    os.utime(path, (timestamp, timestamp))
    entries, _ = state._collect_log_zip_entries(debug, options)
    assert len(entries) == 1 and entries[0].category == category
    assert entries[0].arcname == "debug/" + relative


def test_legacy_maa_names_and_maafw_rotations_share_one_category(tmp_path):
    state, namespace, _ = load_log_methods()
    debug = tmp_path / "debug"
    names = {"maa.log", "maa.log.bak", "maa.bak.log", "maafw.log", "maafw_worker.log.1"}
    for name in names:
        write_fixture(debug, name)
    options = select_only(namespace["LogZipOptions"], include_maafw_logs=True)
    entries, _ = state._collect_log_zip_entries(debug, options)
    assert {entry.path.name for entry in entries} == names
    assert {entry.category for entry in entries} == {"maafw_logs"}


def test_dedicated_image_categories_are_not_other_images(tmp_path):
    state, namespace, _ = load_log_methods()
    debug = tmp_path / "debug"
    for folder in ("on_error", "vision", "screenshot", "stop", "misc"):
        write_fixture(debug, folder + "/picture.png")
    options = select_only(namespace["LogZipOptions"], include_other_images=True)
    entries, _ = state._collect_log_zip_entries(debug, options)
    assert [entry.arcname for entry in entries] == ["debug/misc/picture.png"]


def test_live_snapshot_copies_image_bytes_and_preserves_local_archive_names():
    state, namespace, _ = load_log_methods()
    mutable_bytes = bytearray(b"fixture image")
    byte_array = SimpleNamespace(isEmpty=lambda: False, data=lambda: mutable_bytes)
    widget = SimpleNamespace(
        collect_log_images=lambda: {"key": (byte_array, [0, 1])},
        _log_items=[SimpleNamespace(_data=SimpleNamespace(timestamp="12:34:56", task_name="test/task"))] * 2,
    )
    state.TaskInterface = SimpleNamespace(log_output_widget=widget)
    snapshot = state._collect_live_images_for_zip(namespace["LogZipOptions"]())
    mutable_bytes[:] = b"changed"
    assert len(snapshot) == 1 and snapshot[0].image_bytes == b"fixture image"
    assert snapshot[0].arcname == "debug/live/0000_[0000-0001]_test_task_12_34_56.png"


def test_packaging_captures_live_images_before_starting_background_worker():
    state, namespace, _ = load_log_methods()
    events = []
    snapshot = namespace["LogZipLiveEntry"]("debug/live/fixture.png", b"image")
    state._collect_live_images_for_zip = Mock(side_effect=lambda _: events.append("snapshot") or [snapshot])
    state._log_zip_running = False
    state._log_zip_dialog = None
    state._generate_log_zip = Mock()
    launched = []

    def make_thread(**kwargs):
        launched.append(kwargs)
        return SimpleNamespace(start=lambda: events.append("worker-start"))

    namespace["threading"] = SimpleNamespace(Event=threading.Event, Thread=make_thread)
    namespace["signalBus"] = SimpleNamespace(log_zip_started=Mock())
    options = namespace["LogZipOptions"]()
    state._start_log_zip_from_dialog(options)
    assert events == ["snapshot", "worker-start"]
    assert launched[0]["args"] == (options, (snapshot,))
    state._generate_log_zip.assert_not_called()


def test_preview_reads_files_and_plain_snapshot_without_collecting_widgets(tmp_path, monkeypatch):
    state, namespace, _ = load_log_methods()
    monkeypatch.chdir(tmp_path)
    write_fixture(tmp_path / "debug", "maa.log")
    state._collect_live_images_for_zip = Mock(side_effect=AssertionError("worker must not read widgets"))
    snapshot = (namespace["LogZipLiveEntry"]("debug/live/fixture.png", b"image"),)
    preview = state._build_log_zip_preview(namespace["LogZipOptions"](), snapshot)
    assert preview.maafw_logs_size == len(b"fixture log or image bytes")
    assert preview.other_images_size == len(b"image")
    assert preview.total_size == preview.maafw_logs_size + preview.other_images_size
    state._collect_live_images_for_zip.assert_not_called()



def load_dialog_lifecycle():
    """Compile only lifecycle methods, with a Python model of QDialog dispatch."""
    workers = []
    callbacks = []

    class FakeThread:
        def __init__(self, *, target, daemon):
            self.target = target
        def start(self):
            workers.append(self.target)

    class DialogBase:
        DialogCode = SimpleNamespace(Rejected=0, Accepted=1)
        def done(self, result):
            self.completed.append(result)
        def closeEvent(self, event):
            # QDialog's accepted close dispatches reject, then virtual done.
            self.reject()
            event.accept()

    namespace = {
        "__name__": __name__, "dataclass": dataclass,
        "MessageBoxBase": DialogBase,
        "threading": SimpleNamespace(Thread=FakeThread),
        "QTimer": SimpleNamespace(singleShot=lambda delay, receiver, callback: callbacks.append(callback)),
    }
    tree = ast.parse((ROOT / "app/view/main_window/log_zip_dialog.py").read_text(encoding="utf-8"))
    preview = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "LogZipPreview")
    source = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "LogZipDialog")
    names = {
        "_refresh_preview", "_compute_preview_async", "_format_size", "set_running",
        "set_finished", "mark_cancelling", "_on_start_clicked", "_on_cancel_clicked",
        "_prepare_close", "reject", "done", "closeEvent",
    }
    methods = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == names
    dialog = ast.ClassDef(name="LogZipDialog", bases=[ast.Name(id="MessageBoxBase", ctx=ast.Load())],
                          keywords=[], body=methods, decorator_list=[])
    module = ast.Module(body=[preview, dialog], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "dialog_lifecycle", "exec"), namespace)
    state = namespace["LogZipDialog"]()
    state.completed = []
    state._running = False
    state._finished = False
    state._cancel_emitted = False
    state._closing = False
    state._done_started = False
    state._preview_request_id = 0
    state._preview_timer = Mock()
    state._preview_provider = Mock(return_value=namespace["LogZipPreview"](total_size=1024))
    state.get_options = Mock(return_value=SimpleNamespace(has_any_selection=lambda: True))
    state.tr = lambda value: value
    state._set_status = Mock()
    state.cancelRequested = SimpleNamespace(emit=Mock())
    state.startRequested = SimpleNamespace(emit=Mock())
    for name in (
        "maafw_logs_checkbox", "gui_logs_checkbox", "custom_logs_checkbox",
        "other_text_logs_checkbox", "other_files_checkbox", "on_error_images_checkbox",
        "vision_images_checkbox", "screenshot_images_checkbox", "stop_images_checkbox",
        "other_images_checkbox", "maafw_logs_combo", "gui_logs_combo", "custom_logs_combo",
        "other_text_logs_combo", "on_error_combo", "vision_combo", "screenshot_combo",
        "stop_combo", "other_images_combo", "total_size_label", "start_button",
        "cancel_button", "progress_bar",
    ):
        setattr(state, name, Mock())
    return state, workers, callbacks, namespace["LogZipPreview"]


def close_dialog(state, entry):
    if entry == "reject":
        state.reject()
    elif entry == "done":
        state.done(state.DialogCode.Accepted)
    elif entry == "button":
        state._on_cancel_clicked()
    else:
        event = Mock()
        state.closeEvent(event)
        return event


@pytest.mark.parametrize("entry", ["reject", "done", "closeEvent", "button"])
@pytest.mark.parametrize("completion_before_close", [False, True])
def test_all_idle_exit_paths_discard_preview_and_disable_late_work(entry, completion_before_close):
    state, workers, callbacks, _ = load_dialog_lifecycle()
    state._compute_preview_async()
    assert len(workers) == 1
    if completion_before_close:
        workers.pop()()
    close_dialog(state, entry)
    if not completion_before_close:
        workers.pop()()
    callbacks.pop()()
    state.total_size_label.setText.assert_not_called()
    state.maafw_logs_checkbox.setText.assert_not_called()
    assert state._closing
    assert state._preview_request_id == 1
    state._preview_timer.stop.assert_called_once()
    assert state.completed == [1 if entry == "done" else 0]
    # The fade-out interval must not start another preview or archive job.
    state._refresh_preview()
    state._compute_preview_async()
    state._on_start_clicked()
    assert not workers
    state._preview_timer.start.assert_not_called()
    state.startRequested.emit.assert_not_called()
    state.reject()
    state.done(1)
    assert len(state.completed) == 1


@pytest.mark.parametrize("entry", ["reject", "done", "closeEvent", "button"])
def test_running_exit_only_cancels_once_and_finished_dialog_can_close(entry):
    state, _, _, _ = load_dialog_lifecycle()
    state.set_running(True)
    event = close_dialog(state, entry)
    if event is not None:
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
    for repeated_entry in ("reject", "done", "closeEvent", "button"):
        close_dialog(state, repeated_entry)
    state.cancelRequested.emit.assert_called_once()
    assert state._running and not state._closing and not state._done_started
    assert state.completed == []
    state.cancel_button.setEnabled.assert_called_with(False)
    state.set_finished("Log packaging cancelled.")
    assert state._finished and not state._running
    state.reject()
    assert state.completed == [0]
    assert state._closing
    state.cancelRequested.emit.assert_called_once()


def test_newer_preview_wins_when_workers_complete_out_of_order():
    state, workers, callbacks, preview = load_dialog_lifecycle()
    state.get_options.side_effect = [100, 200]
    state._preview_provider = lambda size: preview(total_size=size)
    state._refresh_preview()
    state._compute_preview_async()
    state._refresh_preview()
    state._compute_preview_async()
    state.total_size_label.setText.reset_mock()
    workers[1]()
    workers[0]()
    for callback in callbacks:
        callback()
    state.total_size_label.setText.assert_called_once_with("Selected total size:200 B")
    state.maafw_logs_checkbox.setText.assert_called_once()


def test_start_packaging_invalidates_pending_preview():
    state, workers, callbacks, _ = load_dialog_lifecycle()
    state._compute_preview_async()
    state.set_running(True)
    workers.pop()()
    callbacks.pop()()
    assert state._preview_request_id == 1
    state.total_size_label.setText.assert_not_called()
    state._refresh_preview()
    state._compute_preview_async()
    assert not workers
    state._preview_timer.start.assert_not_called()
