"""
MFW-ChainFlow Assistant
MFW-ChainFlow Assistant MaaFW核心
原作者: MaaXYZ
地址: https://github.com/MaaXYZ/MaaDebugger
修改:overflow65537
"""

import json
import os
import re
import sys
import importlib.util
from contextlib import contextmanager
from concurrent.futures import Future
from enum import Enum
from typing import List, Dict
import subprocess
import threading
import time
from pathlib import Path
import numpy
from asyncify import asyncify

import maa
from maa.context import Context, ContextEventSink
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

from maa.controller import (
    AdbController,
    Win32Controller,
    PlayCoverController,
    GamepadController,
)
from maa.tasker import Tasker
from maa.agent_client import AgentClient
from maa.resource import Resource
from maa.toolkit import Toolkit, AdbDevice, DesktopWindow
from maa.define import (
    MaaAdbScreencapMethodEnum,
    MaaAdbInputMethodEnum,
    MaaWin32InputMethodEnum,
    MaaWin32ScreencapMethodEnum,
    MaaGamepadTypeEnum,
)
from PySide6.QtCore import QObject, Signal

from app.utils.logger import logger
from app.utils.screencap_lock import capture_image, screencap_guard


def _resolve_toolkit_runtime_dir() -> Path:
    if not getattr(sys, "frozen", False):
        return Path("./")

    app_dir = Path(sys.executable).resolve().parent
    toolkit_file_names = (
        "MaaToolkit.dll",
        "libMaaToolkit.so",
        "libMaaToolkit.dylib",
    )

    candidates: List[Path] = [
        app_dir / "_internal" / "maa" / "bin",
        app_dir / "maa" / "bin",
        app_dir,
    ]

    for candidate in candidates:
        if candidate.is_dir() and any(
            (candidate / file_name).exists() for file_name in toolkit_file_names
        ):
            return candidate

    return app_dir


def _resolve_toolkit_user_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


# 以下代码引用自 MaaDebugger 项目的 ./src/MaaDebugger/maafw/__init__.py 文件，用于生成maafw实例
class MaaFWError(Enum):
    RESOURCE_OR_CONTROLLER_NOT_INITIALIZED = 1
    AGENT_CONNECTION_FAILED = 2
    TASKER_NOT_INITIALIZED = 3
    AGENT_CONFIG_MISSING = 4
    AGENT_CONFIG_EMPTY_LIST = 5
    AGENT_CONFIG_INVALID = 6
    AGENT_CHILD_EXEC_MISSING = 7
    AGENT_START_FAILED = 8
    AGENT_CONNECTION_TIMEOUT = 9


from maa.controller import ControllerEventSink, Controller, NotificationType
from maa.resource import ResourceEventSink, Resource
from maa.tasker import TaskerEventSink, Tasker
from maa.context import ContextEventSink, Context

from app.common.signal_bus import signalBus
from app.common.config import cfg
from app.core.runner.recognition_roi import (
    extract_node_recognition_roi,
    extract_recognition_box,
)


class MaaContextSink(ContextEventSink):
    def on_raw_notification(self, context: Context, msg: str, details: dict):
        if msg == "Node.PipelineNode.Starting":
            logger.info(
                "当前 Pipeline 节点: %s (task_id=%s, node_id=%s)",
                details.get("name", ""),
                details.get("task_id", ""),
                details.get("node_id", ""),
            )

        focus_entry = (details.get("focus") or {}).get(msg)
        if not focus_entry:
            return

        # 兼容两种格式：
        # 旧格式 (str): "focus": { "Node.Action.Starting": "{name} 开始执行" }
        # 新格式 (dict): "focus": { "Node.Action.Starting": { "content": "{name} 开始执行", "display": "toast" } }
        if isinstance(focus_entry, str):
            content = focus_entry
            display = ["log"]
        elif isinstance(focus_entry, dict):
            content = focus_entry.get("content", "")
            raw_display = focus_entry.get("display", "log")
            if isinstance(raw_display, list):
                display = raw_display
            else:
                display = [raw_display]
        else:
            return

        if not content:
            return

        # 替换占位符
        content = content.replace("{name}", details.get("name", ""))
        content = content.replace("{task_id}", str(details.get("task_id", "")))
        content = content.replace("{list}", details.get("list", ""))

        # 兼容部分资源中使用的 $xxx 占位写法，避免未替换键直接显示到 UI
        label_value = details.get("label", details.get("name", ""))
        content = content.replace("$label", str(label_value or ""))
        content = content.replace("$name", str(details.get("name", "") or ""))
        content = content.replace("$task_id", str(details.get("task_id", "") or ""))
        content = content.replace("$list", str(details.get("list", "") or ""))

        signalBus.callback.emit({"name": "context", "details": content, "display": display})

        if msg == "Node.Recognition.Succeeded":
            if details.get("Abort", False):
                signalBus.callback.emit({"name": "abort"})
            if details.get("Notice", False):
                pass

    def on_node_next_list(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodeNextListDetail,
    ):
        pass

    def on_node_action(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodeActionDetail,
    ):
        pass

    def on_node_recognition(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodeRecognitionDetail,
    ):
        if not cfg.get(cfg.monitor_recognition_roi_enabled):
            return

        if noti_type == NotificationType.Starting:
            box = extract_node_recognition_roi(context, detail.name)
            if not box:
                signalBus.callback.emit(
                    {"name": "recognition_roi", "clear": True, "node": detail.name}
                )
                return
            signalBus.callback.emit(
                {
                    "name": "recognition_roi",
                    "phase": "recognizing",
                    "node": detail.name,
                    "box": list(box),
                }
            )
            return

        if noti_type == NotificationType.Failed:
            signalBus.callback.emit(
                {
                    "name": "recognition_roi",
                    "clear": True,
                    "node": detail.name,
                }
            )
            return

        if noti_type != NotificationType.Succeeded:
            return

        reco_detail = None
        try:
            reco_detail = context.tasker.get_recognition_detail(detail.reco_id)
        except Exception as exc:
            logger.debug("获取识别详情失败 reco_id=%s: %s", detail.reco_id, exc)

        box = extract_recognition_box(reco_detail)
        if not box:
            signalBus.callback.emit(
                {"name": "recognition_roi", "clear": True, "node": detail.name}
            )
            return

        algorithm = getattr(reco_detail, "algorithm", "") if reco_detail else ""
        signalBus.callback.emit(
            {
                "name": "recognition_roi",
                "phase": "hit",
                "node": detail.name,
                "reco_id": detail.reco_id,
                "box": list(box),
                "algorithm": algorithm,
            }
        )


