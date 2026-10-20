"""Source-isolated contracts: never import the runner, Qt, MaaFW or host effects."""
import ast
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json
import math
import shlex
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]


def functions(relative, **bindings):
    """Compile declarations only; all dependency bindings are supplied here."""
    tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    namespace = {"deepcopy": deepcopy, "Path": Path, "json": json, **bindings}
    exec(compile(tree, relative, "exec"), namespace)
    return SimpleNamespace(**namespace)


def runner_methods(*names, **bindings):
    """Extract selected methods; inject native imports as fixed capabilities."""
    tree = ast.parse((ROOT / "app/core/runner/task_flow.py").read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "TaskFlowRunner")
    tree.body = [node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in names]
    class RemoveImports(ast.NodeTransformer):
        def visit_Import(self, node):
            return None
        def visit_ImportFrom(self, node):
            return None
    tree = RemoveImports().visit(tree)
    namespace = {"Path": Path, **bindings}
    exec(compile(tree, "isolated_runner_methods", "exec"), namespace)
    return SimpleNamespace(**namespace)


class PretaskContracts(unittest.TestCase):
    def test_filtered_entries_keep_persisted_index(self):
        helper = functions("app/core/utils/pretask.py")
        interface = {"pretask": [
            {"exec": "first", "controller": ["A"]},
            {"exec": "second", "controller": ["B"]},
        ]}
        entries = helper.visible_pretasks(interface, "B")
        saved = {"pretask_entries": [{"options": {"x": 1}}, {"options": {"x": 2}}]}
        self.assertEqual(entries[0][0], 1)
        self.assertEqual(helper.entry_options(saved, entries[0][0]), {"x": 2})

    def test_form_replacement_preserves_other_entries_and_removes_old_binding(self):
        helper = functions("app/core/utils/pretask.py")
        before = {"pretask_entries": [{"options": {"source": 1}}, {"options": {"other": 2}}]}
        after = helper.replace_entry_options(before, 0, {"target": [{"value": 3}]})
        self.assertEqual(after["pretask_entries"][0]["options"], {"target": [{"value": 3}]})
        self.assertEqual(after["pretask_entries"][1], before["pretask_entries"][1])
        self.assertIn("source", before["pretask_entries"][0]["options"])

    def test_pi_selected_objects_and_bundle_resolution(self):
        helper = functions("app/core/utils/pi_context.py")
        interface = {"version": "r1", "controller": [{"name": "A", "type": "Adb"}],
                     "resource": [{"name": "R", "path": ["resource"]}]}
        env = helper.build_pi_environment(interface, {"controller_type": {"value": "A"}},
                                          {"resource": "R"}, client_version="1")
        self.assertEqual(json.loads(env["PI_CONTROLLER"]), interface["controller"][0])
        self.assertEqual(json.loads(env["PI_RESOURCE"]), interface["resource"][0])
        base = ROOT / "bundle"
        self.assertEqual(helper.resolve_process_executable("{PROJECT_DIR}/bin/tool", base),
                         str(base / "bin" / "tool"))
        self.assertEqual(helper.resolve_process_executable("python", base), "python")

    def test_password_transform_reaches_every_envelope(self):
        helper = functions("app/core/utils/option_secret.py", Mapping=__import__("collections.abc", fromlist=["Mapping"]).Mapping,
                           _CONTAINERS={"resource_options", "controller_options", "global_options", "_binding_active"})
        schema = {"secret": {"inputs": [{"name": "password", "password": True}]}}
        tree = {"pretask_entries": [{"options": {"secret": {"value": {"password": "abc"}}}},
                                    {"options": {"secret": {"value": {"password": "xyz"}}}}]}
        result = helper.transform_option_tree(tree, schema, lambda value: "sealed:" + value)
        self.assertEqual(result["pretask_entries"][1]["options"]["secret"]["value"]["password"], "sealed:xyz")
        self.assertEqual(tree["pretask_entries"][0]["options"]["secret"]["value"]["password"], "abc")

    def test_confirmation_precedes_pretask_and_native_device_work(self):
        tree = ast.parse((ROOT / "app/core/runner/task_flow.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TaskFlowRunner")
        method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_tasks_flow")
        calls = {n.func.attr: n.lineno for n in ast.walk(method)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr in {"_confirm_resource_run_if_needed", "_execute_pretasks", "load_resources", "connect_device"}}
        self.assertLess(calls["_confirm_resource_run_if_needed"], calls["_execute_pretasks"])
        self.assertLess(calls["_execute_pretasks"], calls["load_resources"])
        self.assertLess(calls["load_resources"], calls["connect_device"])
        condition = next(n for n in ast.walk(method) if isinstance(n, ast.If)
                         and "requires_device" in ast.unparse(n.test))
        self.assertIn("self.connect_device", ast.unparse(condition))
        self.assertIn("self.load_resources", ast.unparse(condition))


class FakeProcess:
    def __init__(self, complete):
        self.returncode = None
        self.complete = complete
        self.killed = False
        self.waited = False
        self.drained = False

    async def communicate(self):
        if self.complete:
            self.returncode = 0
        while self.returncode is None:
            await asyncio.sleep(0)
        self.drained = True
        return b"done\n", b""

    def kill(self):
        self.killed = True
        self.returncode = -1

    async def wait(self):
        self.waited = True
        return self.returncode


class ProcessContracts(unittest.IsolatedAsyncioTestCase):
    async def run_fake(self, process, stop):
        calls = []
        async def create(*args, **kwargs):
            calls.append((args, kwargs))
            return process
        fake = SimpleNamespace(create_subprocess_exec=create, subprocess=SimpleNamespace(PIPE="pipe"),
                               create_task=asyncio.create_task, wait=asyncio.wait)
        helper = functions("app/core/runner/pretask_process.py", asyncio=fake)
        result = await helper.run_pretask_process(["FAKE_EXECUTABLE"], cwd=ROOT, env={"PI_VERSION": "1"},
                                                 is_stopping=stop, log=lambda *args: None)
        return result, calls

    async def test_success_drains_output_and_passes_child_environment(self):
        proc = FakeProcess(True)
        result, calls = await self.run_fake(proc, lambda: False)
        self.assertTrue(result)
        self.assertTrue(proc.drained)
        self.assertFalse(proc.killed)
        self.assertEqual(calls[0][1]["env"], {"PI_VERSION": "1"})

    async def test_stop_reaps_child_before_return(self):
        proc = FakeProcess(False)
        checks = iter([False, True])
        result, _ = await self.run_fake(proc, lambda: next(checks, True))
        self.assertFalse(result)
        self.assertTrue(proc.killed and proc.waited and proc.drained)

    async def test_initial_stop_never_creates_process(self):
        result, calls = await self.run_fake(FakeProcess(False), lambda: True)
        self.assertFalse(result)
        self.assertEqual(calls, [])

    async def test_wait_builtin_and_notification_use_supplied_capabilities_only(self):
        helper = functions("app/builtin_tasks/basic_tasks.py", Any=object,
                           datetime=datetime, timedelta=timedelta, math=math)
        events = []
        async def sleep(seconds):
            events.append(seconds)
            return True
        context = SimpleNamespace(log=lambda *a: None, tr=lambda value: value, sleep=sleep)
        self.assertTrue(await helper.execute_wait_duration(context, {"duration": {"value": {"seconds": 2.5}}}))
        self.assertEqual(events, [2.5])
        self.assertFalse(await helper.execute_wait_duration(context, {"duration": {"value": {"seconds": float("inf")}}}))
        notices = []
        context.notify_external = lambda *args: notices.append(args)
        self.assertTrue(await helper.execute_external_notification(context, {"external_notice": {"value": {"text": "hello"}}}))
        self.assertEqual(notices, [("MAH", "hello", None)])

    async def test_builtin_screenshot_ignores_global_notice_preference(self):
        captured = []
        async def capture():
            captured.append(True)
            return "fake pixels"
        methods = runner_methods("_capture_screenshot_bytes", "_get_notice_screenshot_bytes",
                                 cfg=SimpleNamespace(notice_send_screenshot="flag", get=lambda _: False),
                                 _ndarray_to_png_bytes=lambda image: b"png")
        holder = SimpleNamespace(maafw=SimpleNamespace(controller=object(), screencap_test=capture))
        holder._capture_screenshot_bytes = methods._capture_screenshot_bytes.__get__(holder)
        self.assertIsNone(await methods._get_notice_screenshot_bytes(holder))
        helper = functions("app/builtin_tasks/basic_tasks.py", Any=object, datetime=datetime, math=math)
        notices = []
        context = SimpleNamespace(tr=lambda text: text, log=lambda *args: None,
                                  capture_screenshot=holder._capture_screenshot_bytes,
                                  notify_external=lambda *args: notices.append(args))
        for choice, expected in [("Yes", b"png"), ("No", None)]:
            await helper.execute_external_notification(context, {"include_screenshot": {"value": choice}})
            self.assertEqual(notices[-1][2], expected)
        self.assertEqual(captured, [True])
        catalog = functions("app/core/builtin_tasks.py", _switch_enabled=helper._switch_enabled,
                            builtin_options=lambda _key, tree: tree)
        # functions() defines builtin_options too; supply its fixed catalog dependency.
        catalog.requires_device.__globals__["builtin_options"] = lambda _key, tree: tree
        task = SimpleNamespace(is_builtin_task=lambda: True, builtin_key="external_notification",
                               task_option={"include_screenshot": {"value": "No"}})
        self.assertFalse(catalog.requires_device(task))
        task.task_option["include_screenshot"]["value"] = "Yes"
        self.assertTrue(catalog.requires_device(task))

    async def test_windows_launch_arguments_reach_both_fake_process_branches(self):
        helper = functions("app/builtin_tasks/basic_tasks.py", Any=object,
                           datetime=datetime, math=math, sys=SimpleNamespace(platform="win32"), shlex=shlex)
        cases = [
            ('"C:\\Program Files\\demo.txt"', ["C:\\Program Files\\demo.txt"]),
            ('--name="hello world" ""', ["--name=hello world", ""]),
            ('"C:\\Program Files\\\\"', ["C:\\Program Files\\"]),
            ('"a\\"b" plain\\tail', ['a"b', "plain\\tail"]),
            ('"a""b"', ['a"b']),
        ]
        for raw, expected in cases:
            self.assertEqual(helper._parse_args(raw), expected)
        pi = functions("app/core/utils/pi_context.py")
        methods = runner_methods("_builtin_start_process",
                                 resolve_process_executable=pi.resolve_process_executable,
                                 os=SimpleNamespace(environ={}),
                                 signalBus=SimpleNamespace(log_output=SimpleNamespace(emit=lambda *args: None)))
        calls = []
        async def owned(command, **kwargs):
            calls.append(command)
            return True
        holder = SimpleNamespace(need_stop=False, bundle_path=str(ROOT), _pi_environment=lambda: {},
                                 _run_owned_process=owned,
                                 _start_process=lambda executable, args: calls.append([executable, *args]))
        context = SimpleNamespace(start_process=methods._builtin_start_process.__get__(holder),
                                  is_stopping=lambda: False)
        for choice in ["Yes", "No"]:
            result = await helper.execute_launch_program(context, {
                "program": {"value": {"path": "fake.exe", "args": cases[1][0]}},
                "wait_process": {"value": choice}})
            self.assertTrue(result["success"])
            self.assertEqual(calls[-1], ["fake.exe", *cases[1][1]])


class AgentContextContracts(unittest.TestCase):
    def test_first_plugin_and_changed_bundle_refresh_common_agent_context(self):
        pi = functions("app/core/utils/pi_context.py")
        methods = runner_methods("_pi_environment", "_apply_agent_and_custom_components",
                                 _CONTROLLER_="Controller", _RESOURCE_="Resource", __version__="test",
                                 build_pi_environment=pi.build_pi_environment,
                                 Library=SimpleNamespace(version=lambda: "fixed"),
                                 MaaFW=SimpleNamespace(_coerce_timeout_seconds=lambda value: value),
                                 signalBus=SimpleNamespace(log_output=SimpleNamespace(emit=lambda *args: None)))
        tasks = {}
        service = SimpleNamespace(get_task=tasks.get, builtin_language="en_us")
        holder = SimpleNamespace(task_service=service, maafw=SimpleNamespace(), tr=lambda text: text)
        holder._pi_environment = methods._pi_environment.__get__(holder)
        for bundle in ["A", "B"]:
            holder.bundle_path = str(ROOT / bundle)
            service.interface = service.resource_interface = {
                "agent": {"child_exec": "{PROJECT_DIR}/agent.exe"},
                "controller": [{"name": bundle + " Controller"}],
                "resource": [{"name": bundle + " Resource"}],
            }
            tasks["Controller"] = SimpleNamespace(task_option={"controller_type": bundle + " Controller"})
            tasks["Resource"] = SimpleNamespace(task_option={"resource": bundle + " Resource"})
            self.assertTrue(methods._apply_agent_and_custom_components(holder, tasks["Controller"].task_option))
            self.assertEqual(holder.maafw.project_dir, (ROOT / bundle).resolve())
            self.assertEqual(json.loads(holder.maafw.pi_environment["PI_CONTROLLER"])["name"], bundle + " Controller")
            self.assertEqual(json.loads(holder.maafw.pi_environment["PI_RESOURCE"])["name"], bundle + " Resource")
            self.assertEqual(pi.resolve_process_executable(holder.maafw.agent_data_raw["child_exec"],
                                                          holder.maafw.project_dir),
                             str(ROOT / bundle / "agent.exe"))
        source = ast.parse((ROOT / "app/core/runner/task_flow.py").read_text(encoding="utf-8"))
        cls = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "TaskFlowRunner")
        for name in ["run_tasks_flow", "run_pipeline_entry"]:
            method = next(node for node in cls.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
            self.assertIn("self._apply_agent_and_custom_components(", ast.unparse(method))
