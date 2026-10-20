"""
MFW-ChainFlow Assistant
MFW-ChainFlow Assistant 设置界面
作者:overflow65537
"""

import json
import os
import re
from time import perf_counter
from pathlib import Path
from html import escape
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt, QSize, QUrl, QTimer, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QDesktopServices, QPixmap, QFont
from PySide6.QtWidgets import (
    QFrame,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QListWidget,
    QListWidgetItem,
    QAbstractItemView,
    QHBoxLayout,
    QCheckBox,
    QProgressBar,
    QLabel,
    QDialog,
    QDialogButtonBox,
    QStackedLayout,
    QGraphicsOpacityEffect,
    QFileDialog,
)
from qfluentwidgets import (
    BodyLabel,
    ComboBoxSettingCard,
    CustomColorSettingCard,
    ExpandLayout,
    FluentIcon as FIF,
    MessageBoxBase,
    OptionsSettingCard,
    PrimaryPushSettingCard,
    PushSettingCard,
    ScrollArea,
    SettingCardGroup,
    SwitchSettingCard,
    ToolTipFilter,
    ToolTipPosition,
    setTheme,
    setThemeColor,
    TransparentPushButton,
    ToolButton,
)

from app.utils.markdown_helper import render_markdown
from app.widget.notice_message import NoticeMessageBox
from app.utils.release_notes import load_release_notes, save_release_note, resolve_project_name
from app.common.config import cfg, isWin11, Config
from app.common.__version__ import __version__ as UI_VERSION
from app.common.signal_bus import signalBus
from app.core.core import ServiceCoordinator
from app.utils.crypto import crypto_manager
from app.utils.logger import logger
from app.utils.update import Update
from app.view.setting_interface.widget.ProxySettingCard import ProxySettingCard
from app.utils.hotkey_manager import GlobalHotkeyManager
from app.view.setting_interface.widget.SliderSettingCard import SliderSettingCard
import sys
from app.view.setting_interface.widget.LineEditCard import (
    LineEditCard,
    MirrorCdkLineEditCard,
)
from app.view.setting_interface.widget.NoticeType import (
    QYWXNoticeType,
    DingTalkNoticeType,
    LarkNoticeType,
    SMTPNoticeType,
    WxPusherNoticeType,
    GotifyNoticeType,
    WebhookNoticeType,
    OneBotNoticeType,
    NoticeTimingDialog,
)

_CONTACT_URL_PATTERN = re.compile(r"(?:https?://|www\.)[^\s，,]+")
# 检测已经是 Markdown 链接格式的文本： [text](url)
_MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


class PluginSidebarCustomizationDialog(QDialog):
    """插件侧栏显示与启用管理对话框。"""

    def __init__(self, plugin_items: list[dict], parent=None):
        super().__init__(parent)
        self.setObjectName("pluginSidebarCustomizationDialog")
        self.setWindowTitle(self.tr("Custom sidebar plugin display"))
        self.resize(620, 460)
        self._enabled_boxes: dict[str, QCheckBox] = {}
        self.setStyleSheet(
            "QDialog#pluginSidebarCustomizationDialog QFrame[row='true'] {"
            " border-radius: 8px;"
            " border: none;"
            " background: rgba(255, 255, 255, 0.08);"
            "}"
            "QDialog#pluginSidebarCustomizationDialog QFrame[row='true']:hover {"
            " background: rgba(255, 255, 255, 0.12);"
            "}"
        )

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        hint = QLabel(
            self.tr(
                "Configure plugin enabled status and drag to reorder plugin display priority. Plugins beyond sidebar limit will be grouped into Plugin Collection."
            )
        )
        hint.setWordWrap(True)
        root_layout.addWidget(hint)

        self._list_widget = QListWidget(self)
        self._list_widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._list_widget.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list_widget.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self._list_widget.setSpacing(8)
        self._list_widget.setFrameShape(QFrame.Shape.NoFrame)
        self._list_widget.setStyleSheet(
            "QListWidget { background: transparent; border: none; }"
            "QListWidget::item { background: transparent; border: none; }"
            "QListWidget::item:selected { background: transparent; }"
        )

        for item in plugin_items:
            plugin_id = str(item.get("plugin_id", ""))

            row_widget = QFrame(self._list_widget)
            row_widget.setProperty("row", "true")
            row_widget.setMinimumHeight(54)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(12, 8, 12, 8)
            row_layout.setSpacing(12)

            left_panel = QWidget(row_widget)
            left_layout = QVBoxLayout(left_panel)
            left_layout.setContentsMargins(0, 0, 0, 0)
            left_layout.setSpacing(2)

            name_label = QLabel(str(item.get("name", "")), left_panel)
            name_label.setMinimumWidth(220)
            name_label.setStyleSheet("background: transparent;")
            desc_text = str(item.get("description", "")).strip() or str(
                item.get("plugin_id", "")
            )
            desc_label = QLabel(desc_text, left_panel)
            desc_label.setStyleSheet(
                "color: rgba(255, 255, 255, 0.70); background: transparent;"
            )

            drag_hint = QLabel("↕", row_widget)
            drag_hint.setStyleSheet(
                "color: rgba(255, 255, 255, 0.55); background: transparent;"
            )
            drag_hint.setToolTip(self.tr("Drag to reorder"))

            left_layout.addWidget(name_label)
            left_layout.addWidget(desc_label)

            enabled_box = QCheckBox(self.tr("Enable"), row_widget)
            enabled_box.setChecked(bool(item.get("enabled", True)))

            row_layout.addWidget(drag_hint)
            row_layout.addWidget(left_panel)
            row_layout.addStretch(1)
            row_layout.addWidget(enabled_box)

            row_item = QListWidgetItem(self._list_widget)
            row_item.setData(Qt.ItemDataRole.UserRole, plugin_id)
            row_item.setSizeHint(row_widget.sizeHint())
            self._list_widget.addItem(row_item)
            self._list_widget.setItemWidget(row_item, row_widget)

            self._enabled_boxes[plugin_id] = enabled_box

        root_layout.addWidget(self._list_widget)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root_layout.addWidget(buttons)

    def get_result(self) -> list[dict]:
        result: list[dict] = []
        for index in range(self._list_widget.count()):
            item = self._list_widget.item(index)
            plugin_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
            if not plugin_id:
                continue
            enabled_box = self._enabled_boxes.get(plugin_id)
            result.append(
                {
                    "plugin_id": plugin_id,
                    "enabled": enabled_box.isChecked() if enabled_box else True,
                }
            )
        return result


def start_auto_confirm_countdown(
    dialog: MessageBoxBase,
    label: BodyLabel,
    seconds: int,
    yes_button,
    template: str,
    *,
    logger_prefix: str = "",
) -> None:
    """通用的自动确认倒计时工具函数。

    由设置页与主界面复用，避免重复实现。
    """
    base_yes_text = yes_button.text() if yes_button else ""
    prefix = f"{logger_prefix} " if logger_prefix else ""
    logger.info("%s倒计时开始: %ss, 文案模板=%s", prefix.strip(), seconds, template)

    def tick(remaining: int):
        if not dialog.isVisible():
            logger.debug("%s倒计时终止：对话框已关闭", prefix.strip())
            return
        label.setText(template.replace("%1", str(remaining)))
        if yes_button:
            yes_button.setText(
                f"{base_yes_text} ({remaining}s)" if remaining >= 0 else base_yes_text
            )
        if remaining <= 0:
            if yes_button:
                yes_button.setText(base_yes_text)
            logger.info("%s倒计时结束，自动确认/点击", prefix.strip())
            dialog.accept()
            return
        QTimer.singleShot(1000, lambda: tick(remaining - 1))

    QTimer.singleShot(0, lambda: tick(seconds))


def rename_updater_binary(old_name: str, new_name: str) -> None:
    """重命名更新器二进制文件，供各界面复用。"""
    import os
    import sys
    from pathlib import Path

    old_path = Path(old_name)
    new_path = Path(new_name)

    # 优先在当前工作目录与主程序目录查找，兼容从非程序目录启动的情况。
    search_roots: list[Path] = [Path.cwd()]
    if getattr(sys, "frozen", False):
        try:
            exe_dir = Path(sys.executable).resolve().parent
            if exe_dir not in search_roots:
                search_roots.append(exe_dir)
        except Exception:
            pass

    candidate_pairs: list[tuple[Path, Path]] = []
    if old_path.is_absolute() and new_path.is_absolute():
        candidate_pairs.append((old_path, new_path))
    else:
        for root in search_roots:
            candidate_old = old_path if old_path.is_absolute() else (root / old_path)
            candidate_new = new_path if new_path.is_absolute() else (root / new_path)
            candidate_pairs.append((candidate_old, candidate_new))

    for candidate_old, candidate_new in candidate_pairs:
        if candidate_old.exists() and candidate_new.exists():
            candidate_new.unlink()
        if candidate_old.exists():
            candidate_old.rename(candidate_new)
            return


def _is_running_with_admin_privileges() -> bool:
    """检查当前进程是否具有管理员/root 权限。"""
    if sys.platform.startswith("win32"):
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception as exc:  # pragma: no cover - admin 检测失败日志仍然有价值
            logger.error("检查管理员权限失败: %s", exc)
            return False

    get_euid = getattr(os, "geteuid", None)
    if callable(get_euid):
        try:
            return get_euid() == 0
        except Exception as exc:  # pragma: no cover - 异常比较罕见
            logger.error("检查 root 权限失败: %s", exc)
    return False


def _start_windows_process_with_admin(executable: Path, args: list[str]) -> None:
    """使用 ShellExecuteW(runas) 在 Windows 上以管理员权限启动更新器。"""
    import ctypes
    import subprocess as _subprocess

    cmdline = _subprocess.list2cmdline(args)
    working_dir = str(executable.parent)
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", str(executable), cmdline, working_dir, 1
    )
    if result <= 32:
        raise RuntimeError(f"以管理员权限启动更新器失败: ShellExecuteW 返回值 {result}")


def launch_updater_process(*extra_args: str) -> None:
    """启动更新器进程的底层实现，由调用方负责异常处理/提示。"""
    import sys
    import subprocess
    import os
    import time

    extra_arg_list = list(extra_args)
    # 透传“父进程信息”，供更新器跨平台精确等待主程序完全退出
    # - parent_pid: 当前进程 PID
    # - parent_create_time: 防止 PID 复用导致误判
    # - mfw_exe_path: 若为 frozen，可用于更新器更可靠地识别其它残留实例
    parent_args: list[str] = []
    try:
        parent_pid = os.getpid()
        parent_args.extend(["--parent-pid", str(parent_pid)])
        try:
            import psutil  # type: ignore

            parent_args.extend(
                ["--parent-create-time", str(psutil.Process(parent_pid).create_time())]
            )
        except Exception as exc:
            logger.debug("获取 parent_create_time 失败，降级为仅透传 PID: %s", exc)

        if getattr(sys, "frozen", False):
            parent_args.extend(["--mfw-exe-path", str(Path(sys.executable).resolve())])
    except Exception as exc:
        logger.debug("构造更新器父进程参数失败（将继续尝试启动更新器）: %s", exc)

    args = ["-update"] + parent_args + ["--shutdown-timeout", "180"] + extra_arg_list
    startup_timeout = 1.5
    attempted_targets: list[str] = []

    search_roots: list[Path] = [Path.cwd()]
    if getattr(sys, "frozen", False):
        try:
            exe_dir = Path(sys.executable).resolve().parent
            if exe_dir not in search_roots:
                search_roots.append(exe_dir)
        except Exception as exc:
            logger.debug("解析主程序目录失败，降级仅使用当前目录: %s", exc)

    def _enumerate_candidates(file_names: list[str]) -> list[Path]:
        candidates: list[Path] = []
        for root in search_roots:
            for name in file_names:
                candidate = root / name
                if candidate not in candidates:
                    candidates.append(candidate)
        return candidates

    def _wait_started(proc: subprocess.Popen, timeout: float) -> tuple[bool, int | None]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                return False, exit_code
            time.sleep(0.1)
        return True, None

    def _windows_creation_flags() -> int:
        """
        让更新器尽量脱离父进程作业对象，避免主程序退出时被连带终止。
        """
        if not sys.platform.startswith("win32"):
            return 0
        flags = 0
        flags |= getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        flags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        return flags

    def _try_spawn(cmd: list[str], label: str, cwd: str | None = None) -> bool:
        command_line = subprocess.list2cmdline(cmd)
        logger.info("尝试启动更新程序(%s): %s", label, command_line)
        attempted_targets.append(label)
        try:
            popen_kwargs: dict[str, Any] = {}
            if cwd:
                popen_kwargs["cwd"] = cwd
            creation_flags = _windows_creation_flags()
            if creation_flags:
                popen_kwargs["creationflags"] = creation_flags
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            logger.warning("启动更新程序失败(%s): %s", label, exc)
            return False

        started, exit_code = _wait_started(proc, startup_timeout)
        if started:
            logger.info("更新程序启动成功(%s)", label)
            return True

        logger.warning("更新程序启动后立即退出(%s), exit_code=%s", label, exit_code)
        return False

    if sys.platform.startswith("win32"):
        updater_candidates = _enumerate_candidates(
            [
                "MAHUpdater.exe",
                "MFWUpdater.exe",
                "MAHUpdater1.exe",
                "MFWUpdater1.exe",
            ]
        )

        for candidate in updater_candidates:
            if not candidate.exists():
                continue
            resolved_executable = candidate.resolve(strict=False)
            if _try_spawn(
                [str(resolved_executable)] + args,
                label=f"binary:{resolved_executable.name}",
                cwd=str(resolved_executable.parent),
            ):
                return

        script_candidates = _enumerate_candidates(["updater.py"])
        python_candidates: list[Path] = []
        if getattr(sys, "frozen", False):
            for root in search_roots:
                python_candidates.append(root / "_internal" / "python.exe")
                python_candidates.append(root / "python.exe")
            python_candidates.append(Path(sys.executable).with_name("python.exe"))
        else:
            python_candidates.append(Path(sys.executable))

        for script_path in script_candidates:
            if not script_path.exists():
                continue
            for python_bin in python_candidates:
                if not python_bin.exists():
                    continue
                resolved_python = python_bin.resolve(strict=False)
                if _try_spawn(
                    [
                        str(resolved_python),
                        str(script_path.resolve(strict=False)),
                    ]
                    + args,
                    label=f"python:{resolved_python.name}@{script_path.parent}",
                    cwd=str(script_path.parent.resolve(strict=False)),
                ):
                    return

        raise RuntimeError(
            "未能启动更新程序，已尝试: "
            + (", ".join(attempted_targets) if attempted_targets else "无可用候选")
        )

    if sys.platform.startswith(("darwin", "linux")):
        updater_candidates = _enumerate_candidates(
            [
                "MAHUpdater",
                "MFWUpdater",
                "MAHUpdater1",
                "MFWUpdater1",
            ]
        )

        for candidate in updater_candidates:
            if not candidate.exists():
                continue
            resolved_executable = candidate.resolve(strict=False)
            if _try_spawn(
                [str(resolved_executable)] + args,
                label=f"binary:{resolved_executable.name}",
                cwd=str(resolved_executable.parent),
            ):
                return

        for script_path in _enumerate_candidates(["updater.py"]):
            if script_path.exists() and _try_spawn(
                [sys.executable, str(script_path.resolve(strict=False))] + args,
                label="python:sys.executable",
                cwd=str(script_path.parent.resolve(strict=False)),
            ):
                return

        raise RuntimeError(
            "未能启动更新程序，已尝试: "
            + (", ".join(attempted_targets) if attempted_targets else "无可用候选")
        )

    raise NotImplementedError("Unsupported platform")