class MaaControllerEventSink(ControllerEventSink):
    def on_raw_notification(self, controller: Controller, msg: str, details: dict):
        pass

    def on_controller_action(
        self,
        controller: Controller,
        noti_type: NotificationType,
        detail: ControllerEventSink.ControllerActionDetail,
    ):
        # signalBus.callback.emit({"name": "controller", "status": noti_type.value})
        pass


class MaaResourceEventSink(ResourceEventSink):
    def on_raw_notification(self, resource: Resource, msg: str, details: dict):
        pass

    def on_resource_loading(
        self,
        resource: Resource,
        noti_type: NotificationType,
        detail: ResourceEventSink.ResourceLoadingDetail,
    ):
        signalBus.callback.emit({"name": "resource", "status": noti_type.value})


class MaaTaskerEventSink(TaskerEventSink):
    def on_raw_notification(self, tasker: Tasker, msg: str, details: dict):
        pass

    def on_tasker_task(
        self,
        tasker: Tasker,
        noti_type: NotificationType,
        detail: TaskerEventSink.TaskerTaskDetail,
    ):
        signalBus.callback.emit(
            {"name": "task", "task": detail.entry, "status": noti_type.value}
        )


maa_context_sink = MaaContextSink()
maa_controller_sink = MaaControllerEventSink()
maa_resource_sink = MaaResourceEventSink()
maa_tasker_sink = MaaTaskerEventSink()


