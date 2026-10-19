"""ROI source-only units: explicit AST definitions and in-memory Maa/Qt substitutes."""
import ast
from copy import deepcopy
from enum import Enum
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIDGET = "app/view/task_interface/components/MonitorWidget.py"
MONITOR = "app/view/monitor_interface/monitor_interface.py"


def load_definitions(path, names, namespace, class_name=None):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    body = tree.body
    if class_name:
        body = next(node.body for node in body
                    if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in body
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    assert {node.name for node in selected} == set(names)
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *selected], type_ignores=[]))
    exec(compile(module, path, "exec"), namespace)
    return namespace


def roi_namespace():
    ns = {"threading": threading, "deepcopy": deepcopy}
    load_definitions("app/core/runner/recognition_roi.py", {
        "_normalize_box", "_apply_roi_offset", "_extract_roi_from_param",
        "extract_node_recognition_roi", "extract_recognition_box",
    }, ns)
    load_definitions("app/view/monitor/roi_overlay.py", {
        "normalize_roi_payload", "draw_roi_on_pixmap",
    }, ns)
    load_definitions("app/view/monitor/recognition_roi_store.py", {"RecognitionRoiStore"}, ns)
    return ns


def test_node_roi_object_and_negative_offset():
    ns = roi_namespace()
    param = SimpleNamespace(roi=SimpleNamespace(x=10, y=20, w=100, h=80),
                            roi_offset=[-2, 3, -10, 4])
    context = SimpleNamespace(get_node_object=Mock(return_value=SimpleNamespace(
        recognition=SimpleNamespace(param=param))), get_node_data=Mock())
    assert ns["extract_node_recognition_roi"](context, "OCR") == (8, 23, 90, 84)
    context.get_node_data.assert_not_called()


def test_node_roi_falls_back_to_serialized_param():
    ns = roi_namespace()
    context = SimpleNamespace(get_node_object=Mock(side_effect=AttributeError),
                              get_node_data=Mock(return_value={
                                  "recognition": {"param": {"roi": [1, 2, 3, 4]}}}))
    assert ns["extract_node_recognition_roi"](context, "OCR") == (1, 2, 3, 4)
    assert ns["_extract_roi_from_param"]({"roi": [1, 2, 3, 4], "roi_offset": [0, 0, -3, 0]}) is None


@pytest.mark.parametrize("box", [None, "NodeName", True, [1, 2], [0, 0, 0, 1],
                                 [0, 0, "bad", 1], [0, 0, float("inf"), 1]])
def test_invalid_boxes_are_not_forwarded(box):
    ns = roi_namespace()
    assert ns["_normalize_box"](box) is None
    assert ns["normalize_roi_payload"]({"box": box}) is None


def test_best_result_and_store_copies():
    ns = roi_namespace()
    result = SimpleNamespace(box=None, best_result=SimpleNamespace(box=[1, 2, 3, 4]))
    assert ns["extract_recognition_box"](result) == (1, 2, 3, 4)
    store = ns["RecognitionRoiStore"]()
    payload = {"box": [1, 2, 3, 4], "node": "OCR", "phase": "hit"}
    store.update(payload)
    payload["box"][0] = 99
    snapshot = store.peek()
    snapshot["box"][1] = 99
    assert store.peek()["box"] == [1, 2, 3, 4]
    store.update({"clear": True})
    assert store.peek() is None


class NotificationType(Enum):
    Starting = 1
    Succeeded = 2
    Failed = 3