class SettingInterface(QWidget):
    """
    设置界面，用于配置应用程序设置，主体以滚动区域 + ExpandLayout。
    """

    _DETAIL_BUTTON_STYLE = """
        TransparentPushButton {
            color: rgba(255, 255, 255, 0.85);
            border: 1px solid rgba(255, 255, 255, 0.3);
            border-radius: 12px;
            padding: 6px 14px;
            background-color: rgba(255, 255, 255, 0.04);
            text-align: left;
        }
        TransparentPushButton:hover {
            background-color: rgba(255, 255, 255, 0.08);
        }
    """

    def __init__(
        self,
        service_coordinator: ServiceCoordinator,
        parent=None,
        *,
        propagate_direct_run_arg: bool = False,
    ):
        super().__init__(parent=parent)
        self.setObjectName("settingInterface")
        self._service_coordinator = service_coordinator
        self.interface_data = self._service_coordinator.task.interface
        self._suppress_multi_resource_signal = False
        self._propagate_direct_run_arg = bool(propagate_direct_run_arg)

        self._license_content = self.interface_data.get("license", "")
        self._github_url = self.interface_data.get(
            "github", self.interface_data.get("url", "")
        )
        self.description = self.interface_data.get("description", "")
        self._updater: Optional[Update] = None
        # 使用 Update 本身作为“仅检查更新”的线程对象（check_only=True）
        self._update_checker: Optional[Update] = None
        self._resource_update_checker: Optional[Update] = None
        self._latest_update_check_result: str | bool | None = None
        self._has_software_update = False
        self._has_resource_update = False
        self._latest_software_update_version = ""
        self._latest_resource_update_version = ""
        self._updater_started = False
        self._local_update_package: Path | None = None
        self._local_update_metadata: Dict[str, Any] | None = None
        self._restart_update_required: bool = False
        self._update_button_handler: Callable | None = None
        self._last_progress_time: float | None = None
        self._last_downloaded_bytes = 0
        self._detail_progress_animation: Optional[QPropertyAnimation] = None
        self._progress_content_animation: Optional[QPropertyAnimation] = None
        self.Setting_scroll_widget = QWidget()
        self.Setting_expand_layout = ExpandLayout(self.Setting_scroll_widget)
        self.scroll_area = ScrollArea(self)
        self._setup_ui()
        self.connect_notice_card_clicked()
        self._init_updater()

        self._previous_update_failed = (
            Path.cwd() / "update" / "update_error.json"
        ).is_file()
        self._local_update_package = self._refresh_local_update_package(
            restart_required=True
        )
        if self._local_update_package:
            logger.info("检测到本地更新包，准备立即更新状态")
            # 准备立即更新状态：将更新按钮改为"立刻更新"
            self._prepare_instant_update_state(restart_required=True)
            # 如果自动更新打开，自动触发"立刻更新"
            if self._is_auto_update_enabled():
                logger.info("自动更新已开启，自动触发立即更新")
                QTimer.singleShot(
                    0,
                    lambda: self._handle_instant_update(
                        auto_accept=True, notify_if_cancel=True
                    ),
                )
            else:
                # 如果自动更新关闭，发送信号给 main_window 检查是否需要立刻运行
                logger.info("自动更新未开启，通知 main_window 检查是否需要自动运行")
                signalBus.check_auto_run_after_update_cancel.emit()
        self._init_update_checker()
        self._init_resource_update_checker()
        QTimer.singleShot(0, self._read_and_clear_updater_error)

    def _read_and_clear_updater_error(self) -> None:
        """展示更新器留给主界面的失败原因，然后消费该记录。"""
        error_path = Path.cwd() / "update" / "update_error.json"
        if not error_path.is_file():
            return
        try:
            data = json.loads(error_path.read_text(encoding="utf-8"))
            message = str(data.get("error") or self.tr("Failed to update"))
            logger.error("检测到更新器错误: %s", message)
            signalBus.info_bar_requested.emit("error", message)
        except Exception as exc:
            logger.warning("读取更新器错误文件失败: %s", exc)
            signalBus.info_bar_requested.emit("error", self.tr("Failed to update"))
        finally:
            try:
                error_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("清除更新器错误文件失败: %s", exc)

    def connect_notice_card_clicked(self):
        # 连接通知卡片的点击事件
        self.dingtalk_noticeTypeCard.clicked.connect(self._on_dingtalk_notice_clicked)
        self.lark_noticeTypeCard.clicked.connect(self._on_lark_notice_clicked)
        self.SMTP_noticeTypeCard.clicked.connect(self._on_smtp_notice_clicked)
        self.WxPusher_noticeTypeCard.clicked.connect(self._on_wxpusher_notice_clicked)
        self.QYWX_noticeTypeCard.clicked.connect(self._on_qywx_notice_clicked)
        self.gotify_noticeTypeCard.clicked.connect(self._on_gotify_notice_clicked)
        self.webhook_noticeTypeCard.clicked.connect(self._on_webhook_notice_clicked)
        self.onebot_noticeTypeCard.clicked.connect(self._on_onebot_notice_clicked)
        self.notice_timing_card.clicked.connect(self._on_notice_timing_clicked)

    def _setup_ui(self):
        """搭建整体结构：标题 + 更新详情 + 滚动区域 + ExpandLayout。"""
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(24, 24, 24, 0)
        self.main_layout.setSpacing(8)

        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setStyleSheet("background-color: transparent; border: none;")
        self.scroll_area.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        self.Setting_expand_layout.setSpacing(28)
        self.Setting_expand_layout.setContentsMargins(24, 24, 24, 24)

        self.scroll_content = QWidget()
        self.scroll_content_layout = QVBoxLayout(self.scroll_content)
        self.scroll_content_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_content_layout.setSpacing(16)

        self.scroll_content_layout.addWidget(self._build_update_header())
        self.scroll_content_layout.addWidget(self.Setting_scroll_widget)
        self.scroll_area.setWidget(self.scroll_content)

        self.initialize_start_settings()
        self.initialize_task_settings()
        self.initialize_notice_settings()
        self.initialize_personalization_settings()
        self.initialize_hotkey_settings()
        self.initialize_update_settings()
        self.initialize_compatibility_settings()
        # 初次进入时根据当前配置刷新一次头部信息
        self._refresh_update_header()

        self.main_layout.addWidget(self.scroll_area)
        self.main_layout.setStretch(1, 1)

        self.bottom_label = BodyLabel("", self)
        self.bottom_label.setFixedHeight(10)
        self.bottom_label.setStyleSheet("background-color: transparent;")
        self.main_layout.addWidget(self.bottom_label)

        self.__connectSignalToSlot()
        self._apply_theme_from_config()
        self._apply_interface_font()
        self.micaCard.setEnabled(isWin11())

    def _apply_markdown_to_label(self, label: QLabel, content: str | None) -> None:
        """把 Markdown 文本渲染到标签并开启链接交互。"""
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        label.setOpenExternalLinks(True)
        label.setText(render_markdown(content))

    def _linkify_contact_urls(self, contact: str) -> str:
        """
        把联系方式中的网址转换成 Markdown 超链接。

        如果文本中已经包含 Markdown 链接格式（如 [text](url)），则跳过这些部分，
        只对剩余的裸 URL 进行自动转换。
        """
        if not contact:
            return contact

        # 如果文本中已经包含 Markdown 链接格式，直接返回（避免重复处理）
        if _MARKDOWN_LINK_PATTERN.search(contact):
            return contact

        # 否则，对裸 URL 进行自动转换
        def replace(match: re.Match[str]) -> str:
            url = match.group(0)
            href = url if url.startswith(("http://", "https://")) else f"http://{url}"
            return f"[{url}]({href})"

        return _CONTACT_URL_PATTERN.sub(replace, contact)

    def _build_update_header(self) -> QWidget:

        header_card = QFrame(self)
        header_card.setFrameShape(QFrame.Shape.StyledPanel)
        header_card.setObjectName("updateHeaderCard")
        header_card.setStyleSheet("border-radius: 12px;")
        header_card.setMinimumHeight(220)

        header_layout = QVBoxLayout(header_card)
        header_layout.setContentsMargins(20, 20, 20, 20)
        header_layout.setSpacing(16)

        top_row = QHBoxLayout()
        top_row.setSpacing(16)

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(72, 72)
        self._apply_header_icon("app/assets/icons/logo.png")
        # 图标整体在该行内顶部对齐
        top_row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        info_column = QVBoxLayout()
        info_column.setSpacing(6)

        self.resource_name_label = BodyLabel(self.tr("ChainFlow Assistant"), self)
        self.resource_name_label.setStyleSheet("font-size: 24px; font-weight: 600;")
        default_contact = self.interface_data.get("contact", "")
        self.contact_label = BodyLabel("", self)
        self.contact_label.setStyleSheet("color: rgba(255, 255, 255, 0.7);")
        self.contact_label.setWordWrap(True)
        self._apply_markdown_to_label(
            self.contact_label, self._linkify_contact_urls(default_contact)
        )

        info_column.addWidget(self.resource_name_label)
        info_column.addWidget(self.contact_label)
        top_row.addLayout(info_column)
        header_layout.addLayout(top_row)

        # 版本信息统一放到一行里展示：当前版本 / 最新版本 / UI版本 / MaaFW版本
        self.version_label = BodyLabel("", self)
        self.version_label.setStyleSheet("color: rgba(255, 255, 255, 0.7);")
        self.version_label.setTextFormat(Qt.TextFormat.RichText)
        self.version_label.setWordWrap(True)

        self.detail_progress = QProgressBar(self)
        self.detail_progress.setRange(0, 100)
        self.detail_progress.setValue(0)
        self.detail_progress.setTextVisible(False)
        self.detail_progress.setFixedHeight(6)
        self.detail_progress_effect = QGraphicsOpacityEffect(self.detail_progress)
        self.detail_progress.setGraphicsEffect(self.detail_progress_effect)
        self.detail_progress_effect.setOpacity(0.0)

        version_layout = QHBoxLayout()
        version_layout.setSpacing(12)
        version_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        version_column = QVBoxLayout()
        version_column.setSpacing(4)
        version_column.addWidget(self.version_label)
        version_layout.addLayout(version_column, 1)
        self.detail_progress_placeholder = QWidget(self)
        self.detail_progress_placeholder.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.detail_progress_placeholder.setFixedHeight(self.detail_progress.height())
        self.detail_progress_container = QWidget(self)
        self.detail_progress_container.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.detail_progress_container.setMaximumWidth(260)
        self.detail_progress_stack = QStackedLayout(self.detail_progress_container)
        self.detail_progress_stack.setContentsMargins(0, 0, 0, 0)
        self.detail_progress_stack.addWidget(self.detail_progress_placeholder)
        self.detail_progress_stack.addWidget(self.detail_progress)
        self.detail_progress_stack.setCurrentWidget(self.detail_progress_placeholder)
        version_layout.addWidget(self.detail_progress_container, 0)
        header_layout.addLayout(version_layout)

        detail_row = QHBoxLayout()
        detail_row.setSpacing(12)
        detail_row.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        self.license_button = self._create_detail_button(
            self.tr("License"), FIF.CERTIFICATE
        )
        self.github_button = self._create_detail_button(
            self.tr("GitHub URL"), FIF.GITHUB
        )
        self.update_button = self._create_detail_button(
            self.tr("Software Update"), FIF.UPDATE
        )
        self.resource_update_button = self._create_detail_button(
            self.tr("Resource Update"), FIF.DOWNLOAD
        )
        self.update_log_button = self._create_detail_button(
            self.tr("Open update log"), FIF.QUICK_NOTE
        )

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.progress_bar.setVisible(True)
        self.progress_info_label = BodyLabel("", self)
        self.progress_info_label.setStyleSheet("color: rgba(255, 255, 255, 0.7);")
        self.progress_info_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.progress_info_label.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        self.progress_info_label.setVisible(True)
        self.progress_container = QWidget(self)
        self.progress_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.progress_stack = QStackedLayout(self.progress_container)
        self.progress_stack.setContentsMargins(0, 0, 0, 0)
        self.progress_content_widget = QWidget()
        self.progress_content_layout = QHBoxLayout(self.progress_content_widget)
        self.progress_content_layout.setContentsMargins(0, 0, 0, 0)
        self.progress_content_layout.setSpacing(8)
        self.progress_content_layout.addWidget(self.progress_bar, 1)
        self.progress_content_layout.addWidget(self.progress_info_label)
        self.progress_content_effect = QGraphicsOpacityEffect(
            self.progress_content_widget
        )
        self.progress_content_widget.setGraphicsEffect(self.progress_content_effect)
        self.progress_content_effect.setOpacity(0.0)
        self.progress_placeholder = QWidget()
        self.progress_placeholder.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.progress_placeholder.setFixedHeight(self.progress_bar.height())
        self.progress_stack.addWidget(self.progress_placeholder)
        self.progress_stack.addWidget(self.progress_content_widget)
        self.progress_stack.setCurrentWidget(self.progress_placeholder)

        self.license_button.clicked.connect(self._open_license_dialog)
        self.github_button.clicked.connect(self._open_github_home)
        self.resource_update_button.clicked.connect(self._on_resource_update_clicked)
        self.update_log_button.clicked.connect(self._open_update_log)
        self._bind_start_button(enable=True)

        detail_row.addWidget(self.license_button)
        detail_row.addWidget(self.github_button)
        detail_row.addWidget(self.update_button)
        detail_row.addWidget(self.resource_update_button)
        detail_row.addWidget(self.update_log_button)
        detail_row.addWidget(self.progress_container, 1)
        header_layout.addLayout(detail_row)

        default_description = self.tr("Description: ") + self.interface_data.get(
            "description", ""
        )

        self.description_label = BodyLabel("", self)
        self.description_label.setStyleSheet("color: rgba(255, 255, 255, 0.7);")
        self.description_label.setWordWrap(True)
        self._apply_markdown_to_label(self.description_label, default_description)
        header_layout.addWidget(self.description_label)

        return header_card

    def _create_detail_button(self, text: str, icon) -> TransparentPushButton:
        button = TransparentPushButton(text, self, icon)
        button.setIconSize(QSize(18, 18))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(self._DETAIL_BUTTON_STYLE)
        button.setFixedHeight(42)
        button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        return button

    def _open_license_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("License"))
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        content_label = BodyLabel(self._license_content, dialog)
        content_label.setWordWrap(True)
        content_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
        )

        scroll_area = ScrollArea(dialog)
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll_area.enableTransparentBackground()
        scroll_area.setWidget(content_label)
        scroll_area.setMinimumHeight(280)

        layout.addWidget(scroll_area)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Close, parent=dialog
        )
        button_box.rejected.connect(dialog.reject)
        layout.addWidget(button_box)

        dialog.resize(480, 280)
        dialog.exec()

    def _open_github_home(self):
        """
        打开 MFW-ChainFlow Assistant 的 GitHub 仓库（固定地址，与当前 interface 无关）。
        """
        QDesktopServices.openUrl(QUrl("https://github.com/overflow65537/MFW-PyQt6"))

    def _apply_header_icon(self, icon_path: Optional[str] = None) -> None:
        """加载 interface 中提供的图标路径，失败时回退到默认 logo。"""
        path = icon_path or "app/assets/icons/logo.png"
        pixmap = QPixmap(path)
        if pixmap.isNull():
            pixmap = QPixmap("app/assets/icons/logo.png")
        if pixmap.isNull():
            return
        self.icon_label.setPixmap(
            pixmap.scaled(
                72,
                72,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _open_update_log(self):
        """打开更新日志对话框"""
        # 获取项目名称，用于加载对应的更新日志
        project_name = self._get_project_name()
        release_notes = self._load_release_notes(project_name)

        if not release_notes:
            # 如果没有本地更新日志，显示提示信息
            release_notes = {
                self.tr("No update log"): self.tr(
                    "No update log found locally.\n\n"
                    "Please check for updates first, or visit the GitHub releases page."
                )
            }

        # 使用 NoticeMessageBox 显示更新日志
        dialog = NoticeMessageBox(
            parent=self,
            title=self.tr("Update Log"),
            content=release_notes,
        )
        # 隐藏"确认且不再显示"按钮，只保留确认按钮
        dialog.button_yes.hide()
        dialog.exec()

    def _start_detail_progress(self):
        """启动不确定进度条（用于检查更新）"""
        self.detail_progress.setRange(0, 0)
        self._fade_detail_progress(show=True)

    def _stop_detail_progress(self):
        """停止不确定进度条"""
        self._fade_detail_progress(show=False)

    def _show_progress_bar(self):
        """显示下载进度条"""
        self.progress_bar.setValue(0)
        self.progress_bar.setRange(0, 100)
        self.progress_info_label.setText("0.00/0.00 MB   0.00 MB/s")
        self._last_progress_time = perf_counter()
        self._last_downloaded_bytes = 0
        self._fade_progress_content(show=True)

    def _lock_update_button_temporarily(self) -> None:
        self.update_button.setEnabled(False)
        self.resource_update_button.setEnabled(False)
        QTimer.singleShot(
            500,
            lambda: (self.update_button.setEnabled(True), self.resource_update_button.setEnabled(True)),
        )

    def _disconnect_update_button(self) -> None:
        if handler := self._update_button_handler:
            try:
                self.update_button.clicked.disconnect(handler)
            except (TypeError, RuntimeError):
                pass
            finally:
                self._update_button_handler = None

    def _bind_start_button(self, *, enable: bool = True) -> None:
        self._disconnect_update_button()
        self.update_button.clicked.connect(self._on_update_start_clicked)
        self.update_button.setText(self.tr("Software Update"))
        self.update_button.setEnabled(enable)
        self._update_button_handler = self._on_update_start_clicked

    def _bind_stop_button(self, text: str, *, enable: bool = True) -> None:
        self._disconnect_update_button()
        self.update_button.clicked.connect(self._on_update_stop_clicked)
        self.update_button.setText(text)
        self.update_button.setEnabled(enable)
        self._update_button_handler = self._on_update_stop_clicked

    def _bind_instant_update_button(self, *, enable: bool = True) -> None:
        self._disconnect_update_button()
        self.update_button.clicked.connect(self._on_instant_update_clicked)
        self.update_button.setText(self.tr("Software Update Now"))
        self.update_button.setEnabled(enable)
        self._update_button_handler = self._on_instant_update_clicked

    def _hide_progress_indicators(self) -> None:
        self._fade_detail_progress(show=False)
        self._fade_progress_content(show=False)
        self._last_progress_time = None
        self._last_downloaded_bytes = 0

    def _create_opacity_animation(
        self,
        effect: QGraphicsOpacityEffect,
        start: float,
        end: float,
        on_finished: Optional[Callable[[], None]] = None,
        duration: int = 220,
    ) -> QPropertyAnimation:
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(duration)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        if on_finished:
            animation.finished.connect(on_finished)
        animation.start()
        return animation

    def _fade_detail_progress(self, show: bool) -> None:
        target = 1.0 if show else 0.0
        effect = self.detail_progress_effect
        start = effect.opacity()
        if start == target:
            if not show:
                self.detail_progress_stack.setCurrentWidget(
                    self.detail_progress_placeholder
                )
            return
        if self._detail_progress_animation is not None:
            self._detail_progress_animation.stop()
        if show:
            if self.detail_progress_stack.currentWidget() != self.detail_progress:
                self.detail_progress_stack.setCurrentWidget(self.detail_progress)
            start = 0.0
            effect.setOpacity(0.0)

        def on_finished():
            if not show:
                self.detail_progress_stack.setCurrentWidget(
                    self.detail_progress_placeholder
                )
                self.detail_progress.setRange(0, 100)
                self.detail_progress.setValue(0)

        self._detail_progress_animation = self._create_opacity_animation(
            effect, start, target, on_finished=on_finished
        )

    def _fade_progress_content(self, show: bool) -> None:
        target = 1.0 if show else 0.0
        effect = self.progress_content_effect
        start = effect.opacity()
        if start == target:
            if not show:
                self.progress_stack.setCurrentWidget(self.progress_placeholder)
            return
        if self._progress_content_animation is not None:
            self._progress_content_animation.stop()
        if show:
            if self.progress_stack.currentWidget() != self.progress_content_widget:
                self.progress_stack.setCurrentWidget(self.progress_content_widget)
            start = 0.0
            effect.setOpacity(0.0)

        def on_finished():
            if not show:
                self.progress_stack.setCurrentWidget(self.progress_placeholder)
                self.progress_bar.setValue(0)
                self.progress_bar.setRange(0, 100)
                self.progress_info_label.setText("")
                effect.setOpacity(0.0)

        self._progress_content_animation = self._create_opacity_animation(
            effect, start, target, on_finished=on_finished
        )

    def add_setting_group(self, group_widget: QWidget):
        """
        向 ExpandLayout 插入设置卡片组。
        """
        self.Setting_expand_layout.addWidget(group_widget)

    def initialize_start_settings(self):
        """构建启动设置组，与旧版保持一致的外层包裹。"""
        self.start_Setting = SettingCardGroup(
            self.tr("Custom Startup"), self.Setting_scroll_widget
        )
        self.run_after_startup = SwitchSettingCard(
            FIF.SPEED_HIGH,
            self.tr("run after startup"),
            self.tr("Launch the task immediately after starting the GUI program"),
            configItem=cfg.run_after_startup,
            parent=self.start_Setting,
        )
        self.auto_minimize_card = SwitchSettingCard(
            FIF.MINIMIZE,
            self.tr("Start minimized"),
            self.tr("Automatically minimize the window right after launch"),
            configItem=cfg.auto_minimize_on_startup,
            parent=self.start_Setting,
        )
        self.minimize_to_tray_card = SwitchSettingCard(
            FIF.MINIMIZE,
            self.tr("Minimize to tray (Windows)"),
            self.tr(
                "When enabled, minimizing the window will hide it to the system tray"
            ),
            configItem=cfg.minimize_to_tray_on_minimize_windows,
            parent=self.start_Setting,
        )
        if not sys.platform.startswith("win32"):
            # Windows 专属功能：其它平台禁用
            self.minimize_to_tray_card.setEnabled(False)
        self.startup_page_card = ComboBoxSettingCard(
            cfg.startup_page,
            FIF.HOME,
            self.tr("Initial Page"),
            self.tr("Choose which page to show after launch"),
            texts=[
                self.tr("Last visited"),
                self.tr("Home"),
                self.tr("Task"),
                self.tr("Monitor"),
                self.tr("Schedule"),
                self.tr("Setting"),
            ],
            parent=self.start_Setting,
        )
        self.start_Setting.addSettingCard(self.startup_page_card)
        self.start_Setting.addSettingCard(self.run_after_startup)
        self.start_Setting.addSettingCard(self.auto_minimize_card)
        self.start_Setting.addSettingCard(self.minimize_to_tray_card)
        self.add_setting_group(self.start_Setting)

    def initialize_personalization_settings(self):
        """构建个性化设置组。"""
        self.personalGroup = SettingCardGroup(
            self.tr("Personalization"), self.Setting_scroll_widget
        )

        self.micaCard = SwitchSettingCard(
            FIF.TRANSPARENT,
            self.tr("Mica Effect"),
            self.tr("Apply semi transparent to windows and surfaces"),
            cfg.micaEnabled,
            self.personalGroup,
        )
        self.themeCard = OptionsSettingCard(
            cfg.themeMode,
            FIF.BRUSH,
            self.tr("Application Theme"),
            self.tr("Change the appearance of your application"),
            texts=[self.tr("Light"), self.tr("Dark"), self.tr("Use system setting")],
            parent=self.personalGroup,
        )
        self.themeColorCard = CustomColorSettingCard(
            cfg.themeColor,
            FIF.PALETTE,
            self.tr("Theme Color"),
            self.tr("Change the theme color of your application"),
            self.personalGroup,
        )
        self.zoomCard = OptionsSettingCard(
            cfg.dpiScale,
            FIF.ZOOM,
            self.tr("Interface Zoom"),
            self.tr("Change the size of widgets and fonts"),
            texts=[
                "100%",
                "125%",
                "150%",
                "175%",
                "200%",
                self.tr("Use system setting"),
            ],
            parent=self.personalGroup,
        )
        self.languageCard = ComboBoxSettingCard(
            cfg.language,
            FIF.LANGUAGE,
            self.tr("Language"),
            self.tr("Set your preferred language for UI"),
            texts=[
                "简体中文 / Chinese (Simplified)",
                "繁體中文 / Chinese (Traditional)",
                "英语 / English",
                "日语 / Japanese",
            ],
            parent=self.personalGroup,
        )

        self.remember_geometry_card = SwitchSettingCard(
            FIF.PIN,
            self.tr("Restore window position"),
            self.tr(
                "When enabled, the application reopens at the last recorded size and position"
            ),
            cfg.remember_window_geometry,
            self.personalGroup,
        )
        self.advanced_settings_card = SwitchSettingCard(
            FIF.SETTING,
            self.tr("Advanced Settings"),
            self.tr("Enable to show more options in Pre-configuration"),
            cfg.show_advanced_startup_options,
            self.personalGroup,
        )

        background_path_value = cfg.get(cfg.background_image_path) or ""
        self.background_image_card = LineEditCard(
            FIF.PHOTO,
            self.tr("Background Image"),
            holderText=background_path_value,
            content=self.tr("Select an image as application background"),
            parent=self.personalGroup,
            num_only=False,
            button=True,
        )
        self.background_image_card.lineEdit.setPlaceholderText(
            self.tr("Choose an image file (png/jpg/webp/bmp)")
        )
        self.background_image_card.lineEdit.setText(background_path_value)
        self.background_image_card.lineEdit.setClearButtonEnabled(True)
        self.background_image_card.toolbutton.installEventFilter(
            ToolTipFilter(
                self.background_image_card.toolbutton,
                0,
                ToolTipPosition.TOP,
            )
        )
        self.background_image_card.toolbutton.setToolTip(self.tr("Browse image file"))
        self.background_image_card.toolbutton.clicked.connect(
            self._choose_background_image
        )
        self.background_image_card.lineEdit.editingFinished.connect(
            self._on_background_path_editing_finished
        )

        self.background_image_clear_button = ToolButton(
            FIF.DELETE, self.background_image_card
        )
        self.background_image_clear_button.installEventFilter(
            ToolTipFilter(
                self.background_image_clear_button,
                0,
                ToolTipPosition.TOP,
            )
        )
        self.background_image_clear_button.setToolTip(self.tr("Clear background image"))
        self.background_image_clear_button.clicked.connect(self._clear_background_image)
        clear_insert_index = self.background_image_card.hBoxLayout.count() - 1
        self.background_image_card.hBoxLayout.insertSpacing(clear_insert_index, 8)
        self.background_image_card.hBoxLayout.insertWidget(
            clear_insert_index + 1, self.background_image_clear_button, 0
        )

        home_cover_path_value = cfg.get(cfg.home_cover_image_path) or ""
        self.home_cover_image_card = LineEditCard(
            FIF.PHOTO,
            self.tr("Home Cover Image"),
            holderText=home_cover_path_value,
            content=self.tr("Select an image as home cover"),
            parent=self.personalGroup,
            num_only=False,
            button=True,
        )
        self.home_cover_image_card.lineEdit.setPlaceholderText(
            self.tr("Choose an image file (png/jpg/webp/bmp)")
        )
        self.home_cover_image_card.lineEdit.setText(home_cover_path_value)
        self.home_cover_image_card.lineEdit.setClearButtonEnabled(True)
        self.home_cover_image_card.toolbutton.installEventFilter(
            ToolTipFilter(
                self.home_cover_image_card.toolbutton,
                0,
                ToolTipPosition.TOP,
            )
        )
        self.home_cover_image_card.toolbutton.setToolTip(self.tr("Browse image file"))
        self.home_cover_image_card.toolbutton.clicked.connect(
            self._choose_home_cover_image
        )
        self.home_cover_image_card.lineEdit.editingFinished.connect(
            self._on_home_cover_path_editing_finished
        )

        self.home_cover_image_clear_button = ToolButton(
            FIF.DELETE, self.home_cover_image_card
        )
        self.home_cover_image_clear_button.installEventFilter(
            ToolTipFilter(
                self.home_cover_image_clear_button,
                0,
                ToolTipPosition.TOP,
            )
        )
        self.home_cover_image_clear_button.setToolTip(self.tr("Clear home cover image"))
        self.home_cover_image_clear_button.clicked.connect(self._clear_home_cover_image)
        clear_insert_index = self.home_cover_image_card.hBoxLayout.count() - 1
        self.home_cover_image_card.hBoxLayout.insertSpacing(clear_insert_index, 8)
        self.home_cover_image_card.hBoxLayout.insertWidget(
            clear_insert_index + 1, self.home_cover_image_clear_button, 0
        )

        self.personalGroup.addSettingCard(self.home_cover_image_card)
        self.reset_task_layout_card = PushSettingCard(
            self.tr("Reset"), FIF.SYNC, self.tr("Task panel layout"),
            self.tr("Restore the default task panel widths"), parent=self.personalGroup,
        )
        self.reset_task_layout_card.clicked.connect(signalBus.task_interface_layout_reset_requested.emit)
        self.personalGroup.addSettingCard(self.reset_task_layout_card)

        self.background_opacity_card = SliderSettingCard(
            FIF.TRANSPARENT,
            self.tr("Background Opacity"),
            self.tr("Adjust transparency of the background image"),
            parent=self.personalGroup,
            minimum=0,
            maximum=100,
            step=5,
            suffix="%",
            config_item=cfg.background_image_opacity,
            on_value_changed=self._on_background_opacity_changed,
        )

        self.personalGroup.addSettingCard(self.micaCard)
        self.personalGroup.addSettingCard(self.themeCard)
        self.personalGroup.addSettingCard(self.themeColorCard)
        self.personalGroup.addSettingCard(self.background_image_card)
        self.personalGroup.addSettingCard(self.background_opacity_card)
        self.personalGroup.addSettingCard(self.zoomCard)
        self.personalGroup.addSettingCard(self.languageCard)
        self.personalGroup.addSettingCard(self.remember_geometry_card)
        self.personalGroup.addSettingCard(self.advanced_settings_card)
        self.add_setting_group(self.personalGroup)

    def initialize_hotkey_settings(self):
        """添加全局快捷键配置入口，可自定义开始/结束任务组合键。"""
        self.hotkeyGroup = SettingCardGroup(
            self.tr("Global Shortcuts"), self.Setting_scroll_widget
        )

        start_value = str(cfg.get(cfg.start_task_shortcut) or "")
        stop_value = str(cfg.get(cfg.stop_task_shortcut) or "")

        self.start_shortcut_card = LineEditCard(
            FIF.RIGHT_ARROW,
            self.tr("Start task shortcut"),
            holderText=start_value,
            content=self.tr(
                "Default Ctrl+F1, can also trigger when focus is not on the main window"
            ),
            parent=self.hotkeyGroup,
            num_only=False,
        )
        self._decorate_shortcut_card(self.start_shortcut_card, self.tr("Ctrl+"))
        self._set_shortcut_line_text(self.start_shortcut_card, start_value)
        self.start_shortcut_card.lineEdit.setPlaceholderText(
            self.tr("Format: Modifier+[Key], e.g. Ctrl+F1")
        )
        self.start_shortcut_card.lineEdit.editingFinished.connect(
            lambda: self._on_shortcut_card_edited(
                cfg.start_task_shortcut,
                self.start_shortcut_card,
                required_modifier="ctrl",
            )
        )

        self.stop_shortcut_card = LineEditCard(
            FIF.RIGHT_ARROW,
            self.tr("Stop task shortcut"),
            holderText=stop_value,
            content=self.tr("Default Alt+F1, used to interrupt tasks in advance"),
            parent=self.hotkeyGroup,
            num_only=False,
        )
        self._decorate_shortcut_card(self.stop_shortcut_card, self.tr("Alt+"))
        self._set_shortcut_line_text(self.stop_shortcut_card, stop_value)
        self.stop_shortcut_card.lineEdit.setPlaceholderText(
            self.tr("Format: Modifier+[Key], e.g. Alt+F1")
        )
        self.stop_shortcut_card.lineEdit.editingFinished.connect(
            lambda: self._on_shortcut_card_edited(
                cfg.stop_task_shortcut,
                self.stop_shortcut_card,
                required_modifier="alt",
            )
        )

        self.hotkeyGroup.addSettingCard(self.start_shortcut_card)
        self.hotkeyGroup.addSettingCard(self.stop_shortcut_card)
        self.add_setting_group(self.hotkeyGroup)

        # 检测权限并禁用设置（如果权限不足）
        self._check_and_disable_hotkey_settings()

    def _check_and_disable_hotkey_settings(self):
        """检测全局快捷键权限，如果不可用则禁用设置界面。"""
        try:
            # 创建一个临时的 GlobalHotkeyManager 来检测权限
            import asyncio

            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                loop = None
            temp_manager = GlobalHotkeyManager(loop)
            has_permission = temp_manager.check_permission()

            if not has_permission:
                # 禁用快捷键设置
                if hasattr(self, "start_shortcut_card"):
                    self.start_shortcut_card.setEnabled(False)
                    self.start_shortcut_card.lineEdit.setEnabled(False)
                    # 修改描述文本
                    if hasattr(self.start_shortcut_card, "contentLabel"):
                        self.start_shortcut_card.contentLabel.setText(
                            self.tr("Permission denied, shortcuts disabled")
                        )
                    self.start_shortcut_card.lineEdit.setPlaceholderText(
                        self.tr("Permission denied, shortcuts disabled")
                    )
                if hasattr(self, "stop_shortcut_card"):
                    self.stop_shortcut_card.setEnabled(False)
                    self.stop_shortcut_card.lineEdit.setEnabled(False)
                    # 修改描述文本
                    if hasattr(self.stop_shortcut_card, "contentLabel"):
                        self.stop_shortcut_card.contentLabel.setText(
                            self.tr("Permission denied, shortcuts disabled")
                        )
                    self.stop_shortcut_card.lineEdit.setPlaceholderText(
                        self.tr("Permission denied, shortcuts disabled")
                    )
                logger.info("快捷键设置界面已禁用（权限不足）")
        except Exception as exc:
            logger.warning("检测快捷键权限失败: %s", exc)

    def _on_shortcut_card_edited(
        self,
        config_item,
        card: LineEditCard,
        required_modifier: str | None = None,
    ):
        key_text = card.lineEdit.text().strip()
        current = cfg.get(config_item)
        if not key_text:
            self._set_shortcut_line_text(card, current)
            signalBus.info_bar_requested.emit("warning", self.tr("Key cannot be empty"))
            return

        raw = f"{required_modifier}+{key_text}" if required_modifier else key_text
        normalized = GlobalHotkeyManager._normalize(raw)
        if not normalized:
            self._set_shortcut_line_text(card, current)
            signalBus.info_bar_requested.emit(
                "warning",
                self.tr("Key format is invalid, restored to previous configuration."),
            )
            return

        if required_modifier:
            modifiers = normalized.split("+")[:-1]
            if required_modifier not in modifiers:
                self._set_shortcut_line_text(card, current)
                modifier_name = (
                    self.tr("Ctrl") if required_modifier == "ctrl" else self.tr("Alt")
                )
                action_name = (
                    self.tr("Start task")
                    if required_modifier == "ctrl"
                    else self.tr("Stop task")
                )
                signalBus.info_bar_requested.emit(
                    "warning",
                    self.tr("Shortcut must start with %1+, used for %2.")
                    .replace("%1", modifier_name)
                    .replace("%2", action_name),
                )
                return

        if normalized == current:
            self._set_shortcut_line_text(card, normalized)
            return

        cfg.set(config_item, normalized)
        self._set_shortcut_line_text(card, normalized)
        signalBus.hotkey_shortcuts_changed.emit()

        if normalized == current:
            self._set_shortcut_line_text(card, normalized)
            return

        cfg.set(config_item, normalized)
        self._set_shortcut_line_text(card, normalized)
        signalBus.hotkey_shortcuts_changed.emit()

    def _set_shortcut_line_text(self, card: LineEditCard, value: str | None):
        normalized = GlobalHotkeyManager._normalize(str(value or "")) or str(
            value or ""
        )
        key_only = normalized.split("+")[-1] if normalized else ""
        card.lineEdit.blockSignals(True)
        card.lineEdit.setText(key_only)
        card.lineEdit.blockSignals(False)

    def _decorate_shortcut_card(self, card: LineEditCard, prefix: str):
        """在输入框前加上不可编辑的前缀 BodyLabel，例如 Ctrl+ 或 Alt+。"""
        label = BodyLabel(prefix, card)
        label.setWordWrap(False)
        label.setObjectName("shortcutPrefixLabel")
        label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        label.setFixedWidth(48)
        layout = card.hBoxLayout
        idx = layout.indexOf(card.lineEdit)
        if idx >= 0:
            layout.insertWidget(idx, label)
            layout.insertSpacing(idx + 1, 4)

    def initialize_notice_settings(self):
        """
        初始化外部通知设置。
        """
        self.noticeGroup = SettingCardGroup(
            self.tr("Notice"), self.Setting_scroll_widget
        )
        if cfg.get(cfg.Notice_DingTalk_status):
            dingtalk_contene = self.tr("DingTalk Notification Enabled")
        else:
            dingtalk_contene = self.tr("DingTalk Notification Disabled")

        self.dingtalk_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("DingTalk"),
            content=dingtalk_contene,
            parent=self.noticeGroup,
        )
        if cfg.get(cfg.Notice_Lark_status):
            lark_contene = self.tr("Lark Notification Enabled")
        else:
            lark_contene = self.tr("Lark Notification Disabled")
        self.lark_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("Lark"),
            content=lark_contene,
            parent=self.noticeGroup,
        )
        if cfg.get(cfg.Notice_SMTP_status):
            SMTP_contene = self.tr("SMTP Notification Enabled")
        else:
            SMTP_contene = self.tr("SMTP Notification Disabled")
        self.SMTP_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("SMTP"),
            content=SMTP_contene,
            parent=self.noticeGroup,
        )
        if cfg.get(cfg.Notice_WxPusher_status):
            WxPusher_contene = self.tr("WxPusher Notification Enabled")
        else:
            WxPusher_contene = self.tr("WxPusher Notification Disabled")

        self.WxPusher_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("WxPusher"),
            content=WxPusher_contene,
            parent=self.noticeGroup,
        )
        if cfg.get(cfg.Notice_QYWX_status):
            QYWX_contene = self.tr("QYWX Notification Enabled")
        else:
            QYWX_contene = self.tr("QYWX Notification Disabled")

        self.QYWX_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("QYWX"),
            content=QYWX_contene,
            parent=self.noticeGroup,
        )

        if cfg.get(cfg.Notice_Gotify_status):
            gotify_contene = self.tr("Gotify Notification Enabled")
        else:
            gotify_contene = self.tr("Gotify Notification Disabled")

        self.gotify_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"),
            icon=FIF.SEND,
            title=self.tr("Gotify"),
            content=gotify_contene,
            parent=self.noticeGroup,
        )

        self.webhook_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"), icon=FIF.SEND, title=self.tr("Webhook"),
            content=(self.tr("Webhook Notification Enabled")
                     if cfg.get(cfg.Notice_Webhook_status)
                     else self.tr("Webhook Notification Disabled")),
            parent=self.noticeGroup,
        )

        self.onebot_noticeTypeCard = PrimaryPushSettingCard(
            text=self.tr("Modify"), icon=FIF.SEND, title=self.tr("OneBot"),
            content=(self.tr("OneBot Notification Enabled")
                     if cfg.get(cfg.Notice_OneBot_status)
                     else self.tr("OneBot Notification Disabled")),
            parent=self.noticeGroup,
        )

        self.noticeGroup.addSettingCard(self.dingtalk_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.lark_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.SMTP_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.WxPusher_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.QYWX_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.gotify_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.webhook_noticeTypeCard)
        self.noticeGroup.addSettingCard(self.onebot_noticeTypeCard)

        # 是否随通知发送截图
        self.notice_send_screenshot_card = SwitchSettingCard(
            FIF.PHOTO,
            self.tr("Attach screenshot to notice"),
            self.tr(
                "When enabled and a controller is available, supported channels receive a screenshot; unsupported channels send the message body only"
            ),
            cfg.notice_send_screenshot,
            parent=self.noticeGroup,
        )
        self.noticeGroup.addSettingCard(self.notice_send_screenshot_card)

        # 添加通知时机设置按钮
        self.notice_timing_card = PrimaryPushSettingCard(
            text=self.tr("Configure"),
            icon=FIF.SETTING,
            title=self.tr("Notification Timing"),
            content=self.tr("Configure when to send notifications"),
            parent=self.noticeGroup,
        )
        self.noticeGroup.addSettingCard(self.notice_timing_card)

        self.add_setting_group(self.noticeGroup)

    def initialize_task_settings(self):
        """Task settings"""
        self.taskGroup = SettingCardGroup(
            self.tr("Task Settings"), self.Setting_scroll_widget
        )

        # 低功耗监控模式
        self.low_power_monitoring_mode_card = SwitchSettingCard(
            FIF.POWER_BUTTON,
            self.tr("Low Power Monitoring Mode"),
            self.tr(
                "Use cached images instead of dedicated monitoring thread, refresh rate: 24 FPS"
            ),
            configItem=cfg.low_power_monitoring_mode,
            parent=self.taskGroup,
        )

        self.taskGroup.addSettingCard(self.low_power_monitoring_mode_card)
        self.monitor_recognition_roi_card = SwitchSettingCard(
            FIF.SEARCH,
            self.tr("Recognition ROI overlay"),
            self.tr(
                "Draw recognition hit boxes on the monitoring preview during tasks. "
                "This feature consumes significant system resources."
            ),
            configItem=cfg.monitor_recognition_roi_enabled,
            parent=self.taskGroup,
        )
        self.taskGroup.addSettingCard(self.monitor_recognition_roi_card)
        self.add_setting_group(self.taskGroup)

    def initialize_update_settings(self):
        """插入更新设置卡片组（跟原先的 UpdateSettingsSection 等价）。"""
        self.updateGroup = SettingCardGroup(
            self.tr("Update"), self.Setting_scroll_widget
        )

        self.MirrorCard = MirrorCdkLineEditCard(
            icon=FIF.APPLICATION,
            title=self.tr("mirrorchyan CDK"),
            content=self.tr("Enter mirrorchyan CDK for stable update path"),
            holderText=self._get_mirror_holder_text(),
            button_text=self.tr("About Mirror"),
            parent=self.updateGroup,
        )

        self.auto_update = SwitchSettingCard(
            FIF.UPDATE,
            self.tr("Automatically update after startup"),
            self.tr("Automatically download and apply updates once available"),
            configItem=cfg.auto_update,
            parent=self.updateGroup,
        )

        channel_parent = getattr(self, "personalGroup", None) or self.updateGroup
        self.channel_selector = ComboBoxSettingCard(
            cfg.resource_update_channel,
            FIF.UPDATE,
            self.tr("select update channel for resource"),
            self.tr("select the update channel for the resource"),
            texts=["Alpha", "Beta", "Stable"],
            parent=channel_parent,
        )

        self.force_github = SwitchSettingCard(
            FIF.UPDATE,
            self.tr("Force use GitHub"),
            self.tr("Force use GitHub for resource update"),
            configItem=cfg.force_github,
            parent=self.updateGroup,
        )

        self.reset_resource_card = PrimaryPushSettingCard(
            text=self.tr("Reset"),
            icon=FIF.SYNC,
            title=self.tr("Reset resource"),
            content=self.tr("Redownload resource package without version/tag check"),
            parent=self.updateGroup,
        )

        self.github_api_key_card = LineEditCard(
            FIF.LINK,
            self.tr("GitHub API Key"),
            content=self.tr(
                "Personal access tokens increase GitHub API rate limits for update checks."
            ),
            parent=self.updateGroup,
            is_passwork=True,
            num_only=False,
        )
        self.github_api_key_card.lineEdit.setPlaceholderText(
            self.tr("Optional token for authenticated GitHub requests")
        )
        self.github_api_key_card.lineEdit.setText(self._get_github_api_key_text())
        self.github_api_key_card.lineEdit.textChanged.connect(
            self._on_github_api_key_change
        )

        self.proxy = ProxySettingCard(
            FIF.GLOBE,
            self.tr("Use Proxy"),
            self.tr(
                "After filling in the proxy settings, all traffic except that to the Mirror will be proxied."
            ),
            parent=self.updateGroup,
        )

        self._initialize_proxy_controls()
        self._configure_mirror_card()
        self.MirrorCard.lineEdit.textChanged.connect(self._onMirrorCardChange)
        self.reset_resource_card.clicked.connect(self._on_reset_resource_clicked)

        self.updateGroup.addSettingCard(self.MirrorCard)
        self.updateGroup.addSettingCard(self.auto_update)
        self.updateGroup.addSettingCard(self.channel_selector)
        self.updateGroup.addSettingCard(self.force_github)
        self.updateGroup.addSettingCard(self.reset_resource_card)
        self.updateGroup.addSettingCard(self.github_api_key_card)
        self.updateGroup.addSettingCard(self.proxy)

        self.add_setting_group(self.updateGroup)

    def initialize_compatibility_settings(self):
        """添加兼容性/实验功能设置组，默认不推荐开启。"""
        self.compatibility_group = SettingCardGroup(
            self.tr("Experimental / Compatibility"), self.Setting_scroll_widget
        )
        self.multi_resource_adaptation_card = SwitchSettingCard(
            FIF.SETTING,
            self.tr("Multi-resource adaptation"),
            self.tr(
                "Experimental. Enable loading multiple resource bundles; may impact stability."
            ),
            cfg.multi_resource_adaptation,
            self.compatibility_group,
        )

        self.save_screenshot_card = SwitchSettingCard(
            FIF.SAVE_AS,
            self.tr("Save screenshot"),
            self.tr("Save a screenshot when experimental features run"),
            cfg.save_screenshot,
            self.compatibility_group,
        )

        self.log_zip_include_images_card = SwitchSettingCard(
            FIF.PHOTO,
            self.tr("Include images in log zip"),
            self.tr(
                "Include log images when generating log zip package. The number of images included equals the number displayed in the log interface."
            ),
            cfg.log_zip_include_images,
            self.compatibility_group,
        )

        # 初始化时计算描述（按每张图片200KB计算）
        initial_count = (
            cfg.get(cfg.log_max_images) if hasattr(cfg, "log_max_images") else 25
        )
        image_size_kb = 200  # 每张图片200KB
        total_memory_kb = initial_count * image_size_kb
        if total_memory_kb < 1024:
            memory_str = f"{total_memory_kb:.0f} KB"
        else:
            total_memory_mb = total_memory_kb / 1024
            memory_str = f"{total_memory_mb:.2f} MB"
        initial_content = self.tr(
            "Set cache image count, current cache usage: {}"
        ).format(memory_str)

        self.log_max_images_card = SliderSettingCard(
            FIF.PHOTO,
            self.tr("Max log images"),
            initial_content,
            parent=self.compatibility_group,
            minimum=1,
            maximum=300,
            step=1,
            config_item=cfg.log_max_images,
            on_value_changed=self._on_log_max_images_changed,
        )

        self.import_plugin_card = PrimaryPushSettingCard(
            text=self.tr("Import"),
            icon=FIF.FOLDER_ADD,
            title=self.tr("Import plugin"),
            content=self.tr(
                "Import Python plugin file (*.py). Plugin entries will be shown in the left navigation bar."
            ),
            parent=self.compatibility_group,
        )

        self.scan_plugins_card = PrimaryPushSettingCard(
            text=self.tr("Scan"),
            icon=FIF.SYNC,
            title=self.tr("Scan plugins"),
            content=self.tr("Scan plugin directory and load available plugins"),
            parent=self.compatibility_group,
        )

        self.customize_plugin_sidebar_card = PrimaryPushSettingCard(
            text=self.tr("Customize"),
            icon=FIF.SETTING,
            title=self.tr("Custom sidebar plugin display"),
            content=self.tr(
                "Customize plugin visibility and drag order. Extra plugins are grouped into Plugin Collection."
            ),
            parent=self.compatibility_group,
        )

        self.plugin_sidebar_max_visible_card = SliderSettingCard(
            FIF.APPLICATION,
            self.tr("Max sidebar plugins"),
            self.tr("Set how many plugins are displayed directly in the sidebar"),
            parent=self.compatibility_group,
            minimum=1,
            maximum=10,
            step=1,
            config_item=cfg.plugin_sidebar_max_visible,
            on_value_changed=self._on_plugin_sidebar_max_visible_changed,
        )

        self.compatibility_group.addSettingCard(self.multi_resource_adaptation_card)
        self.compatibility_group.addSettingCard(self.save_screenshot_card)
        self.compatibility_group.addSettingCard(self.log_zip_include_images_card)
        self.compatibility_group.addSettingCard(self.log_max_images_card)
        self.compatibility_group.addSettingCard(self.import_plugin_card)
        self.compatibility_group.addSettingCard(self.scan_plugins_card)
        self.compatibility_group.addSettingCard(self.customize_plugin_sidebar_card)
        self.compatibility_group.addSettingCard(self.plugin_sidebar_max_visible_card)
        self.add_setting_group(self.compatibility_group)

    def _on_import_plugin_clicked(self):
        """从实验性功能导入插件文件。"""
        cwd = Path.cwd()
        candidate_dirs = [
            cwd / "app" / "plugins",
            cwd / "ui_plugins",
            cwd / "plugins",
            Path.home(),
        ]
        default_dir = next((d for d in candidate_dirs if d.exists()), Path.home())

        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Select plugin file"),
            str(default_dir),
            self.tr("Python Files (*.py);;All Files (*)"),
        )
        if not path:
            return
        signalBus.plugin_import_requested.emit(path)

    def _on_scan_plugins_clicked(self):
        """请求主窗口扫描并加载插件目录。"""
        signalBus.plugin_scan_requested.emit()

    def _on_customize_plugin_sidebar_clicked(self):
        """打开插件侧栏显示自定义对话框。"""
        main_window = self.window()
        if main_window is None or not hasattr(
            main_window, "get_plugin_customization_snapshot"
        ):
            signalBus.info_bar_requested.emit(
                "warning", self.tr("Plugin customization is currently unavailable")
            )
            return

        plugin_items = main_window.get_plugin_customization_snapshot()
        if not plugin_items:
            signalBus.info_bar_requested.emit(
                "info", self.tr("No plugins loaded")
            )
            return

        dialog = PluginSidebarCustomizationDialog(plugin_items, self.window() or self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        if hasattr(main_window, "apply_plugin_customization"):
            main_window.apply_plugin_customization(dialog.get_result())
            signalBus.info_bar_requested.emit(
                "success", self.tr("Plugin sidebar customization applied")
            )

    def _on_plugin_sidebar_max_visible_changed(self, value: int):
        """侧栏插件显示上限变化时，通知主界面实时刷新。"""
        signalBus.plugin_sidebar_limit_changed.emit(int(value))

    def _initialize_proxy_controls(self):
        """初始化代理控制器展示及默认值。"""
        combox_index = cfg.get(cfg.proxy)
        self.proxy.combobox.setCurrentIndex(combox_index)

        if combox_index == 0:
            self.proxy.input.setText(cfg.get(cfg.http_proxy))
        elif combox_index == 1:
            self.proxy.input.setText(cfg.get(cfg.socks5_proxy))

        self.proxy.combobox.currentIndexChanged.connect(self.proxy_com_change)
        self.proxy.input.textChanged.connect(self.proxy_inp_change)

    def proxy_com_change(self):
        cfg.set(cfg.proxy, self.proxy.combobox.currentIndex())
        if self.proxy.combobox.currentIndex() == 0:
            self.proxy.input.setText(cfg.get(cfg.http_proxy))
        elif self.proxy.combobox.currentIndex() == 1:
            self.proxy.input.setText(cfg.get(cfg.socks5_proxy))

    def proxy_inp_change(self):
        if self.proxy.combobox.currentIndex() == 0:
            cfg.set(cfg.http_proxy, self.proxy.input.text())
        elif self.proxy.combobox.currentIndex() == 1:
            cfg.set(cfg.socks5_proxy, self.proxy.input.text())

    def _configure_mirror_card(self):
        """根据接口能力打开/关闭 mirror CDK 文本域。"""
        metadata = self.interface_data or {}
        mirror_supported = bool(metadata.get("mirrorchyan_rid"))
        if mirror_supported:
            self.MirrorCard.setContent(
                self.tr("Enter mirrorchyan CDK for stable update path")
            )
            self.MirrorCard.lineEdit.setEnabled(True)
        else:
            self.MirrorCard.setContent(
                self.tr(
                    "Resource does not support Mirrorchyan, right-click about mirror to unlock input"
                )
            )
            self.MirrorCard.lineEdit.setEnabled(False)

    def _get_mirror_holder_text(self) -> str:
        encrypted = cfg.get(cfg.Mcdk)
        if not encrypted:
            return ""
        try:
            decrypted = crypto_manager.decrypt_payload(encrypted)
            # 确保返回的是字符串
            if isinstance(decrypted, bytes):
                return decrypted.decode("utf-8", errors="ignore")
            elif isinstance(decrypted, bytearray):
                return decrypted.decode("utf-8", errors="ignore")
            elif isinstance(decrypted, memoryview):
                return bytes(decrypted).decode("utf-8", errors="ignore")
            return str(decrypted)
        except Exception as exc:
            logger.warning("解密 Mirror CDK 失败: %s", exc)
            signalBus.info_bar_requested.emit(
                "warning",
                self.tr("decrypt Mirror CDK failed, please fill in again and save."),
            )
            return ""

    def _onMirrorCardChange(self):
        """处理 Mirror CDK 输入变化，检查并删除行尾空格后保存。"""
        current_text = self.MirrorCard.lineEdit.text()

        # 检查行尾是否有空格，如果有则删除
        if current_text and current_text.rstrip() != current_text:
            # 删除行尾空格
            cleaned_text = current_text.rstrip()
            # 更新输入框内容（不触发信号，避免循环）
            self.MirrorCard.lineEdit.blockSignals(True)
            self.MirrorCard.lineEdit.setText(cleaned_text)
            self.MirrorCard.lineEdit.blockSignals(False)
            current_text = cleaned_text

        # 保存配置
        try:
            encrypted = crypto_manager.encrypt_payload(current_text)
            encrypted_value = (
                encrypted.decode("utf-8", errors="ignore")
                if isinstance(encrypted, bytes)
                else str(encrypted)
            )
            cfg.set(cfg.Mcdk, encrypted_value)
            logger.info("Mirror CDK 已保存")
        except Exception as exc:
            logger.error("加密 Mirror CDK 失败: %s", exc)
            signalBus.info_bar_requested.emit(
                "error", self.tr("Failed to save Mirror CDK: {}").format(str(exc))
            )
            return

    def _get_github_api_key_text(self) -> str:
        stored_value = cfg.get(cfg.github_api_key) or ""
        if not stored_value:
            return ""
        try:
            token_text = crypto_manager.decrypt_text(
                stored_value, fallback_to_plaintext=True
            ).strip()
        except Exception as exc:
            logger.warning("读取 GitHub API Key 失败: %s", exc)
            signalBus.info_bar_requested.emit(
                "warning",
                self.tr("Failed to read GitHub token, please save it again."),
            )
            return ""
        if token_text and not crypto_manager.is_encrypted_text(stored_value):
            try:
                cfg.set(cfg.github_api_key, crypto_manager.encrypt_text(token_text))
                logger.info("检测到旧版明文 GitHub API Key，已自动迁移为加密存储")
            except Exception as exc:
                logger.warning("迁移 GitHub API Key 加密存储失败: %s", exc)
        return token_text

    def _on_github_api_key_change(self, text: str):
        token_text = str(text).strip()
        if not token_text:
            cfg.set(cfg.github_api_key, "")
            return
        try:
            cfg.set(cfg.github_api_key, crypto_manager.encrypt_text(token_text))
        except Exception as exc:
            logger.error("加密 GitHub API Key 失败: %s", exc)
            signalBus.info_bar_requested.emit(
                "error", self.tr("Failed to save GitHub token: {}.").format(str(exc))
            )

    def _refresh_header_from_interface(self) -> None:
        """
        使用当前任务的 interface 数据刷新头部展示（资源信息视角）。
        """
        # 每次刷新时都从服务协调器重新获取一次最新的 interface 数据，避免使用旧缓存
        latest_metadata = self._get_interface_metadata()
        if latest_metadata:
            self.interface_data = latest_metadata
        metadata = self.interface_data or {}
        icon_path = metadata.get("icon", "")
        name = metadata.get("name", "")
        display_name = name
        try:
            from app.core.service.interface_manager import get_interface_manager

            display_name = get_interface_manager().resolve_display_name(
                name or self.tr("ChainFlow Assistant")
            )
        except Exception as exc:
            logger.debug("解析 interface 展示名失败，使用原始名称: %s", exc)
        # 保存项目名称，用于更新日志等功能
        self.name = name if name else "MFW_CFA"
        mah_current_version = metadata.get("version", "0.0.1")
        version_pattern = re.compile(
            r"^v?\d+(?:\.\d+){1,3}(?:[-._][0-9A-Za-z]+)*$",
            re.IGNORECASE,
        )
        if not version_pattern.match(str(mah_current_version or "")):
            fallback_version = cfg.get(cfg.latest_update_version) or UI_VERSION
            logger.warning(
                "检测到异常构建版本显示值: %s，回退展示为 %s",
                mah_current_version,
                fallback_version,
            )
            mah_current_version = str(fallback_version or "0.0.1")
        resource_version = metadata.get("resource_version", mah_current_version)
        mah_latest_version = cfg.get(cfg.latest_update_version) or mah_current_version
        latest_resource_version = (
            cfg.get(cfg.latest_resource_update_version) or resource_version
        )
        license_value = metadata.get("license", "None License")
        github = metadata.get("github", metadata.get("url", ""))
        description = metadata.get("description", "")
        contact = metadata.get("contact", "")

        self.resource_name_label.setText(display_name)
        # 当前版本 / 最新版本 / UI版本 / MaaFW版本 水平展示
        from maa.library import Library

        maafw_version = Library.version()
        separator_html = ' <span style="color: rgba(255, 255, 255, 0.45);">|</span> '
        line1_html = separator_html.join(
            [
                escape(self.tr("Resource version: ") + str(resource_version)),
                escape(
                    self.tr("Latest resource version: ")
                    + str(latest_resource_version)
                ),
            ]
        )
        line2_html = separator_html.join(
            [
                escape(self.tr("Current version: ") + str(mah_current_version)),
                escape(self.tr("Latest version: ") + str(mah_latest_version)),
            ]
        )
        line3_html = separator_html.join(
            [
                escape(self.tr("UI version: ") + str(mah_current_version)),
                escape(self.tr("MaaFW version: ") + str(maafw_version)),
            ]
        )
        base_line_html = "<br/>".join([line1_html, line2_html, line3_html])

        update_notices: list[str] = []
        if self._has_resource_update:
            update_notices.append(
                self._build_update_notice_html(
                    "资源更新: ",
                    self._latest_resource_update_version
                    or str(latest_resource_version),
                )
            )
        if self._has_software_update:
            update_notices.append(
                self._build_update_notice_html(
                    "本体更新: ",
                    self._latest_software_update_version or str(mah_latest_version),
                )
            )

        if update_notices:
            self.version_label.setText(
                base_line_html + "<br/>" + separator_html.join(update_notices)
            )
        else:
            self.version_label.setText(base_line_html)
        self._apply_markdown_to_label(self.description_label, description)
        self._apply_markdown_to_label(
            self.contact_label, self._linkify_contact_urls(contact)
        )
        self._github_url = github
        self._license_content = license_value
        self.license_button.setText(self.tr("License"))
        self._apply_header_icon(icon_path)

    def _refresh_header_as_mfw(self) -> None:
        """
        使用「MFW-ChainFlow Assistant」本体的信息刷新头部展示（宿主应用视角）。
        """
        icon_path = "app/assets/icons/logo.png"
        name = self.tr("MFW-ChainFlow Assistant")
        self.name = "MFW_CFA"
        # 当前版本优先从 interface["version"] 读取（热更新会同步该字段），
        # 降级使用 UI_VERSION 静态常量（PyInstaller 打包后位于 base_library.zip 内无法热更）
        interface_version = self._get_interface_metadata().get("version", "")
        current_version = str(interface_version or UI_VERSION)
        license_value = "GNU Affero General Public License v3.0"
        for license in ["MAH_LICENSE", "MFW_LICENSE", "LICENSE"]:
            if Path(license).is_file():
                with open(license, "r", encoding="utf-8") as f:
                    license_value = f.read()
                break

        github = "https://github.com/overflow65537/MFW-PyQt6"
        description = self.tr(
            "MFW-ChainFlow Assistant provides a visual orchestrator for MaaFramework "
            "users, covering configuration management, scheduling, notifications and "
            "custom extensions."
        )
        # 使用 html 格式化的联系方式，方便点击跳转
        contact = (
            "[GitHub](https://github.com/overflow65537/MFW-PyQt6)  ·  "
            "[Issues](https://github.com/overflow65537/MFW-PyQt6/issues)"
        )

        self.resource_name_label.setText(name)
        # 当前版本 / 最新版本 / UI版本 / MaaFW版本 水平展示
        from maa.library import Library

        maafw_version = Library.version()
        separator_html = ' <span style="color: rgba(255, 255, 255, 0.45);">|</span> '
        base_line_html = separator_html.join(
            [
                escape(self.tr("Current version: ") + str(current_version)),
                escape(self.tr("MaaFW version: ") + str(maafw_version)),
            ]
        )

        update_notices: list[str] = []
        if self._has_software_update:
            update_notices.append(
                self._build_update_notice_html(
                    "本体更新: ", self._latest_software_update_version
                )
            )
        if self._has_resource_update:
            update_notices.append(
                self._build_update_notice_html(
                    "资源更新: ", self._latest_resource_update_version
                )
            )

        if update_notices:
            self.version_label.setText(
                base_line_html + "<br/>" + separator_html.join(update_notices)
            )
        else:
            self.version_label.setText(base_line_html)
        self._apply_markdown_to_label(self.description_label, description)
        self._apply_markdown_to_label(
            self.contact_label, self._linkify_contact_urls(contact)
        )
        self._github_url = github
        self._license_content = license_value
        self.license_button.setText(self.tr("License"))
        self._apply_header_icon(icon_path)

    def _refresh_update_header(self) -> None:
        """
        根据多资源适配开关，在「资源信息」与「MFW 信息」之间切换头部展示。

        - multi_resource_adaptation = False: 显示当前任务资源的 interface 信息
        - multi_resource_adaptation = True: 显示 MFW-ChainFlow Assistant 本体信息
        """
        if cfg.get(cfg.multi_resource_adaptation):
            self._refresh_header_as_mfw()
        else:
            self._refresh_header_from_interface()

    def _get_interface_metadata(self):
        """从服务协调器的任务服务获取 interface 数据。"""
        if not self._service_coordinator:
            return {}
        interface_data = getattr(self._service_coordinator.task, "interface", None)
        return interface_data or {}

    @staticmethod
    def _build_update_notice_html(label: str, version: str) -> str:
        """构造更新提醒红字 HTML。"""
        return (
            '<span style="color: #ff4d4f; font-weight: 600;">'
            + escape(str(label or ""))
            + escape(str(version or ""))
            + "</span>"
        )

    def _get_project_name(self) -> str:
        return resolve_project_name(self._get_interface_metadata(), cached_name=getattr(self, "name", None))

    def _apply_theme_from_config(self):
        """确保设置界面初始化时与全局主题同步。"""
        theme_mode = cfg.get(cfg.themeMode)
        if theme_mode:
            try:
                setTheme(theme_mode)
            except Exception as exc:
                logger.warning("应用主题模式失败: %s", exc)

        theme_color_item = getattr(cfg, "themeColor", None)
        if theme_color_item:
            theme_color = cfg.get(theme_color_item)
            if theme_color:
                try:
                    setThemeColor(theme_color)
                except Exception as exc:
                    logger.warning("应用主题色失败: %s", exc)

    def _apply_interface_font(self):
        """略微放大设置界面的默认字体以改善可读性。"""
        font = self.font()
        base_size = font.pointSize()
        if base_size <= 0:
            # 如果 pointSize() 返回 -1，说明字体使用像素大小模式
            # 在这种情况下，创建一个新的使用点大小的字体对象
            pixel_size = font.pixelSize()
            if pixel_size > 0:
                # 像素大小转点大小的近似转换（1 点 ≈ 1.33 像素）
                base_size = max(10, int(pixel_size * 0.75))
            else:
                base_size = 10
            # 创建新字体，明确使用点大小模式
            font = QFont(font.family(), base_size + 2)
        else:
            # 字体已使用点大小模式，直接增加点大小
            font.setPointSize(base_size + 2)
        self.setFont(font)

    def _choose_home_cover_image(self):
        """弹出文件选择器选择首页封面图。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Select home cover image"),
            str(Path.home()),
            self.tr("Images (*.png *.jpg *.jpeg *.bmp *.webp)"),
        )
        if not path:
            return
        self._update_home_cover_image(path)


    def _clear_home_cover_image(self):
        """清除首页封面图配置。"""
        if not hasattr(self, "home_cover_image_card"):
            return
        self._update_home_cover_image("")


    def _on_home_cover_path_editing_finished(self):
        """手动输入首页封面路径后校验并应用。"""
        if not hasattr(self, "home_cover_image_card"):
            return
        path = self.home_cover_image_card.lineEdit.text().strip()
        if not path:
            self._update_home_cover_image("")
            return
        self._update_home_cover_image(path, notify_missing=True)


    def _update_home_cover_image(self, path: str, notify_missing: bool = False):
        """更新配置中的首页封面图路径并通知首页。"""
        normalized = str(Path(path).expanduser()) if path else ""
        if normalized and not Path(normalized).is_file():
            if notify_missing:
                signalBus.info_bar_requested.emit(
                    "warning", self.tr("Image file does not exist")
                )
            previous = cfg.get(cfg.home_cover_image_path) or ""
            self.home_cover_image_card.lineEdit.setText(previous)
            self.home_cover_image_card.lineEdit.setToolTip(previous)
            return

        cfg.set(cfg.home_cover_image_path, normalized)
        self.home_cover_image_card.lineEdit.setText(normalized)
        self.home_cover_image_card.lineEdit.setToolTip(normalized)
        signalBus.home_cover_image_changed.emit(normalized)


    def _choose_background_image(self):
        """弹出文件选择器选择背景图。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Select background image"),
            str(Path.home()),
            self.tr("Images (*.png *.jpg *.jpeg *.bmp *.webp)"),
        )
        if not path:
            return
        self._update_background_image(path)

    def _clear_background_image(self):
        """清除当前背景图配置并同步到主界面。"""
        if not hasattr(self, "background_image_card"):
            return
        self._update_background_image("")

    def _on_update_ui_clicked(self) -> None:
        """更新 UI 按钮点击回调，占位接口，后续可在此实现 UI 更新逻辑。"""
        signalBus.info_bar_requested.emit(
            "info",
            self.tr("UI update feature is not implemented yet."),
        )

    def run_multi_resource_post_enable_tasks(self) -> None:
        """开启多资源适配后执行的后续操作占位方法。

        当前仅作为占位，后续可在此实现多配置资源目录重建等逻辑。

        注意：此方法具有幂等性，即使重复调用也不会重复执行迁移操作。
        """
        # 启用多资源适配后，显示"更新 UI"按钮，并通知主界面刷新标题等信息，
        # 同时隐藏多资源适配开关，避免重复误操作。
        self.multi_resource_adaptation_card.setEnabled(False)
        self.reset_resource_card.setEnabled(False)
        signalBus.title_changed.emit()
        self._refresh_update_header()

        # 检查是否已经迁移过，避免重复执行迁移操作
        if self._is_bundle_migration_completed():
            logger.info("检测到 bundle 迁移已完成，跳过迁移操作")
        else:
            logger.info("开始执行 bundle 迁移操作")
            self._move_bundle()

    def _is_bundle_migration_completed(self) -> bool:
        """
        检查 bundle 迁移是否已完成。

        通过检查以下条件判断：
        1. bundle 目录是否存在且包含文件
        2. multi_config.json 中是否已配置了 bundle 路径

        Returns:
            True 如果迁移已完成，False 如果未完成
        """
        # 读取 interface.json 获取项目名称
        interface_file = Path.cwd() / "interface.json"
        if not interface_file.exists():
            logger.debug("未找到 interface.json，无法检查迁移状态")
            return False

        try:
            with open(interface_file, "r", encoding="utf-8") as f:
                interface = json.load(f)
        except Exception as e:
            logger.warning(f"读取 interface.json 失败: {e}，无法检查迁移状态")
            return False

        name = interface.get("name", "")
        if not name:
            logger.debug("interface.json 中未找到 name 字段，无法检查迁移状态")
            return False

        # 检查 bundle 目录是否存在且包含文件
        bundle_dir = Path.cwd() / "bundle" / name
        if bundle_dir.exists() and bundle_dir.is_dir():
            # 检查目录中是否有文件（排除隐藏文件和目录本身）
            has_files = any(
                item.is_file() and not item.name.startswith(".")
                for item in bundle_dir.iterdir()
            )
            if has_files:
                logger.debug(f"检测到 bundle 目录已存在且包含文件: {bundle_dir}")
                # 进一步检查配置是否已更新
                if self._is_bundle_config_updated(name):
                    logger.debug("bundle 配置已更新，迁移已完成")
                    return True

        return False

    def _is_bundle_config_updated(self, bundle_name: str) -> bool:
        """
        检查 multi_config.json 中是否已配置了指定 bundle 的路径。

        Args:
            bundle_name: bundle 名称

        Returns:
            True 如果配置已更新，False 如果未更新
        """
        if not self._service_coordinator:
            return False

        try:
            main_config_path = self._service_coordinator.config_repo.main_config_path
            if not main_config_path.exists():
                return False

            with open(main_config_path, "r", encoding="utf-8") as f:
                config_data = json.load(f)

            # 检查 bundle 配置是否存在且路径正确
            bundle_config = config_data.get("bundle", {})
            if not isinstance(bundle_config, dict):
                return False

            bundle_info = bundle_config.get(bundle_name)
            if not isinstance(bundle_info, dict):
                return False

            bundle_path = bundle_info.get("path", "")
            expected_path = f"./bundle/{bundle_name}"

            # 路径匹配（支持相对路径和绝对路径的变体）
            if bundle_path == expected_path or bundle_path.endswith(
                f"/bundle/{bundle_name}"
            ):
                logger.debug(
                    f"检测到 bundle 配置已更新: {bundle_name} -> {bundle_path}"
                )
                return True

        except Exception as e:
            logger.warning(f"检查 bundle 配置时出错: {e}")
            return False

        return False

    def _update_bundle_config_internal(self, name: str, bundle_dir: Path):
        """
        更新 multi_config.json 中的 bundle 配置（内部方法）。

        在文件移动到 bundle 目录后，更新主配置文件中对应 bundle 的路径。

        Args:
            name: bundle 名称（从 interface.json 中获取）
            bundle_dir: bundle 目录路径
        """
        if not self._service_coordinator:
            logger.error("service_coordinator 未初始化，无法更新 bundle 配置")
            return

        if not name:
            logger.error("bundle 名称为空，无法更新配置")
            return

        # 检查当前配置中的路径
        current_path = None
        try:
            bundle_info = self._service_coordinator.config_service.get_bundle(name)
            current_path = bundle_info.get("path", "")
        except (FileNotFoundError, Exception) as e:
            logger.debug(f"获取当前 bundle 配置失败（可能不存在）: {e}")

        # 构建新的 bundle 路径（相对于项目根目录）
        bundle_path = f"./bundle/{name}"

        # 如果当前路径是 "./" 或空，或者路径不正确，则强制更新
        needs_update = False
        if not current_path or current_path == "./" or current_path == ".":
            logger.info(
                f"检测到 bundle 路径为 '{current_path}'，需要更新为 '{bundle_path}'"
            )
            needs_update = True
        elif current_path != bundle_path and not current_path.endswith(
            f"/bundle/{name}"
        ):
            logger.info(
                f"检测到 bundle 路径不正确 '{current_path}'，需要更新为 '{bundle_path}'"
            )
            needs_update = True
        else:
            logger.info(f"bundle 配置已正确，跳过更新: {name} -> {current_path}")
            return

        if needs_update:
            # 更新 multi_config.json 中的 bundle 配置
            success = self._service_coordinator.update_bundle_path(
                bundle_name=name,
                new_path=bundle_path,
                bundle_display_name=name,
            )

            if success:
                logger.info(f"已更新 bundle 配置: {name} -> {bundle_path}")
            else:
                logger.error(f"更新 bundle 配置失败: {name}")

    def _move_bundle(self):
        """
        移动指定文件到 bundle 目录。

        将当前目录下不在排除列表中的文件移动到 bundle/{name}/ 目录。
        - 排除列表包括：bundle、release_notes、update、config、debug 等系统目录
        - 以及 file_list.txt 中列出的文件（这些是 MFW 本体文件，不应移动）

        注意：此方法具有幂等性，如果目标目录已存在且包含文件，会跳过迁移。
        """
        import shutil

        # 排除目标（系统目录和关键文件）
        exclude_names = {
            "bundle",
            "release_notes",
            "update",
            "config",
            "debug",
            "MFW_Updater1.exe",
            "MFW_Updater1",
            "file_list.txt",  # 排除列表文件本身
        }

        # 读取 interface.json 获取项目名称
        interface_file = Path.cwd() / "interface.json"
        if not interface_file.exists():
            logger.error("未找到 interface.json，无法确定 bundle 目录名称")
            return

        try:
            with open(interface_file, "r", encoding="utf-8") as f:
                interface = json.load(f)
        except Exception as e:
            logger.error(f"读取 interface.json 失败: {e}")
            return

        name = interface.get("name", "")
        if not name:
            logger.error("interface.json 中未找到 name 字段")
            return

        bundle_dir = Path.cwd() / "bundle" / name

        # 检查是否已经迁移过：如果目标目录已存在且包含文件，则跳过迁移，但仍需更新配置
        skip_migration = False
        if bundle_dir.exists() and bundle_dir.is_dir():
            has_files = any(
                item.is_file() and not item.name.startswith(".")
                for item in bundle_dir.iterdir()
            )
            if has_files:
                logger.info(
                    f"检测到 bundle 目录已存在且包含文件，跳过迁移: {bundle_dir}"
                )
                skip_migration = True

        if not skip_migration:
            bundle_dir.mkdir(parents=True, exist_ok=True)
            logger.info(f"准备将文件移动到: {bundle_dir}")

        # 读取 file_list.txt，构建排除文件路径集合
        # file_list.txt 中包含的是文件路径（相对或绝对），需要转换为规范化的路径集合
        # 注意：只排除 file_list.txt 中列出的确切路径，不排除同名文件
        excluded_file_paths = set()
        file_list_path = Path.cwd() / "file_list.txt"
        if file_list_path.exists():
            try:
                with open(file_list_path, "r", encoding="utf-8") as f:
                    file_list = [line.strip() for line in f.readlines() if line.strip()]
                for file_path_str in file_list:
                    file_path = Path(file_path_str)
                    # 如果是相对路径，转换为绝对路径
                    if not file_path.is_absolute():
                        file_path = Path.cwd() / file_path
                    # 规范化路径并添加到排除集合
                    if file_path.exists() and file_path.is_file():
                        excluded_file_paths.add(file_path.resolve())
                        logger.debug(f"排除文件（完整路径）: {file_path.resolve()}")
            except Exception as e:
                logger.warning(f"读取 file_list.txt 失败: {e}，继续执行")

        def _should_exclude_path(path: Path) -> bool:
            """检查路径是否应该被排除"""
            # 首先检查文件名是否在系统排除列表中（系统目录和关键文件）
            if path.name in exclude_names:
                return True
            # 然后检查完整路径是否在 file_list.txt 中（只排除确切路径，不排除同名文件）
            resolved_path = path.resolve()
            if resolved_path in excluded_file_paths:
                return True
            return False

        def _has_movable_content(dir_path: Path) -> bool:
            """检查目录内是否有需要移动的内容（不在排除列表且不在 file_list.txt 中）"""
            try:
                for item in dir_path.rglob("*"):
                    # 跳过目录本身
                    if item == dir_path:
                        continue
                    # 只检查文件
                    if item.is_file():
                        if not _should_exclude_path(item):
                            return True
            except Exception as e:
                logger.warning(f"检查目录内容时出错 {dir_path}: {e}")
            return False

        # 遍历当前目录下的所有文件和目录（如果跳过迁移，则不需要移动文件）
        moved_count = 0
        if skip_migration:
            logger.info("跳过文件移动，直接更新配置")
        else:
            for item in Path.cwd().iterdir():
                # 跳过排除列表中的项目
                if item.name in exclude_names:
                    logger.debug(f"跳过排除项: {item.name}")
                    continue

                # 处理目录：检查目录内容，如果有需要移动的内容则移动整个目录
                if item.is_dir():
                    if _has_movable_content(item):
                        # 目录内包含需要移动的内容，移动整个目录
                        try:
                            target_path = bundle_dir / item.name
                            # 如果目标已存在，先删除或重命名
                            if target_path.exists():
                                logger.warning(
                                    f"目标目录已存在: {target_path}，将被覆盖"
                                )
                                if target_path.is_dir():
                                    shutil.rmtree(target_path)
                                else:
                                    target_path.unlink()

                            shutil.move(str(item), str(bundle_dir))
                            moved_count += 1
                            logger.info(f"已移动目录: {item.name} -> {bundle_dir}")
                        except Exception as e:
                            logger.error(f"移动目录失败 {item.name}: {e}")
                    else:
                        logger.debug(f"跳过目录（无需要移动的内容）: {item.name}")
                    continue

                # 移动文件到 bundle 目录
                try:
                    # 检查文件是否在 file_list.txt 中（完整路径检查）
                    if _should_exclude_path(item):
                        logger.debug(f"跳过文件（在排除列表中）: {item.name}")
                        continue

                    target_path = bundle_dir / item.name
                    # 如果目标已存在，先删除或重命名
                    if target_path.exists():
                        logger.warning(f"目标文件已存在: {target_path}，将被覆盖")
                        if target_path.is_file():
                            target_path.unlink()
                        else:
                            shutil.rmtree(target_path)

                    shutil.move(str(item), str(bundle_dir))
                    moved_count += 1
                    logger.info(f"已移动: {item.name} -> {bundle_dir}")
                except Exception as e:
                    logger.error(f"移动文件失败 {item.name}: {e}")

        if not skip_migration:
            logger.info(f"文件移动完成，共移动 {moved_count} 个文件到 {bundle_dir}")

        # 文件移动完成后（或跳过迁移时），更新 multi_config.json 中的 bundle 配置
        # 此时 name 和 bundle_dir 已经确定，可以直接更新配置
        self._update_bundle_config_internal(name, bundle_dir)

    def _confirm_enable_multi_resource(self) -> bool:
        """开启多资源适配前进行二次确认"""
        confirm_dialog = MessageBoxBase(self)
        confirm_dialog.widget.setMinimumWidth(420)
        confirm_dialog.widget.setMinimumHeight(200)

        title = BodyLabel(self.tr("Enable multi-resource adaptation?"), confirm_dialog)
        title.setStyleSheet("font-weight: 600;")
        desc = BodyLabel(
            self.tr(
                "After enabling the multi-configuration feature, the resource "
                "directories will be reconfigured. This operation is irreversible; "
                "please proceed with caution."
            ),
            confirm_dialog,
        )
        desc.setWordWrap(True)

        confirm_dialog.viewLayout.addWidget(title)
        confirm_dialog.viewLayout.addSpacing(6)
        confirm_dialog.viewLayout.addWidget(desc)

        wait_seconds = 5
        base_yes_text = self.tr("Enable")
        confirm_dialog.yesButton.setText(f"{base_yes_text} ({wait_seconds}s)")
        confirm_dialog.cancelButton.setText(self.tr("Cancel"))

        # 在 5 秒倒计时结束前禁用确认按钮，防止误触
        confirm_dialog.yesButton.setEnabled(False)

        def _unlock_yes_button(remaining: int):
            # 对话框已关闭则不再更新
            if not confirm_dialog.isVisible():
                return

            if remaining > 0:
                confirm_dialog.yesButton.setText(f"{base_yes_text} ({remaining}s)")
                QTimer.singleShot(1000, lambda: _unlock_yes_button(remaining - 1))
            else:
                confirm_dialog.yesButton.setText(base_yes_text)
                confirm_dialog.yesButton.setEnabled(True)

        QTimer.singleShot(0, lambda: _unlock_yes_button(wait_seconds - 1))

        return confirm_dialog.exec() == QDialog.DialogCode.Accepted

    def _on_background_path_editing_finished(self):
        """手动输入背景图路径后校验并应用。"""
        if not hasattr(self, "background_image_card"):
            return
        path = self.background_image_card.lineEdit.text().strip()
        if not path:
            self._update_background_image("")
            return
        self._update_background_image(path, notify_missing=True)

    def _update_background_image(self, path: str, notify_missing: bool = False):
        """更新配置中的背景图路径并通知主窗口。"""
        normalized = str(Path(path).expanduser()) if path else ""
        if normalized and not Path(normalized).is_file():
            if notify_missing:
                signalBus.info_bar_requested.emit(
                    "warning", self.tr("Image file does not exist")
                )
            # 回滚到上一次有效的路径
            previous = cfg.get(cfg.background_image_path) or ""
            self.background_image_card.lineEdit.setText(previous)
            self.background_image_card.lineEdit.setToolTip(previous)
            return

        cfg.set(cfg.background_image_path, normalized)
        self.background_image_card.lineEdit.setText(normalized)
        self.background_image_card.lineEdit.setToolTip(normalized)
        signalBus.background_image_changed.emit(normalized)

    def _on_background_opacity_changed(self, value: int):
        """调整背景透明度并实时应用。"""
        try:
            value_int = int(value)
        except (TypeError, ValueError):
            value_int = 80
        value_int = max(0, min(100, value_int))
        signalBus.background_opacity_changed.emit(value_int)

    def _on_multi_resource_adaptation_changed(self, checked: bool):
        """处理多资源适配开关状态变更，开启前给出二次确认。"""
        if self._suppress_multi_resource_signal:
            return

        if checked:
            if not self._confirm_enable_multi_resource():
                self._suppress_multi_resource_signal = True
                self.multi_resource_adaptation_card.setChecked(False)
                self._suppress_multi_resource_signal = False
                cfg.set(cfg.multi_resource_adaptation, False)
                return
            # 先写入配置，确保其他组件在收到信号时能立即读取到最新状态（例如主窗口立刻关闭公告功能）
            cfg.set(cfg.multi_resource_adaptation, True)
            # 二次确认通过后，执行多资源适配启用后的后续操作
            self.run_multi_resource_post_enable_tasks()
            # 通知主界面等组件：多资源适配已启用，可初始化相关界面
            try:
                signalBus.multi_resource_adaptation_enabled.emit()
            except Exception as exc:
                logger.warning(
                    f"发射 multi_resource_adaptation_enabled 信号失败: {exc}"
                )
            return

        cfg.set(cfg.multi_resource_adaptation, bool(checked))

    def _on_save_screenshot_changed(self, checked: bool):
        """保存截图开关，无需二次确认。"""
        cfg.set(cfg.save_screenshot, bool(checked))

    def _on_log_max_images_changed(self, value: int):
        """日志图片数量改变时的回调，动态更新描述"""
        # 按每张图片200KB计算
        image_size_kb = 200  # 每张图片200KB
        total_memory_kb = value * image_size_kb

        # 格式化内存大小显示
        if total_memory_kb < 1024:
            memory_str = f"{total_memory_kb:.0f} KB"
        else:
            total_memory_mb = total_memory_kb / 1024
            memory_str = f"{total_memory_mb:.2f} MB"

        # 更新描述文本
        content = self.tr("Set cache image count, current cache usage: {}").format(
            memory_str
        )

        if hasattr(self, "log_max_images_card"):
            if hasattr(self.log_max_images_card, "setContent"):
                self.log_max_images_card.setContent(content)
            elif hasattr(self.log_max_images_card, "contentLabel"):
                self.log_max_images_card.contentLabel.setText(content)

    def _update_notice_card_status(self, notice_type: str):
        """更新通知卡片的状态显示"""
        if notice_type == "DingTalk":
            if cfg.get(cfg.Notice_DingTalk_status):
                content = self.tr("DingTalk Notification Enabled")
            else:
                content = self.tr("DingTalk Notification Disabled")
            self.dingtalk_noticeTypeCard.setContent(content)
        elif notice_type == "Lark":
            if cfg.get(cfg.Notice_Lark_status):
                content = self.tr("Lark Notification Enabled")
            else:
                content = self.tr("Lark Notification Disabled")
            self.lark_noticeTypeCard.setContent(content)
        elif notice_type == "SMTP":
            if cfg.get(cfg.Notice_SMTP_status):
                content = self.tr("SMTP Notification Enabled")
            else:
                content = self.tr("SMTP Notification Disabled")
            self.SMTP_noticeTypeCard.setContent(content)
        elif notice_type == "WxPusher":
            if cfg.get(cfg.Notice_WxPusher_status):
                content = self.tr("WxPusher Notification Enabled")
            else:
                content = self.tr("WxPusher Notification Disabled")
            self.WxPusher_noticeTypeCard.setContent(content)
        elif notice_type == "QYWX":
            if cfg.get(cfg.Notice_QYWX_status):
                content = self.tr("QYWX Notification Enabled")
            else:
                content = self.tr("QYWX Notification Disabled")
            self.QYWX_noticeTypeCard.setContent(content)
        elif notice_type == "Gotify":
            if cfg.get(cfg.Notice_Gotify_status):
                content = self.tr("Gotify Notification Enabled")
            else:
                content = self.tr("Gotify Notification Disabled")
            self.gotify_noticeTypeCard.setContent(content)

        elif notice_type == "Webhook":
            content = (self.tr("Webhook Notification Enabled")
                       if cfg.get(cfg.Notice_Webhook_status)
                       else self.tr("Webhook Notification Disabled"))
            self.webhook_noticeTypeCard.setContent(content)

        elif notice_type == "OneBot":
            content = (self.tr("OneBot Notification Enabled")
                       if cfg.get(cfg.Notice_OneBot_status)
                       else self.tr("OneBot Notification Disabled"))
            self.onebot_noticeTypeCard.setContent(content)

    def _on_dingtalk_notice_clicked(self):
        """处理钉钉通知卡片点击事件"""
        parent = self.window() or self
        dialog = DingTalkNoticeType(parent)
        print("AAAAAAAAAAAA")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("DingTalk")

    def _on_lark_notice_clicked(self):
        """处理飞书通知卡片点击事件"""
        parent = self.window() or self
        dialog = LarkNoticeType(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("Lark")

    def _on_smtp_notice_clicked(self):
        """处理 SMTP 通知卡片点击事件"""
        parent = self.window() or self
        dialog = SMTPNoticeType(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("SMTP")

    def _on_wxpusher_notice_clicked(self):
        """处理 WxPusher 通知卡片点击事件"""
        parent = self.window() or self
        dialog = WxPusherNoticeType(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("WxPusher")

    def _on_qywx_notice_clicked(self):
        """处理企业微信通知卡片点击事件"""
        parent = self.window() or self
        dialog = QYWXNoticeType(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("QYWX")

    def _on_gotify_notice_clicked(self):
        """处理Gotify通知卡片点击事件"""
        parent = self.window() or self
        dialog = GotifyNoticeType(parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("Gotify")

    def _on_webhook_notice_clicked(self):
        dialog = WebhookNoticeType(self.window() or self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("Webhook")

    def _on_onebot_notice_clicked(self):
        dialog = OneBotNoticeType(self.window() or self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_notice_card_status("OneBot")

    def _on_notice_timing_clicked(self):
        """处理通知时机设置卡片点击事件"""
        parent = self.window() or self
        dialog = NoticeTimingDialog(parent)
        dialog.exec()

    def __showRestartTooltip(self):
        """显示重启提示。"""
        signalBus.info_bar_requested.emit(
            "info", self.tr("Configuration takes effect after restart")
        )

    def __connectSignalToSlot(self):
        """连接信号到对应的槽函数。"""
        cfg.appRestartSig.connect(self.__showRestartTooltip)

        self.run_after_startup.checkedChanged.connect(self._onRunAfterStartupCardChange)

        cfg.themeChanged.connect(setTheme)
        self.themeColorCard.colorChanged.connect(lambda c: setThemeColor(c))
        self.micaCard.checkedChanged.connect(signalBus.micaEnableChanged)
        self.multi_resource_adaptation_card.checkedChanged.connect(
            self._on_multi_resource_adaptation_changed
        )
        self.save_screenshot_card.checkedChanged.connect(
            self._on_save_screenshot_changed
        )
        self.import_plugin_card.clicked.connect(self._on_import_plugin_clicked)
        self.scan_plugins_card.clicked.connect(self._on_scan_plugins_clicked)
        self.customize_plugin_sidebar_card.clicked.connect(
            self._on_customize_plugin_sidebar_clicked
        )
        self._apply_theme_from_config()

    def _onRunAfterStartupCardChange(self):
        """根据输入更新启动前运行的程序脚本路径。"""
        cfg.set(cfg.run_after_startup, self.run_after_startup.isChecked())

    def _init_updater(self):
        """初始化更新器对象并绑定信号"""
        if not self._service_coordinator:
            logger.warning("service_coordinator 未初始化，跳过更新器初始化")
            return

        # 创建更新器
        interface = self._service_coordinator.task.interface or {}
        self._updater = Update(
            service_coordinator=self._service_coordinator,
            stop_signal=signalBus.update_stopped,
            progress_signal=signalBus.update_progress,
            info_bar_signal=signalBus.info_bar_requested,
            interface=interface,
            update_target="software",
        )

        # 绑定信号
        signalBus.update_progress.connect(self._on_download_progress)
        signalBus.update_stopped.connect(self._on_update_stopped)

        logger.info("更新器初始化完成")

    def _init_update_checker(self):
        """在后台检查资源更新，并在完成后回传结果"""
        if not self._service_coordinator:
            logger.warning("service_coordinator 未初始化，跳过更新检查器")
            return
        skip_checker, reason = self._should_skip_update_checker()
        if skip_checker:
            logger.info("跳过更新检查器启动：%s", reason)
            return
        # 使用 Update 本身的仅检查模式进行后台检查，不触发下载与热更新流程
        interface = self._service_coordinator.task.interface or {}
        self._update_checker = Update(
            service_coordinator=self._service_coordinator,
            stop_signal=signalBus.update_stopped,
            progress_signal=signalBus.update_progress,
            info_bar_signal=signalBus.info_bar_requested,
            interface=interface,
            force_full_download=False,
            check_only=True,
            update_target="software",
        )
        # 仅检查模式下，Update 不会发出 InfoBar / 进度相关信号，只通过 check_result_ready 返回结果
        self._update_checker.check_result_ready.connect(self._on_update_check_result)
        self._update_checker.finished.connect(self._update_checker.deleteLater)
        self._update_checker.start()

    def _init_resource_update_checker(self):
        """在后台检查资源最新版本，并回传结果用于头部展示。"""
        if not self._service_coordinator:
            logger.warning("service_coordinator 未初始化，跳过资源更新检查器")
            return
        interface = self._service_coordinator.task.interface or {}
        self._resource_update_checker = Update(
            service_coordinator=self._service_coordinator,
            stop_signal=signalBus.update_stopped,
            progress_signal=signalBus.update_progress,
            info_bar_signal=signalBus.info_bar_requested,
            interface=interface,
            force_full_download=False,
            check_only=True,
            update_target="resource",
        )
        self._resource_update_checker.check_result_ready.connect(
            self._on_resource_update_check_result
        )
        self._resource_update_checker.finished.connect(
            self._resource_update_checker.deleteLater
        )
        self._resource_update_checker.start()

    def _should_skip_update_checker(self) -> tuple[bool, str]:
        """根据自动更新和本地包状态决定是否跳过检查线程。"""
        if self._is_auto_update_enabled():
            return True, "自动更新已开启"
        if self._local_update_package:
            return True, "检测到本地更新包"
        return False, ""

    def _is_auto_update_enabled(self) -> bool:
        """读取配置判断是否开启自动更新。"""
        if getattr(self, "_previous_update_failed", False):
            return False
        try:
            return bool(cfg.get(cfg.auto_update))
        except Exception:
            return False

    def _detect_local_update_package(self) -> Path | None:
        """检查 update/new_version 是否已有更新包。"""
        target_dir = Path.cwd() / "update" / "new_version"
        if not target_dir.exists() or not target_dir.is_dir():
            return None
        files = [p for p in target_dir.iterdir() if p.is_file()]
        logger.info("本地更新包检测: 路径=%s, 文件数=%s", target_dir, len(files))
        if len(files) != 1:
            return None
        candidate = files[0]
        lower_name = candidate.name.lower()
        if lower_name.endswith(".zip") or lower_name.endswith(".tar.gz"):
            logger.info("发现本地更新包: %s", candidate)
            return candidate
        return None

    def _load_local_update_metadata(self) -> Dict[str, Any] | None:
        metadata_path = Path.cwd() / "update" / "new_version" / "update_metadata.json"
        if not metadata_path.exists():
            return None
        try:
            with open(metadata_path, "r", encoding="utf-8") as stream:
                metadata = json.load(stream)
            logger.info("本地更新元数据: %s", metadata_path)
            return metadata
        except Exception as exc:
            logger.warning("加载本地更新元数据失败: %s", exc)
            return None

    def _refresh_local_update_package(
        self, restart_required: bool = True
    ) -> Path | None:
        """刷新本地更新包缓存，基于本地元数据决定是否提示更新。

        逻辑调整：
        - 仅依赖 update/new_version/update_metadata.json 判断是否存在可用更新
        - 不再区分热更新 / 全量更新，本地包一律视为需重启安装
        - 如果元数据中声明的包文件不存在，则删除元数据
        - 如果 attempts > 3，则通过 InfoBar 提示并删除更新包与元数据
        """
        target_dir = Path.cwd() / "update" / "new_version"
        metadata_path = target_dir / "update_metadata.json"

        # 默认清空缓存
        self._local_update_package = None
        self._local_update_metadata = None

        if not metadata_path.exists():
            logger.info("本地更新元数据不存在，跳过本地包刷新")
            return None

        metadata = self._load_local_update_metadata()
        if not metadata:
            # 元数据损坏或加载失败，尝试清理
            try:
                metadata_path.unlink()
                logger.info("已删除损坏的本地更新元数据: %s", metadata_path)
            except Exception as exc:
                logger.warning("删除损坏的本地更新元数据失败: %s", exc)
            return None

        attempts = int(metadata.get("attempts", 0) or 0)
        package_name = metadata.get("package_name") or "update.zip"
        package_path = target_dir / package_name

        # 如果尝试次数过多，提示并清理
        if attempts > 3:
            logger.warning(
                "本地更新尝试次数超过限制(%s)，清理更新包与元数据: %s",
                attempts,
                package_path,
            )
            try:
                from app.common.signal_bus import signalBus

                signalBus.info_bar_requested.emit(
                    "warning",
                    self.tr(
                        "Update failed too many times, local update package has been cleared."
                    ),
                )
            except Exception as exc:  # 信号发送失败不应中断清理
                logger.warning("发送 InfoBar 提示失败: %s", exc)

            # 删除更新包与元数据
            try:
                if package_path.exists():
                    package_path.unlink()
                    logger.info("已删除本地更新包: %s", package_path)
            except Exception as exc:
                logger.warning("删除本地更新包失败: %s", exc)

            try:
                if metadata_path.exists():
                    metadata_path.unlink()
                    logger.info("已删除本地更新元数据: %s", metadata_path)
            except Exception as exc:
                logger.warning("删除本地更新元数据失败: %s", exc)

            return None

        # 检查元数据中声明的更新包是否存在
        if not package_path.exists():
            logger.warning(
                "本地更新元数据存在但文件缺失，删除元数据: %s（期望文件: %s）",
                metadata_path,
                package_path,
            )
            try:
                metadata_path.unlink()
                logger.info("已删除失效的本地更新元数据: %s", metadata_path)
            except Exception as exc:
                logger.warning("删除失效的本地更新元数据失败: %s", exc)
            return None

        # 元数据与更新包均有效，准备立即更新状态（统一视为需重启安装）
        self._local_update_package = package_path
        self._local_update_metadata = metadata
        self._prepare_instant_update_state(restart_required=True)
        logger.info(
            "检测到本地更新包（基于元数据）: %s, attempts=%s, mode=%s, source=%s",
            package_path,
            attempts,
            metadata.get("mode"),
            metadata.get("source"),
        )
        return self._local_update_package

    def _prepare_instant_update_state(self, restart_required: bool = True) -> None:
        """准备立即更新状态：按钮直达更新并同步最新版本提示。"""
        self._restart_update_required = restart_required
        self._bind_instant_update_button(enable=True)
        latest_version = cfg.get(cfg.latest_update_version)
        if latest_version:
            # 刷新头部版本展示行
            self._refresh_update_header()

    def _is_local_update_hotfix(self) -> bool:
        return bool(
            self._local_update_metadata
            and self._local_update_metadata.get("mode") == "hotfix"
            and self._local_update_metadata.get("source") != "mirror"
        )

    def _start_hotfix_update(self) -> bool:
        if not self._updater:
            self._init_updater()
        if not self._updater:
            logger.warning("更新器未初始化，无法执行热更新")
            return False
        if self._updater.isRunning():
            logger.info("更新器已在运行")
            return True
        self._show_progress_bar()
        self._bind_stop_button(self.tr("Stop update"), enable=False)
        self._lock_update_button_temporarily()
        self._updater.start()
        return True

    def start_auto_update(self, update_target: str = "software") -> bool:
        """供主窗口调用的自动更新入口，支持按目标触发更新。"""
        if getattr(self, "_previous_update_failed", False):
            logger.info("上次更新失败，本次启动等待手动重试")
            return False
        if not self._service_coordinator:
            logger.warning("service_coordinator 未初始化，跳过自动更新")
            return False

        target = "software" if update_target == "software" else "resource"

        if self._updater and self._updater.isRunning():
            logger.info("自动更新已在进行，跳过重复启动，target=%s", target)
            return True

        interface = self._service_coordinator.task.interface or {}
        if target == "software":
            # 先固定为软件更新器，避免此前资源更新器残留导致后续分支误用。
            self._updater = Update(
                service_coordinator=self._service_coordinator,
                stop_signal=signalBus.update_stopped,
                progress_signal=signalBus.update_progress,
                info_bar_signal=signalBus.info_bar_requested,
                interface=interface,
                update_target="software",
            )

            # 软件更新沿用现有本地包优先策略。
            if (
                self._local_update_package
                and self._update_button_handler == self._on_instant_update_clicked
            ):
                logger.info("本地更新包已在初始化时处理，跳过重复处理")
                return True

            if self._refresh_local_update_package(restart_required=True):
                if self._is_local_update_hotfix():
                    logger.info(
                        "自动更新检测到热更新包，直接启动热更新流程（auto_accept=True）"
                    )
                    return self._start_hotfix_update()
                logger.info(
                    "自动更新检测到本地更新包，直接进入立即更新确认（auto_accept=True）"
                )
                self._handle_instant_update(auto_accept=True, notify_if_cancel=True)
                return True
        else:
            # 资源自动更新只做在线版本检查与下载，不复用软件本地包流程。
            self._updater = Update(
                service_coordinator=self._service_coordinator,
                stop_signal=signalBus.update_stopped,
                progress_signal=signalBus.update_progress,
                info_bar_signal=signalBus.info_bar_requested,
                interface=interface,
                force_full_download=False,
                update_target="resource",
            )

        self._show_progress_bar()
        self._bind_stop_button(self.tr("Stop update"), enable=False)
        self._lock_update_button_temporarily()
        logger.info("自动更新线程准备启动，target=%s", target)
        self._updater.start()
        return True

    def _on_update_check_result(self, result: dict):
        """预留的接口，用于接收后台检查结果"""
        if result.get("error"):
            signalBus.info_bar_requested.emit("warning", str(result["error"]))
            return
        latest_version = result.get("latest_update_version") or cfg.get(
            cfg.latest_update_version
        )
        self._has_software_update = bool(result.get("enable"))
        self._latest_software_update_version = str(latest_version or "")
        # 无论是否发现新版本，都同步刷新展示（用于更新红字状态）。
        self._refresh_update_header()
        signalBus.title_changed.emit()

        if not result.get("enable"):
            return

        release_note = result.get("release_note", "")
        if latest_version:
            # 发送 InfoBar 通知用户有新版本
            signalBus.info_bar_requested.emit(
                "info", self.tr("New version available: ") + str(latest_version)
            )
            logger.info(f"检测到新版本: {latest_version}")
        if release_note and latest_version:
            self._save_release_note(str(latest_version), release_note)

    def _on_resource_update_check_result(self, result: dict):
        """接收资源更新检查结果并刷新头部资源版本显示。"""
        if result.get("error"):
            signalBus.info_bar_requested.emit("warning", str(result["error"]))
            return
        latest_resource_version = result.get("latest_update_version") or cfg.get(
            cfg.latest_resource_update_version
        )
        self._has_resource_update = bool(result.get("enable"))
        self._latest_resource_update_version = str(latest_resource_version or "")
        self._refresh_update_header()
        signalBus.title_changed.emit()

    def _save_release_note(self, version: str, content: str):
        return save_release_note(self._get_project_name(), version, content)

    def _load_release_notes(self, name: str) -> dict:
        return load_release_notes(name)

    def _on_update_start_clicked(self):
        """点击开始更新"""
        if self._refresh_local_update_package(restart_required=True):
            self._handle_instant_update()
            return
        if not self._updater:
            logger.warning("更新器未初始化")
            if self._github_url:
                QDesktopServices.openUrl(QUrl(self._github_url))
            return

        self._show_progress_bar()
        self._bind_stop_button(self.tr("Stop update"), enable=False)
        self._lock_update_button_temporarily()
        self._updater.start()

    def _on_update_stop_clicked(self):
        """点击停止更新"""
        if self._updater and self._updater.isRunning():
            self._lock_update_button_temporarily()
            self._on_stop_update_requested()

    def _on_update_stopped(self, status: int):
        """更新器停止信号统一处理 UI"""
        # 自动更新串行阶段（资源 -> 软件）可能出现旧停止信号延迟到达。
        # 若当前更新线程仍在运行，说明这是旧信号，避免误隐藏当前阶段进度条。
        if self._updater and self._updater.isRunning():
            logger.debug("忽略延迟到达的更新停止信号: status=%s", status)
            return
        self._hide_progress_indicators()
        self._lock_update_button_temporarily()
        if status in (2, 3):
            self._restart_update_required = True
            self._refresh_local_update_package(restart_required=True)
            self._bind_instant_update_button(enable=True)
            return
        self._restart_update_required = False
        self._bind_start_button(enable=False)
        # 热更新完成（status==1）后清空更新标记，消除标题 RGB 与红字更新提示
        if status == 1:
            self._has_resource_update = False
            self._has_software_update = False
        # 同步当前/最新版本显示（即便无更新也刷新）
        self._refresh_update_header()

    def _on_instant_update_clicked(self):
        """立即更新"""
        self._handle_instant_update()

    def _on_reset_resource_clicked(self):
        """重置资源：强制重新下载最新资源包（跳过版本/热更新判断）。"""
        if self._updater and self._updater.isRunning():
            signalBus.info_bar_requested.emit(
                "warning", self.tr("Update is already running")
            )
            return

        if not self._service_coordinator:
            signalBus.info_bar_requested.emit(
                "error", self.tr("Service is not ready, cannot reset resource")
            )
            return

        self._restart_update_required = True
        self._show_progress_bar()
        self._bind_stop_button(self.tr("Stop update"), enable=False)
        self._lock_update_button_temporarily()
        logger.info("触发资源重置，强制全量下载最新资源包（跳过 update_flag/hotfix）")
        signalBus.info_bar_requested.emit("info", self.tr("Starting Reset Resource"))

        # 创建强制全量下载的更新器实例
        interface = self._service_coordinator.task.interface or {}
        self._updater = Update(
            service_coordinator=self._service_coordinator,
            stop_signal=signalBus.update_stopped,
            progress_signal=signalBus.update_progress,
            info_bar_signal=signalBus.info_bar_requested,
            interface=interface,
            force_full_download=True,
            update_target="resource",
            resource_repo_override="https://github.com/quartawa/mah_res",
        )
        self._updater.start()

    def _on_resource_update_clicked(self):
        """更新资源：按版本检查并下载资源包。"""
        if self._updater and self._updater.isRunning():
            signalBus.info_bar_requested.emit(
                "warning", self.tr("Update is already running")
            )
            return

        if not self._service_coordinator:
            signalBus.info_bar_requested.emit(
                "error", self.tr("Service is not ready, cannot update resource")
            )
            return

        self._show_progress_bar()
        self._bind_stop_button(self.tr("Stop update"), enable=False)
        self._lock_update_button_temporarily()
        logger.info("触发资源更新，按版本检查并下载资源包")
        signalBus.info_bar_requested.emit("info", self.tr("Starting Resource Update"))

        interface = self._service_coordinator.task.interface or {}
        self._updater = Update(
            service_coordinator=self._service_coordinator,
            stop_signal=signalBus.update_stopped,
            progress_signal=signalBus.update_progress,
            info_bar_signal=signalBus.info_bar_requested,
            interface=interface,
            force_full_download=False,
            update_target="resource",
        )
        self._updater.start()

    def _extract_updater_from_package(self) -> bool:
        """从 update/new_version/ 中的增量包里提取更新器二进制，直接覆盖旧文件。

        之后启动更新器时无需重命名旧更新器，新更新器可直接运行。
        """
        import zipfile
        import sys

        target_dir = Path.cwd() / "update" / "new_version"
        if not target_dir.is_dir():
            return True  # 无更新包也不阻断

        zip_candidates = [
            p for p in target_dir.iterdir() if p.is_file() and p.name.lower().endswith(".zip")
        ]
        if not zip_candidates:
            return True

        updater_names = ["MAHUpdater.exe", "MFWUpdater.exe"] if sys.platform.startswith("win32") else ["MAHUpdater", "MFWUpdater"]

        try:
            with zipfile.ZipFile(zip_candidates[0], "r") as zf:
                for member in zf.namelist():
                    member_name = Path(member.replace("\\", "/")).name
                    if member_name not in updater_names:
                        continue
                    target_path = Path.cwd() / member_name
                    logger.info("从增量包提取更新器: %s → %s", member, target_path)
                    with zf.open(member) as src, open(target_path, "wb") as dst:
                        dst.write(src.read())
                    logger.info("更新器二进制已覆盖: %s", target_path)
                    return True
        except Exception as exc:
            logger.warning("从增量包提取更新器失败，将使用现有更新器: %s", exc)
        return True

    def _handle_instant_update(
        self, *, auto_accept: bool = False, notify_if_cancel: bool = False
    ) -> None:
        """弹框确认后启动外部更新器。"""
        logger.info(
            "进入立即更新确认，auto_accept=%s，notify_if_cancel=%s，需重启=%s，本地包=%s",
            auto_accept,
            notify_if_cancel,
            self._restart_update_required,
            bool(self._local_update_package),
        )
        confirmed = self._prompt_instant_update(auto_accept=auto_accept)
        if not confirmed:
            if notify_if_cancel:
                signalBus.update_stopped.emit(3)
            # 用户取消更新，通知 main_window 检查是否需要自动运行
            signalBus.check_auto_run_after_update_cancel.emit()
            return

        if self._updater_started:
            logger.info("更新程序已启动，忽略重复调用。")
            return

        self._updater_started = True

        # 先从增量包中提取新版本更新器覆盖旧文件，避免重命名操作
        self._extract_updater_from_package()

        try:
            self._start_updater()
        except Exception as e:
            self._updater_started = False
            logger.error(f"启动更新程序失败: {e}")
            signalBus.info_bar_requested.emit("error", e)
            if notify_if_cancel:
                signalBus.update_stopped.emit(3)
            return
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)

    def trigger_instant_update_prompt(self, auto_accept: bool = False) -> None:
        """供外部（如自动更新流程）触发的立即更新确认。"""
        self._restart_update_required = True
        # 确保刷新本地更新包，传入 restart_required 参数
        package = self._refresh_local_update_package(restart_required=True)
        # 如果检测不到更新包，尝试延迟一下再检测（可能是文件系统延迟）
        if not package:
            logger.warning("首次检测未发现本地更新包，延迟100ms后重试")
            QTimer.singleShot(
                100, lambda: self._retry_trigger_instant_update(auto_accept)
            )
            return
        self._prepare_instant_update_state(restart_required=True)
        logger.info(
            "触发立即更新确认，auto_accept=%s，检测到本地包=%s",
            auto_accept,
            bool(self._local_update_package),
        )
        self._handle_instant_update(auto_accept=auto_accept, notify_if_cancel=True)

    def _retry_trigger_instant_update(self, auto_accept: bool) -> None:
        """重试触发立即更新确认（用于处理文件系统延迟）。"""
        self._restart_update_required = True
        package = self._refresh_local_update_package(restart_required=True)
        if not package:
            logger.error("重试后仍未检测到本地更新包，无法触发立即更新确认")
            signalBus.info_bar_requested.emit(
                "error", self.tr("Update package not found, please try updating again.")
            )
            signalBus.update_stopped.emit(3)
            return
        self._prepare_instant_update_state(restart_required=True)
        logger.info(
            "重试后触发立即更新确认，auto_accept=%s，检测到本地包=%s",
            auto_accept,
            bool(self._local_update_package),
        )
        self._handle_instant_update(auto_accept=auto_accept, notify_if_cancel=True)

    def _prompt_instant_update(self, *, auto_accept: bool = False) -> bool:
        """显示立即更新确认框，可选自动确认倒计时，父级指向主界面。"""
        parent = self.window() or self
        dialog = MessageBoxBase(parent)
        dialog.widget.setMinimumWidth(420)
        dialog.yesButton.setText(self.tr("Update now"))
        dialog.cancelButton.setText(self.tr("Cancel"))

        title_text = (
            self.tr("Restart required to update")
            if self._restart_update_required
            else self.tr("Update package detected")
        )
        desc_text = (
            self.tr("Hot update is unavailable. A restart update is required. Proceed?")
            if self._restart_update_required
            else self.tr(
                "Found a downloaded update package. Do you want to launch the updater now?"
            )
        )

        title = BodyLabel(title_text, dialog)
        title.setStyleSheet("font-weight: 600;")
        desc = BodyLabel(desc_text, dialog)
        desc.setWordWrap(True)

        dialog.viewLayout.addWidget(title)
        dialog.viewLayout.addSpacing(6)
        dialog.viewLayout.addWidget(desc)

        if auto_accept:
            logger.info("立即更新弹窗启用倒计时 10s（auto_accept=True）")
            countdown_label = BodyLabel("", dialog)
            countdown_label.setWordWrap(True)
            dialog.viewLayout.addSpacing(4)
            dialog.viewLayout.addWidget(countdown_label)
            self._start_auto_confirm_countdown(
                dialog,
                countdown_label,
                10,
                self.tr("Auto updating in %1 s"),
                dialog.yesButton,
            )

        result = dialog.exec()
        return result == QDialog.DialogCode.Accepted

    def _start_auto_confirm_countdown(
        self,
        dialog: MessageBoxBase,
        label: BodyLabel,
        seconds: int,
        template: str,
        yes_button,
    ) -> None:
        """通用的自动确认倒计时，委托给模块级工具函数实现。"""
        start_auto_confirm_countdown(
            dialog,
            label,
            seconds,
            yes_button,
            template,
            logger_prefix="立即更新",
        )

    def _rename_updater(self, old_name, new_name):
        """重命名更新程序，复用模块级工具函数。"""
        rename_updater_binary(str(old_name), str(new_name))

    def _start_updater(self):
        """启动更新程序（允许更新器自行显示界面）。"""
        extra_args = ["-d"] if self._propagate_direct_run_arg else []
        launch_updater_process(*extra_args)

    def _on_download_progress(self, downloaded: int, total: int):
        """下载进度回调"""
        # 兜底：若因布局/状态切换导致进度容器仍在占位页，收到进度时强制切到可见状态
        if self.progress_stack.currentWidget() != self.progress_content_widget:
            self._fade_progress_content(show=True)
        if total <= 0:
            self.progress_bar.setRange(0, 0)  # 不确定进度模式
            self._update_progress_info_label(downloaded, total)
            return
        self.progress_bar.setRange(0, 100)
        value = min(100, int(downloaded / total * 100))
        self.progress_bar.setValue(value)
        # 确保进度条可见（取消透明）
        self.progress_bar.setStyleSheet("")
        self._update_progress_info_label(downloaded, total)

    def _update_progress_info_label(self, downloaded: int, total: int) -> None:
        """更新进度信息标签（显示当前大小、总大小和速度）。"""
        now = perf_counter()
        elapsed = (
            None if self._last_progress_time is None else now - self._last_progress_time
        )
        # 节流刷新，减少速度抖动
        if elapsed is not None and elapsed < 0.5 and downloaded < total:
            return

        delta_bytes = max(downloaded - self._last_downloaded_bytes, 0)
        self._last_progress_time = now
        self._last_downloaded_bytes = downloaded

        speed_bytes_per_sec = 0.0
        if elapsed and elapsed > 0:
            speed_bytes_per_sec = delta_bytes / elapsed
        downloaded_mb = downloaded / (1024 * 1024)
        total_text = f"{total / (1024 * 1024):.2f}" if total > 0 else "--"
        speed_mb_per_sec = speed_bytes_per_sec / (1024 * 1024)
        self.progress_info_label.setText(
            f"{downloaded_mb:.2f}/{total_text} MB   {speed_mb_per_sec:.2f} MB/s"
        )

    def _on_stop_update_requested(self):
        """停止更新"""
        if self._updater and self._updater.isRunning():
            self._updater.stop()