class MaaFW(QObject):

    resource: Resource | None
    controller: Controller | None
    tasker: Tasker | None
    agent: AgentClient | None

    agent_thread: subprocess.Popen | None
    agent_output_thread: threading.Thread | None

    maa_controller_sink: MaaControllerEventSink | None
    maa_context_sink: MaaContextSink | None
    maa_resource_sink: MaaResourceEventSink | None
    maa_tasker_sink: MaaTaskerEventSink | None

    custom_info = Signal(int)
    agent_info = Signal(str)

    # 超时后仍未停止的 agent 进程最长等待时间
    AGENT_TERMINATE_TIMEOUT_SECONDS: float = 5.0
    DEFAULT_AGENT_CONNECT_TIMEOUT_SECONDS: int = 30
    TASKER_IDLE_TIMEOUT_SECONDS: float = 30.0
    TASKER_IDLE_POLL_INTERVAL_SECONDS: float = 0.05

    def __init__(
        self,
        maa_controller_sink: MaaControllerEventSink | None = None,
        maa_context_sink: MaaContextSink | None = None,
        maa_resource_sink: MaaResourceEventSink | None = None,
        maa_tasker_sink: MaaTaskerEventSink | None = None,
    ):
        # 确保正确初始化 QObject 基类，避免 Qt 运行时错误
        super().__init__()

        runtime_dir = _resolve_toolkit_runtime_dir()
        user_dir = _resolve_toolkit_user_dir()
        Toolkit.init_option(str(user_dir))
        logger.info(f"MaaToolkit runtime dir: {runtime_dir}")
        logger.info(f"MaaToolkit user dir: {user_dir}")
        self.resource = None
        self.controller = None
        self.tasker = None

        # 这里传入的是 Sink 类，需要在此处实例化，避免把类对象/descriptor 直接交给底层 C 接口
        self.maa_controller_sink = maa_controller_sink
        self.maa_context_sink = maa_context_sink
        self.maa_resource_sink = maa_resource_sink
        self.maa_tasker_sink = maa_tasker_sink

        self.agent = None
        self.agent_thread = None
        self.agent_output_thread = None

        self.agent_data_raw = None
        self.project_dir = Path.cwd()
        self.pi_environment = {}
        self.agent_connection_timeout_seconds: int | None = None
        self._last_agent_connect_timeout_seconds: int | None = None
        # 控制是否需要向 UI 报告自定义对象注册情况
        self.need_register_report: bool = False
        # 记录最近一次自定义对象加载的成功/失败情况
        self.custom_load_report: Dict[str, Dict[str, List]] = {
            "actions": {"success": [], "failed": []},
            "recognitions": {"success": [], "failed": []},
        }
        # 记录添加到 sys.path 的路径，用于后续清理
        self._custom_sys_paths: List[str] = []
        # 记录上次加载的 custom_root，用于清理模块缓存
        self._last_custom_root: Path | None = None
        self._lifecycle_lock = threading.RLock()
        self._cleanup_condition = threading.Condition()
        self._cleanup_in_progress = False
        self._cleanup_future: Future | None = None
        self._shutdown_requested = False

    @contextmanager
    def _lifecycle_operation(self):
        """Serialize native initialization and capture with runtime cleanup."""
        while True:
            with self._cleanup_condition:
                while self._cleanup_in_progress:
                    self._cleanup_condition.wait()
            self._lifecycle_lock.acquire()
            with self._cleanup_condition:
                if not self._cleanup_in_progress:
                    break
            self._lifecycle_lock.release()
        try:
            if self._shutdown_requested:
                raise RuntimeError("MaaFW is shutting down")
            yield
        finally:
            self._lifecycle_lock.release()

    def load_custom_objects(self, custom_config_path: str | Path) -> bool:
        with self._lifecycle_operation():
            return self._load_custom_objects(custom_config_path)

    def _load_custom_objects(self, custom_config_path: str | Path) -> bool:
        """
        从 custom.json 加载并注册自定义动作/识别器。

        :param custom_config_path: custom.json 文件路径或包含它的目录
        :return: 是否成功加载到至少一个自定义对象
        """
        project_dir = Path.cwd()
        config_path = Path(
            str(custom_config_path).replace("{PROJECT_DIR}", str(project_dir))
        )
        if config_path.is_dir():
            config_path = config_path / "custom.json"

        if not config_path.exists():
            logger.warning(f"自定义配置文件 {config_path} 不存在")
            return False
        if not config_path.is_file():
            logger.warning(f"自定义配置路径 {config_path} 不是文件")
            return False

        try:
            with config_path.open("r", encoding="utf-8") as fp:
                custom_config: Dict[str, Dict] = json.load(fp)
        except Exception as exc:
            logger.error(f"读取自定义配置失败: {exc}")
            return False

        custom_root = config_path.parent.resolve()
        resource = self._init_resource()
        loaded_any = False
        self.custom_load_report = {
            "actions": {"success": [], "failed": []},
            "recognitions": {"success": [], "failed": []},
        }

        # 清理之前加载的模块：移除所有与之前 custom_root 相关的模块
        # 包括主模块、子模块和顶级包模块（如 action, Recognition）
        if hasattr(self, "_last_custom_root") and self._last_custom_root:
            modules_to_remove = []
            for module_key in list(sys.modules.keys()):
                # 移除所有以文件路径为key的模块
                if isinstance(module_key, str) and (
                    module_key.startswith(str(self._last_custom_root))
                    or (
                        os.path.isabs(module_key)
                        and Path(module_key).is_relative_to(self._last_custom_root)
                    )
                ):
                    modules_to_remove.append(module_key)
                # 检查模块的 __file__ 或 __path__ 是否在旧的 custom_root 下
                elif isinstance(module_key, str):
                    try:
                        module = sys.modules.get(module_key)
                        if not module:
                            continue

                        # 检查普通模块的 __file__
                        if hasattr(module, "__file__") and module.__file__:
                            try:
                                if (
                                    Path(module.__file__)
                                    .resolve()
                                    .is_relative_to(self._last_custom_root)
                                ):
                                    modules_to_remove.append(module_key)
                                    continue
                            except (ValueError, OSError):
                                pass

                        # 检查包模块的 __path__
                        if hasattr(module, "__path__"):
                            try:
                                for path_entry in module.__path__:
                                    if (
                                        Path(path_entry)
                                        .resolve()
                                        .is_relative_to(self._last_custom_root)
                                    ):
                                        modules_to_remove.append(module_key)
                                        break
                            except (ValueError, OSError):
                                pass
                    except Exception:
                        pass

            for module_key in set(modules_to_remove):
                try:
                    del sys.modules[module_key]
                    logger.debug(f"已清理模块缓存: {module_key}")
                except KeyError:
                    pass

        # 清理之前添加的 sys.path 条目（如果存在）
        for path in self._custom_sys_paths:
            if path in sys.path:
                sys.path.remove(path)
                logger.debug(f"已从 sys.path 移除: {path}")
        self._custom_sys_paths.clear()

        # 记录当前 custom_root，用于下次清理
        self._last_custom_root = custom_root

        # 将custom_root的父目录添加到sys.path，以便模块可以使用绝对导入
        # 例如：from MPAcustom.action.tool.LoadSetting 需要 MPAcustom 的父目录在 sys.path 中
        # 同时也要添加custom_root本身，以便相对导入也能工作
        custom_root_parent = str(custom_root.parent)
        custom_root_str = str(custom_root)

        # 添加父目录到sys.path（用于绝对导入，如 from MPAcustom.xxx）
        if custom_root_parent not in sys.path:
            sys.path.insert(0, custom_root_parent)
            self._custom_sys_paths.append(custom_root_parent)
            logger.debug(f"已将父目录 {custom_root_parent} 添加到 sys.path")

        # 添加custom_root本身到sys.path（用于相对导入）
        if custom_root_str not in sys.path:
            sys.path.insert(0, custom_root_str)
            self._custom_sys_paths.append(custom_root_str)
            logger.debug(f"已将 {custom_root_str} 添加到 sys.path")

        def _get_bucket(type_name: str) -> str | None:
            return {"action": "actions", "recognition": "recognitions"}.get(type_name)

        def _record_success(type_name: str, name: str):
            bucket = _get_bucket(type_name)
            if bucket:
                self.custom_load_report[bucket]["success"].append(name)

        def _record_failure(
            type_name: str, name: str, reason: str, level: str = "warning"
        ):
            bucket = _get_bucket(type_name)
            if bucket:
                self.custom_load_report[bucket]["failed"].append(
                    {"name": name, "reason": reason, "level": level}
                )

        for custom_name, custom in custom_config.items():
            custom_type: str = (custom.get("type") or "").strip()
            custom_class_name: str = custom.get("class") or ""
            custom_file_path: str = custom.get("file_path") or ""

            if not all([custom_type, custom_name, custom_class_name, custom_file_path]):
                reason = f"配置项 {custom} 缺少必要信息，跳过"
                logger.warning(reason)
                _record_failure(custom_type, custom_name, reason)
                continue

            # 处理占位符与相对路径
            custom_file_path = custom_file_path.replace(
                "{custom_path}", str(custom_root)
            )
            custom_file_path = custom_file_path.replace(
                "{PROJECT_DIR}", str(project_dir)
            )
            if not os.path.isabs(custom_file_path):
                custom_file_path = os.path.join(custom_root, custom_file_path)
            custom_file_path = os.path.abspath(custom_file_path)

            if not os.path.isfile(custom_file_path):
                reason = f"自定义脚本 {custom_file_path} 不存在，跳过 {custom_name}"
                logger.warning(reason)
                _record_failure(custom_type, custom_name, reason)
                continue

            module_name = Path(custom_file_path).stem
            module_key = str(custom_file_path)

            # 如果该文件路径的模块已存在，先移除（可能是之前加载的）
            if module_key in sys.modules:
                logger.debug(f"移除已存在的模块缓存: {module_key}")
                del sys.modules[module_key]

            # 计算模块的包名，用于支持相对导入
            # 将 custom_root.name 作为包名，这样 from .action.Fishing 可以工作
            custom_root_name = custom_root.name
            try:
                file_path_obj = Path(custom_file_path).resolve()
                custom_root_obj = custom_root.resolve()
                if file_path_obj.is_relative_to(custom_root_obj):
                    relative_path = file_path_obj.relative_to(custom_root_obj)
                    if len(relative_path.parts) > 1:
                        # 文件在子目录中
                        package_parts = [custom_root_name] + list(
                            relative_path.parts[:-1]
                        )
                        package_name = ".".join(package_parts)
                    else:
                        # 文件在根目录
                        package_name = custom_root_name
                else:
                    package_name = custom_root_name
            except (ValueError, AttributeError):
                package_name = custom_root_name

            spec = importlib.util.spec_from_file_location(module_name, custom_file_path)
            if spec is None or spec.loader is None:
                reason = f"无法获取模块 {module_name} 的 spec，跳过加载"
                logger.error(reason)
                _record_failure(custom_type, custom_name, reason, level="error")
                continue

            try:
                module = importlib.util.module_from_spec(spec)
                # 设置 __package__ 以支持相对导入（from .action.Fishing）
                # 绝对导入（from action.Fishing）通过 sys.path 自动支持
                module.__package__ = package_name

                # 使用文件路径作为key存储到sys.modules，避免同名模块冲突
                sys.modules[module_key] = module
                spec.loader.exec_module(module)  # type: ignore[arg-type]

                class_obj = getattr(module, custom_class_name, None)
                if class_obj is None:
                    reason = f"模块 {module_name} 中未找到类 {custom_class_name}，跳过"
                    logger.error(reason)
                    _record_failure(custom_type, custom_name, reason, level="error")
                    continue
                instance = class_obj()
            except Exception as exc:
                # 使用 logger.exception 自动记录完整的堆栈信息
                reason = f"加载自定义对象 {custom_name} 失败: {exc}"
                logger.exception(f"加载自定义对象 {custom_name} 失败")
                _record_failure(custom_type, custom_name, reason, level="error")
                continue

            if custom_type == "action":
                if not isinstance(instance, CustomAction):
                    reason = f"{custom_name} 不是 CustomAction 子类，跳过"
                    logger.warning(reason)
                    _record_failure(custom_type, custom_name, reason)
                    continue
                if resource.register_custom_action(custom_name, instance):
                    loaded_any = True
                    _record_success(custom_type, custom_name)
                else:
                    reason = f"自定义动作 {custom_name} 注册失败"
                    logger.warning(reason)
                    _record_failure(custom_type, custom_name, reason)
            elif custom_type == "recognition":
                if not isinstance(instance, CustomRecognition):
                    reason = f"{custom_name} 不是 CustomRecognition 子类，跳过"
                    logger.warning(reason)
                    _record_failure(custom_type, custom_name, reason)
                    continue
                if resource.register_custom_recognition(custom_name, instance):
                    loaded_any = True
                    _record_success(custom_type, custom_name)
                else:
                    reason = f"自定义识别器 {custom_name} 注册失败"
                    logger.warning(reason)
                    _record_failure(custom_type, custom_name, reason)
            else:
                logger.warning(f"未知的自定义类型 {custom_type}，跳过 {custom_name}")

        actions_success = self.custom_load_report["actions"]["success"]
        recognitions_success = self.custom_load_report["recognitions"]["success"]
        actions_failed = self.custom_load_report["actions"]["failed"]
        recognitions_failed = self.custom_load_report["recognitions"]["failed"]

        if actions_success:
            logger.info(f"成功加载自定义动作: {', '.join(actions_success)}")
        if recognitions_success:
            logger.info(f"成功加载自定义识别器: {', '.join(recognitions_success)}")

        if actions_failed:
            for item in actions_failed:
                logger.warning(f"自定义动作 {item['name']} 加载失败: {item['reason']}")
        if recognitions_failed:
            for item in recognitions_failed:
                logger.warning(f"自定义识别器 {item['name']} 加载失败: {item['reason']}")

        return loaded_any

    @staticmethod
    @asyncify
    def detect_adb() -> List[AdbDevice]:
        return Toolkit.find_adb_devices()

    @staticmethod
    @asyncify
    def detect_win32hwnd(window_regex: str) -> List[DesktopWindow]:
        windows = Toolkit.find_desktop_windows()
        return [win for win in windows if re.search(window_regex, win.window_name)]

    @asyncify
    def connect_adb(
        self,
        adb_path: str,
        address: str,
        screencap_method: int = 0,
        input_method: int = 0,
        config: Dict = {},
    ) -> bool:
        screencap_method = MaaAdbScreencapMethodEnum(screencap_method)

        input_method = MaaAdbInputMethodEnum(input_method)

        controller = AdbController(
            adb_path, address, screencap_method, input_method, config
        )
        return self._connect_controller(controller, f"Failed to connect {adb_path} {address}")

    @asyncify
    def connect_win32hwnd(
        self,
        hwnd: int,
        screencap_method: int = MaaWin32ScreencapMethodEnum.DXGI_DesktopDup,
        mouse_method: int = MaaWin32InputMethodEnum.Seize,
        keyboard_method: int = MaaWin32InputMethodEnum.Seize,
    ) -> bool:
        screencap_method = (
            screencap_method or MaaWin32ScreencapMethodEnum.DXGI_DesktopDup
        )
        mouse_method = mouse_method or MaaWin32InputMethodEnum.Seize
        keyboard_method = keyboard_method or MaaWin32InputMethodEnum.Seize
        controller = Win32Controller(
            hwnd,
            screencap_method=screencap_method,
            mouse_method=mouse_method,
            keyboard_method=keyboard_method,
        )
        return self._connect_controller(controller, f"Failed to connect {hwnd}")

    @asyncify
    def connect_playcover(self, address: str, uuid: str) -> bool:
        controller = PlayCoverController(address, uuid)
        return self._connect_controller(controller, f"Failed to connect {address} {uuid}")

    @asyncify
    def connect_gamepad(
        self,
        hwnd: int,
        gamepad_type: int = MaaGamepadTypeEnum.Xbox360,
        screencap_method: int = MaaWin32ScreencapMethodEnum.DXGI_DesktopDup,
    ) -> bool:
        controller = GamepadController(hwnd, gamepad_type, screencap_method)
        return self._connect_controller(controller, f"Failed to connect {hwnd} {gamepad_type}")

    @asyncify
    def connect_wlroots(self, wlr_socket_path: str, use_win32_vk_code: bool = False) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        from maa.controller import WlRootsController

        controller = WlRootsController(wlr_socket_path, use_win32_vk_code)
        return self._connect_controller(controller, f"Failed to connect {wlr_socket_path}")

    @asyncify
    def connect_macos(self, hwnd: int, screencap_method: int = 1, input_method: int = 1) -> bool:
        if sys.platform != "darwin":
            return False
        from maa.controller import MacOSController

        controller = MacOSController(
            hwnd, screencap_method=screencap_method, input_method=input_method
        )
        return self._connect_controller(controller, f"Failed to connect {hwnd}")

    @staticmethod
    def _deactivate_controller(controller: Controller) -> None:
        with screencap_guard():
            if not controller.post_inactive().wait().succeeded:
                raise RuntimeError("Controller deactivation failed; runtime objects are retained")

    def _connect_controller(self, controller: Controller, failure_message: str) -> bool:
        with self._lifecycle_operation():
            if self.maa_controller_sink:
                controller.add_sink(self.maa_controller_sink)
            try:
                connected = controller.post_connection().wait().succeeded
                if not connected:
                    logger.error(failure_message)
                    return False
                with screencap_guard():
                    previous = self.controller
                    if previous is not None and previous is not controller:
                        self._deactivate_controller(previous)
                    self.controller = controller
                return True
            finally:
                if self.controller is not controller:
                    self._deactivate_controller(controller)

    def _init_resource(self) -> Resource:
        if self.resource is None:
            self.resource = Resource()
            if self.maa_resource_sink:
                self.resource.add_sink(self.maa_resource_sink)
        return self.resource

    def _init_tasker(self) -> Tasker:
        if self.tasker is None:
            self.tasker = Tasker()
            if self.maa_context_sink:
                self.tasker.add_context_sink(self.maa_context_sink)

            if self.maa_tasker_sink:
                self.tasker.add_sink(self.maa_tasker_sink)
        if not self.resource or not self.controller:
            raise RuntimeError("Resource 与 Controller 必须先初始化再初始化 Tasker")
        self.tasker.bind(self.resource, self.controller)
        return self.tasker

    @staticmethod
    def _coerce_timeout_seconds(value) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def _resolve_agent_connect_timeout_ms(self, agent_data: dict) -> int | None:
        """Controller seconds override agent seconds; negative means unlimited."""
        for value in (self.agent_connection_timeout_seconds, agent_data.get("timeout")):
            seconds = self._coerce_timeout_seconds(value)
            if seconds is None or seconds == 0:
                continue
            if seconds < 0:
                return None
            return seconds * 1000
        return self.DEFAULT_AGENT_CONNECT_TIMEOUT_SECONDS * 1000

    def _init_agent(self, agent_data_raw: dict | list) -> bool:
        if not (self.resource and self.controller):
            raise RuntimeError("agent 初始化前必须存在 resource/controller")
        if not self.tasker:
            self.tasker = self._init_tasker()
        if self.agent is not None:
            return bool(self.agent.connected)

        self.agent = AgentClient()
        self.agent.register_sink(self.resource, self.controller, self.tasker)
        self.agent.bind(self.resource)

        if isinstance(agent_data_raw, list):
            if agent_data_raw:
                agent_data = agent_data_raw[0]
            else:
                logger.warning("agent 配置为空列表")
                self._send_custom_info(MaaFWError.AGENT_CONFIG_EMPTY_LIST)
                return False
        else:
            agent_data = agent_data_raw
        if agent_data is None or agent_data == {}:
            logger.warning("未找到agent配置")
            self._send_custom_info(MaaFWError.AGENT_CONFIG_MISSING)
            return False
        if not isinstance(agent_data, dict):
            logger.warning("agent 配置不是字典或首项字典列表")
            self._send_custom_info(MaaFWError.AGENT_CONFIG_INVALID)
            return False

        child_exec = agent_data.get("child_exec", "")
        if not child_exec:
            logger.warning("agent 配置缺少 child_exec，无法启动")
            self._send_custom_info(MaaFWError.AGENT_CHILD_EXEC_MISSING)
            return False

        socket_id = self.agent.identifier
        if callable(socket_id):
            socket_id = socket_id() or "maafw_socket_id"
        elif socket_id is None:
            socket_id = "maafw_socket_id"
        socket_id = str(socket_id)
        child_args = agent_data.get("child_args", [])
        from app.core.utils.pi_context import resolve_process_executable
        project_dir = Path(self.project_dir).resolve()
        child_exec = resolve_process_executable(child_exec, project_dir)
        child_args = [
            arg.replace("{PROJECT_DIR}", str(project_dir)) for arg in child_args
        ]
        agent_process: subprocess.Popen | None = None
        import os
        import sys

        child_exec_name = Path(child_exec).name.lower()
        is_python_exec = "python" in child_exec_name

        start_cmd = [child_exec, *child_args, socket_id]
        if is_python_exec:
            # 对 Python 子进程强制无缓冲和 UTF-8，避免日志延迟与乱码。
            start_cmd = [child_exec, "-u", "-X", "utf8", *child_args, socket_id]
        logger.debug(f"启动agent命令: {start_cmd}")

        if is_python_exec:
            encoding = "utf-8"
        else:
            # 使用 sys.frozen 判断是否打包（PyInstaller 标准方式）
            is_packed = getattr(sys, "frozen", False)
            encoding = "utf-8" if is_packed else "gbk"

        runtime_env = os.environ.copy()
        runtime_env.update(self.pi_environment)
        if is_python_exec:
            runtime_env["PYTHONUNBUFFERED"] = "1"
            runtime_env["PYTHONIOENCODING"] = "utf-8"
            runtime_env["PYTHONUTF8"] = "1"

        internal_dir = Path.cwd() / "_internal"
        if internal_dir.exists():
            internal_str = str(internal_dir)

            current_pythonpath = runtime_env.get("PYTHONPATH", "")
            pythonpath_entries = (
                current_pythonpath.split(os.pathsep) if current_pythonpath else []
            )
            if internal_str not in pythonpath_entries:
                runtime_env["PYTHONPATH"] = (
                    internal_str
                    if not current_pythonpath
                    else f"{internal_str}{os.pathsep}{current_pythonpath}"
                )

            current_path = runtime_env.get("PATH", "")
            path_entries = current_path.split(os.pathsep) if current_path else []
            if internal_str not in path_entries:
                runtime_env["PATH"] = (
                    internal_str
                    if not current_path
                    else f"{internal_str}{os.pathsep}{current_path}"
                )

        popen_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": encoding,
            "errors": "replace",
            "bufsize": 1,
            "env": runtime_env,
            "cwd": str(project_dir),
        }

        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            popen_kwargs["startupinfo"] = startupinfo
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            agent_process = subprocess.Popen(start_cmd, **popen_kwargs)
            self.agent_thread = agent_process
            self._watch_agent_output(agent_process)

            # 早期退出通常意味着解释器/依赖缺失，先记录返回码再尝试 connect。
            time.sleep(0.2)
            early_code = agent_process.poll()
            if early_code is not None:
                logger.error(f"agent 进程启动后立即退出，returncode={early_code}")
                self._send_custom_info(MaaFWError.AGENT_START_FAILED)
                return False
        except Exception as e:
            logger.error(f"启动agent失败: {e}")
            self._send_custom_info(MaaFWError.AGENT_START_FAILED)
            return False
        timeout_ms = self._resolve_agent_connect_timeout_ms(agent_data)
        self._last_agent_connect_timeout_seconds = (
            timeout_ms // 1000 if timeout_ms is not None else None
        )
        if timeout_ms is None:
            logger.debug("agent 连接超时: 无限等待")
        elif not self.agent.set_timeout(timeout_ms):
            logger.warning("设置 agent 连接超时失败 (%sms)", timeout_ms)
        else:
            logger.debug("agent 连接超时: %sms", timeout_ms)
        if not self.agent.connect():
            try:
                self.agent.disconnect()
            except Exception as exc:
                logger.debug("agent 连接失败后断开异常: %s", exc)
            # Keep all owned references for the R1 teardown, including a failed disconnect.
            if timeout_ms is not None:
                logger.error("agent 连接超时 (%ss)", self._last_agent_connect_timeout_seconds)
                self._send_custom_info(MaaFWError.AGENT_CONNECTION_TIMEOUT)
            else:
                logger.error("agent 连接失败")
                self._send_custom_info(MaaFWError.AGENT_CONNECTION_FAILED)
            return False
        return True

    @asyncify
    def load_resource(self, dir: str | Path, gpu_index: int = -1) -> bool:
        with self._lifecycle_operation():
            return self._load_resource(dir, gpu_index)

    def _load_resource(self, dir: str | Path, gpu_index: int) -> bool:
        resource = self._init_resource()
        if not isinstance(gpu_index, int):
            logger.warning("gpu_index 不是 int 类型，使用默认值 -1")
            gpu_index = -1
        if gpu_index == -2:
            logger.debug("设置CPU推理")
            resource.use_cpu()
        elif gpu_index == -1:
            logger.debug("设置自动")
            resource.use_auto_ep()
        else:
            logger.debug(f"设置GPU推理: {gpu_index}")
            resource.use_directml(gpu_index)
        return resource.post_bundle(dir).wait().succeeded

    @asyncify
    def run_task(
        self,
        entry: str,
        pipeline_override: dict = {},
        save_draw: bool = False,
    ) -> bool:
        with self._lifecycle_operation():
            if not self.resource or not self.controller:
                self._send_custom_info(MaaFWError.RESOURCE_OR_CONTROLLER_NOT_INITIALIZED)
                return False

            tasker = self._init_tasker()
            if self.agent_data_raw and not self._init_agent(self.agent_data_raw):
                return False
            if not tasker.inited:
                self._send_custom_info(MaaFWError.TASKER_NOT_INITIALIZED)
                return False
            tasker.set_save_draw(save_draw)
            request = tasker.post_task(entry, pipeline_override)
        # Keep the Tasker alive, while allowing stop_task to acquire the lock.
        return request.wait().succeeded

    @asyncify
    def stop_task(self, *, post_stop: bool = True):
        self._cleanup_runtime(post_stop=post_stop)

    def has_active_runtime(self) -> bool:
        with self._cleanup_condition:
            return self._cleanup_in_progress or any(
                obj is not None for obj in (
                    self.tasker, self.controller, self.resource, self.agent,
                    self.agent_thread, self.agent_output_thread,
                )
            )

    def force_shutdown(self) -> None:
        """Close the runtime permanently and reclaim its native objects."""
        self._shutdown_requested = True
        self._cleanup_runtime()

    def clear_resource(self) -> None:
        with self._lifecycle_operation():
            if self.resource is not None:
                self.resource.clear()

    def clear_resource_custom(self) -> None:
        with self._lifecycle_operation():
            if self.resource is not None:
                self.resource.clear_custom_recognition()
                self.resource.clear_custom_action()

    def _wait_for_tasker_idle(self, tasker: Tasker) -> None:
        deadline = time.monotonic() + self.TASKER_IDLE_TIMEOUT_SECONDS
        while tasker.running or tasker.stopping:
            if time.monotonic() >= deadline:
                raise TimeoutError("Tasker is still active; runtime objects are retained")
            time.sleep(self.TASKER_IDLE_POLL_INTERVAL_SECONDS)

    def _cleanup_runtime(self, *, post_stop: bool = True) -> None:
        with self._cleanup_condition:
            if self._cleanup_in_progress:
                cleanup_future = self._cleanup_future
                owns_cleanup = False
            else:
                cleanup_future = Future()
                self._cleanup_future = cleanup_future
                self._cleanup_in_progress = True
                owns_cleanup = True
        if not owns_cleanup:
            return cleanup_future.result()
        try:
            with self._lifecycle_lock:
                tasker = self.tasker
                if tasker is not None:
                    if post_stop or tasker.running or tasker.stopping:
                        try:
                            tasker.post_stop().wait()
                        except Exception as exc:
                            logger.error("停止任务失败: %s", exc)
                    self._wait_for_tasker_idle(tasker)

                # Agent still refers to all three native objects until disconnected.
                self._teardown_agent()
                with screencap_guard():
                    controller = self.controller
                    resource = self.resource
                    if controller is not None:
                        self._deactivate_controller(controller)
                    if resource is not None and not resource.clear():
                        raise RuntimeError("Resource cleanup failed; runtime objects are retained")
                    self.tasker = None
                    self.controller = None
                    self.resource = None
                self.agent_data_raw = None
                self.agent_connection_timeout_seconds = None
                self._last_agent_connect_timeout_seconds = None
        except BaseException as exc:
            cleanup_future.set_exception(exc)
            raise
        else:
            cleanup_future.set_result(None)
        finally:
            with self._cleanup_condition:
                self._cleanup_in_progress = False
                self._cleanup_condition.notify_all()

    def _teardown_agent(self) -> None:
        agent = self.agent
        if agent is not None:
            disconnected = agent.disconnect()
            # An agent that never connected can return False from disconnect.
            # The actual connection state decides whether its bindings are released.
            if agent.connected:
                raise RuntimeError(f"Agent is still connected after disconnect ({disconnected})")
            self.agent = None
        process = self.agent_thread
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    exit_code = process.wait(timeout=self.AGENT_TERMINATE_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    logger.warning("等待 agent 终止超时，执行 kill 操作")
                    process.kill()
                    exit_code = process.wait(timeout=self.AGENT_TERMINATE_TIMEOUT_SECONDS)
                if exit_code is None:
                    raise RuntimeError("Agent process did not report an exit code")
            self.agent_thread = None
        output_thread = self.agent_output_thread
        if output_thread is not None:
            output_thread.join(timeout=self.AGENT_TERMINATE_TIMEOUT_SECONDS)
            if output_thread.is_alive():
                raise TimeoutError("Agent output thread is still active")
            self.agent_output_thread = None

    def _send_custom_info(self, error: MaaFWError):
        self.custom_info.emit(error.value)

    def _watch_agent_output(self, process: subprocess.Popen):
        def _forward_output():
            stream = process.stdout
            if not stream:
                return
            for line in stream:
                text = line.rstrip("\r\n")
                if text:
                    logger.debug(f"[agent] {text}")
                    self.agent_info.emit(text)
            stream.close()

        watcher = threading.Thread(target=_forward_output, daemon=True)
        watcher.start()
        self.agent_output_thread = watcher

    @asyncify
    def screencap_test(self) -> numpy.ndarray:
        with self._lifecycle_operation():
            return capture_image(self.controller)