def make_pipeline(path, class_name):
    ns = roi_namespace()
    config = SimpleNamespace(monitor_recognition_roi_enabled=object(), enabled=True)
    config.get = lambda item: config.enabled
    bus = SimpleNamespace(callback=SimpleNamespace(emit=Mock()),
                          monitor_recognition_roi=SimpleNamespace(emit=Mock()))
    ns.update(cfg=config, signalBus=bus, NotificationType=NotificationType, logger=Mock())
    load_definitions("app/core/runner/maafw.py", {"on_node_recognition"}, ns, "MaaContextSink")
    load_definitions("app/core/log_processor.py", {"_on_callback"}, ns, "CallbackLogProcessor")
    load_definitions(path, {"_on_recognition_roi", "_clear_recognition_roi",
                            "_on_recognition_roi_enabled_changed"}, ns, class_name)
    state = SimpleNamespace(_recognition_roi_store=ns["RecognitionRoiStore"](),
                            _monitoring_active=True, _refresh_preview_image=Mock())
    state._clear_recognition_roi = lambda *args: ns["_clear_recognition_roi"](state, *args)
    bus.callback.emit.side_effect = lambda payload: ns["_on_callback"](object(), payload)
    bus.monitor_recognition_roi.emit.side_effect = lambda payload: ns["_on_recognition_roi"](state, payload)
    return ns, state, config, bus


@pytest.mark.parametrize("path,class_name", [(WIDGET, "MonitorWidget"), (MONITOR, "MonitorInterface")])
def test_sink_processor_monitor_state_chain(path, class_name):
    ns, state, config, bus = make_pipeline(path, class_name)
    context = SimpleNamespace(get_node_object=Mock(return_value=None),
                              get_node_data=Mock(return_value={
                                  "recognition": {"param": {"roi": [10, 20, 100, 80]}}}),
                              tasker=SimpleNamespace(get_recognition_detail=Mock(return_value=
                                  SimpleNamespace(box=[30, 40, 20, 10], algorithm="OCR"))))
    detail = SimpleNamespace(name="OCR", reco_id=7)
    emit = lambda phase: ns["on_node_recognition"](object(), context, phase, detail)
    emit(NotificationType.Starting)
    assert state._recognition_roi_store.peek()["phase"] == "recognizing"
    assert state._recognition_roi_store.peek()["box"] == [10, 20, 100, 80]
    emit(NotificationType.Succeeded)
    assert state._recognition_roi_store.peek()["phase"] == "hit"
    assert state._recognition_roi_store.peek()["box"] == [30, 40, 20, 10]
    emit(NotificationType.Failed)
    assert state._recognition_roi_store.peek() is None
    state._refresh_preview_image.assert_called_once()
    emit(NotificationType.Succeeded)
    config.enabled = False
    ns["_on_recognition_roi_enabled_changed"](state, False)
    assert state._recognition_roi_store.peek() is None
    before = bus.callback.emit.call_count
    emit(NotificationType.Starting)
    assert bus.callback.emit.call_count == before
    bus.monitor_recognition_roi.emit.reset_mock()
    ns["_on_callback"](object(), {"name": "recognition_roi", "box": [1, 2, 3, 4]})
    bus.monitor_recognition_roi.emit.assert_not_called()


@pytest.mark.parametrize("phase", [NotificationType.Starting, NotificationType.Succeeded])
def test_missing_current_roi_clears_previous_box(phase):
    ns, state, _, _ = make_pipeline(WIDGET, "MonitorWidget")
    state._recognition_roi_store.update({"box": [1, 2, 3, 4]})
    context = SimpleNamespace(get_node_object=Mock(return_value=None),
                              get_node_data=Mock(return_value={}),
                              tasker=SimpleNamespace(get_recognition_detail=Mock(side_effect=ValueError)))
    ns["on_node_recognition"](object(), context, phase, SimpleNamespace(name="next", reco_id=8))
    assert state._recognition_roi_store.peek() is None


@pytest.mark.parametrize("path,class_name", [(WIDGET, "MonitorWidget"), (MONITOR, "MonitorInterface")])
def test_stopped_monitor_does_not_accept_late_roi(path, class_name):
    ns, state, _, _ = make_pipeline(path, class_name)
    state._monitoring_active = False
    ns["_on_recognition_roi"](state, {"box": [1, 2, 3, 4]})
    assert state._recognition_roi_store.peek() is None


