"""Standalone contract tests. No application/SDK imports and no pytest conftest.

Only explicitly selected function ASTs are compiled. Their import hook accepts
two fixed fake maa modules; all other imports fail. These tests never construct
the application's UI/runner or execute a native library.
"""
import ast
import enum
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
UI = "app/view/task_interface/components/Option_Widget_Mixin/ControllerSettingMixin.py"
FINDER = "app/view/task_interface/components/Option_Widget_Mixin/DeviceFinderWidget.py"
FLOW = "app/core/runner/task_flow.py"
MAAFW = "app/core/runner/maafw.py"
HOTKEY = "app/core/utils/hotkey_keycode.py"


def finish(coroutine):
    """Drive only coroutines whose awaits complete immediately (fixed fakes)."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("The fixed fake unexpectedly suspended")


class Capture(enum.IntEnum):
    Null = 0
    ScreenCaptureKit = 1


class Input(enum.IntEnum):
    Null = 0
    GlobalEvent = 1
    PostToPid = 2


class Harness:
    def __init__(self, platform):
        self.imports = []
        self.constructed = []
        self.messages = []
        self.connected = []
        self.saved = []
        self.windows = []

        def controller(*args, **kwargs):
            result = SimpleNamespace(args=args, kwargs=kwargs)
            self.constructed.append(result)
            return result

        self.modules = {
            "maa.controller": SimpleNamespace(
                WlRootsController=controller, MacOSController=controller
            ),
            "maa.define": SimpleNamespace(
                MaaMacOSScreencapMethodEnum=Capture, MaaMacOSInputMethodEnum=Input
            ),
        }
        safe_builtins = {
            "__import__": self.fake_import,
            "str": str, "int": int, "bool": bool, "dict": dict, "list": list,
            "tuple": tuple, "set": set, "isinstance": isinstance, "type": type,
            "getattr": getattr, "hasattr": hasattr, "len": len, "enumerate": enumerate,
            "ValueError": ValueError, "TypeError": TypeError, "Exception": Exception,
        }
        logger = SimpleNamespace(**{
            name: lambda *args, **kwargs: None
            for name in ("info", "error", "warning", "debug")
        })
        self.namespace = {
            "__builtins__": safe_builtins,
            "sys": SimpleNamespace(platform=platform),
            "signalBus": SimpleNamespace(log_output=SimpleNamespace(emit=lambda *v: self.messages.append(v))),
            "logger": logger,
            "Any": object, "Dict": dict,
            "Toolkit": SimpleNamespace(find_desktop_windows=lambda: self.windows),
            "LineEdit": type("LineEdit", (), {}),
            "PathLineEdit": type("PathLineEdit", (), {}),
            "Path": Path,
        }

    def fake_import(self, name, globals=None, locals=None, fromlist=(), level=0):
        self.imports.append(name)
        if name not in self.modules or level:
            raise AssertionError(f"Unexpected import: {name}")
        return self.modules[name]

    def method(self, path, name):
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        selected = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ]
        if len(selected) != 1:
            raise AssertionError(f"Expected one method: {name}")
        node = selected[0]
        node.decorator_list = []
        module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
        exec(compile(module, f"<isolated {name}>", "exec"), self.namespace)
        return self.namespace[name]

    def ui(self, kind, name):
        ui = SimpleNamespace(
            _syncing=False, current_controller_name=name,
            current_controller_type=kind, current_controller_info={},
            current_config={"controller_type": name}, resource_setting_widgets={},
            _auto_save_options=lambda payload: self.saved.append(payload),
        )
        method = self.method(UI, "_on_child_option_changed")
        ui.change = lambda key, value: method(ui, key, value)
        return ui

    def flow(self, kind, name, entry):
        native_connect = self.method(MAAFW, f"connect_{kind}")
        fw = SimpleNamespace(
            _connect_controller=lambda controller, reason: self.connected.append(controller) or True
        )

        async def connect(*args):
            return native_connect(fw, *args)

        setattr(fw, f"connect_{kind}", connect)
        owner = SimpleNamespace(
            maafw=fw, need_stop=False,
            tr=lambda text: text,
            _get_controller_type=lambda raw: kind,
            _get_controller_name=lambda raw: name,
            _get_interface_controller_entry=lambda name: entry,
        )
        return owner


class ControllerContracts(unittest.TestCase):
    def test_wlroots_ui_saved_socket_reaches_sdk_and_shared_lifecycle(self):
        h = Harness("linux")
        ui = h.ui("wlroots", "Linux desktop")
        ui.change("wlroots_socket_path", "/run/user/1000/wayland-1")
        self.assertEqual(h.saved[-1], {"Linux desktop": {"wlr_socket_path": "/run/user/1000/wayland-1"}})
        owner = h.flow("wlroots", "Linux desktop", {"wlroots": {"use_win32_vk_code": True}})
        connected = finish(h.method(FLOW, "_connect_wlroots_controller")(owner, ui.current_config))
        self.assertTrue(connected)
        self.assertEqual(h.constructed[0].args, ("/run/user/1000/wayland-1", True))
        self.assertIs(h.connected[0], h.constructed[0])

    def test_wrong_platform_does_not_import_or_construct_sdk_controller(self):
        for kind in ("wlroots", "macos"):
            h = Harness("win32")
            owner = SimpleNamespace(tr=lambda text: text)
            self.assertFalse(finish(h.method(FLOW, f"_connect_{kind}_controller")(owner, {})))
            args = ("/wayland", False) if kind == "wlroots" else (123, 1, 2)
            self.assertFalse(h.method(MAAFW, f"connect_{kind}")(owner, *args))
            self.assertEqual(h.imports, [])
            self.assertEqual(h.constructed, [])

    def test_wlroots_empty_socket_never_constructs_controller(self):
        h = Harness("linux")
        owner = h.flow("wlroots", "Desktop", {})
        self.assertFalse(finish(h.method(FLOW, "_connect_wlroots_controller")(
            owner, {"controller_type": "Desktop", "Desktop": {"wlr_socket_path": "  "}}
        )))
        self.assertEqual(h.constructed, [])

    def test_macos_ui_values_survive_discovery_and_reach_sdk(self):
        h = Harness("darwin")
        ui = h.ui("macos", "Desktop")
        ui.change("macos_window_id", "77")
        ui.change("macos_input_methods", 2)
        ui.change("macos_screencap_methods", 1)
        owner = h.flow("macos", "Desktop", {})

        async def find(*args):
            return {"window_id": "99", "window_name": "Game", "device_name": "Game(99)"}

        owner._auto_find_macos_window = find
        owner._save_device_to_config = lambda raw, name, found: raw[name].update(found)
        result = finish(h.method(FLOW, "_connect_macos_controller")(owner, ui.current_config))
        self.assertTrue(result)
        self.assertEqual(h.constructed[0].args, (99,))
        self.assertEqual(h.constructed[0].kwargs, {"screencap_method": 1, "input_method": 2})
        self.assertEqual(ui.current_config["Desktop"]["macos_input_methods"], 2)

    def test_macos_interface_defaults_apply_without_visiting_settings(self):
        h = Harness("darwin")
        owner = h.flow("macos", "Desktop", {"macos": {"input": "PostToPid"}})
        async def find(*args):
            return {"window_id": "99"}
        owner._auto_find_macos_window = find
        owner._save_device_to_config = lambda raw, name, found: raw[name].update(found)
        self.assertTrue(finish(h.method(FLOW, "_connect_macos_controller")(
            owner, {"controller_type": "Desktop", "Desktop": {}}
        )))
        self.assertEqual(h.constructed[0].kwargs["input_method"], 2)

    def test_macos_window_filter_excludes_unrelated_windows(self):
        h = Harness("darwin")
        h.windows = [
            SimpleNamespace(hwnd=1, window_name="Unrelated", class_name=""),
            SimpleNamespace(hwnd=2, window_name="Game", class_name=""),
        ]
        owner = SimpleNamespace(
            _get_macos_filter_pattern=lambda name: SimpleNamespace(search=lambda title: title == "Game")
        )
        found = finish(h.method(FLOW, "_auto_find_macos_window")(
            owner, {}, "Desktop", {}
        ))
        self.assertEqual(found["window_id"], "2")

    def test_finder_wrong_platform_does_not_call_toolkit(self):
        h = Harness("win32")
        h.namespace["Toolkit"] = SimpleNamespace(
            find_desktop_windows=lambda: self.fail("Toolkit called on wrong platform")
        )
        emitted = []
        task = SimpleNamespace(
            controller_type="macos",
            signals=SimpleNamespace(finished=SimpleNamespace(emit=lambda *v: emitted.append(v))),
        )
        h.method(FINDER, "run")(task)
        self.assertEqual(emitted, [({}, "macos")])

    def test_macos_retries_discovery_after_configured_launch(self):
        h = Harness("darwin")
        owner = h.flow("macos", "Desktop", {})
        responses = iter((None, {"window_id": "42"}))
        launches = []
        polls = []

        async def find(*args):
            return next(responses)

        async def poll(seconds, message, connect):
            polls.append(seconds)
            return await connect()

        owner._auto_find_macos_window = find
        owner._save_device_to_config = lambda raw, name, found: raw[name].update(found)
        owner._start_process = lambda *args: launches.append(args) or object()
        owner._poll_connect = poll
        raw = {"controller_type": "Desktop", "Desktop": {
            "program_path": "/fixture/game", "program_params": "--fixture", "wait_time": 15
        }}
        self.assertTrue(finish(h.method(FLOW, "_connect_macos_controller")(owner, raw)))
        self.assertEqual(launches, [("/fixture/game", "--fixture")])
        self.assertEqual(polls, [15])
        self.assertEqual(h.constructed[0].args, (42,))

    def test_macos_discovery_preserves_selected_window_id(self):
        h = Harness("darwin")
        h.windows = [
            SimpleNamespace(hwnd=1, window_name="Game", class_name=""),
            SimpleNamespace(hwnd=2, window_name="Game", class_name=""),
        ]
        owner = SimpleNamespace(_get_macos_filter_pattern=lambda name: None)
        found = finish(h.method(FLOW, "_auto_find_macos_window")(
            owner, {}, "Desktop", {"window_id": "2"}
        ))
        self.assertEqual(found["window_id"], "2")

    def test_wlroots_key_mapping_matches_sdk_conversion_flag(self):
        h = Harness("linux")
        resolve = h.method(HOTKEY, "resolve_controller_type")
        for flag, expected in ((False, "WlRoots"), (True, "win32")):
            entry = {"name": "Desktop", "type": "WlRoots", "wlroots": {"use_win32_vk_code": flag}}
            self.assertEqual(resolve({"controller": [entry]}, "Desktop"), expected)

    def test_tooltip_default_alias_uses_description_without_saving(self):
        h = Harness("win32")
        owner = SimpleNamespace(
            tr=lambda text: text,
            _controller_method_detail_text_adb_input=lambda method: f"help:{method}",
        )
        detail = h.method(UI, "_controller_method_detail_text")
        self.assertEqual(detail(owner, "adb_input", "default"), "help:Default")


if __name__ == "__main__":
    unittest.main()