class Pixmap:
    def __init__(self, width=1280, height=720):
        self.w, self.h = width, height
    def isNull(self):
        return False
    def width(self):
        return self.w
    def height(self):
        return self.h
    def copy(self):
        return Pixmap(self.w, self.h)


@pytest.mark.parametrize("phase,color", [("recognizing", (240, 72, 72, 235)),
                                         ("hit", (80, 220, 120, 230))])
def test_overlay_draws_on_copy_and_scales_original_coordinates(phase, color):
    ns = roi_namespace()
    painter = Mock()
    painter_type = Mock(return_value=painter)
    painter_type.RenderHint = SimpleNamespace(Antialiasing=1)
    pen_type = Mock()
    ns.update(QPainter=painter_type, QPen=pen_type, QColor=lambda *args: args,
              Qt=SimpleNamespace(BrushStyle=SimpleNamespace(NoBrush=0)))
    original = Pixmap()
    output = ns["draw_roi_on_pixmap"](original, [300, 150, 600, 300],
                                        phase=phase, source_size=(1920, 1080))
    assert output is not original
    painter_type.assert_called_once_with(output)
    painter.drawRect.assert_called_once_with(200, 100, 400, 200)
    pen_type.assert_called_once_with(color)
    painter.end.assert_called_once()
    assert (original.width(), original.height()) == (1280, 720)


@pytest.mark.parametrize("path,class_name", [(WIDGET, "MonitorWidget"), (MONITOR, "MonitorInterface")])
def test_refresh_preserves_raw_preview_and_only_displays_overlay(path, class_name):
    ns = roi_namespace()
    config = SimpleNamespace(monitor_recognition_roi_enabled=object(), get=lambda item: True)
    overlay = Mock()
    original = Mock()
    size = SimpleNamespace(width=lambda: 344, height=lambda: 194)
    draw = Mock(return_value=overlay)
    ns.update(cfg=config, draw_roi_on_pixmap=draw, QSize=lambda w, h: size,
              Qt=SimpleNamespace(AspectRatioMode=SimpleNamespace(KeepAspectRatio=1),
                                 TransformationMode=SimpleNamespace(SmoothTransformation=1)))
    load_definitions(path, {"_refresh_preview_image"}, ns, class_name)
    store = ns["RecognitionRoiStore"]()
    store.update({"box": [1, 2, 3, 4], "node": "OCR", "phase": "hit"})
    raw_image = object()
    state = SimpleNamespace(_recognition_roi_store=store, _preview_pixmap=original,
                            _current_pil_image=raw_image, _roi_source_size=(1920, 1080),
                            preview_label=Mock(), _reposition_fps_overlay=Mock())
    state.preview_label.size.return_value = size
    ns["_refresh_preview_image"](state)
    assert state._preview_pixmap is original
    assert state._current_pil_image is raw_image
    original.scaled.assert_not_called()
    state.preview_label.setPixmap.assert_called_once_with(overlay.scaled.return_value)
    if path == WIDGET:
        assert draw.call_args.kwargs["source_size"] == (1920, 1080)


@pytest.mark.parametrize("path,class_name,method", [
    (WIDGET, "MonitorWidget", "_stop_monitor_loop"),
    (WIDGET, "MonitorWidget", "_stop_low_power_monitoring"),
    (MONITOR, "MonitorInterface", "_stop_monitor_loop"),
])
def test_monitor_stop_clears_roi_without_calling_runtime(path, class_name, method):
    ns = {"logger": Mock(), "restore_asyncify_logging": Mock(), "restore_qasync_logging": Mock()}
    load_definitions(path, {method}, ns, class_name)
    state = SimpleNamespace(_monitoring_active=True, _monitor_loop_task=None,
                            _low_power_mode=True, _low_power_timer=Mock(),
                            _clear_recognition_roi=Mock())
    ns[method](state)
    assert not state._monitoring_active
    state._clear_recognition_roi.assert_called_once()
