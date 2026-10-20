from copy import deepcopy
from pathlib import Path
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QFileDialog, QSizePolicy, QWidget
from PySide6.QtCore import Qt, QEvent
from PySide6.QtGui import QIcon
from qfluentwidgets import (
    MessageBoxBase,
    LineEdit,
    ComboBox,
    SubtitleLabel,
    BodyLabel,
    ToolButton,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    ScrollArea,
    SimpleCardWidget,
    FlowLayout,
    TogglePushButton,
)
import jsonc
from app.core.Item import TaskItem, ConfigItem
from app.common.constants import _RESOURCE_, _CONTROLLER_, POST_ACTION
from app.common.config import cfg
from app.core.core import ServiceCoordinator
from app.common.signal_bus import signalBus
from app.core.utils.task_catalog import DEFAULT_GROUP, grouped_task_catalog, usable_presets, unique_config_name


class BaseAddDialog(MessageBoxBase):
    """添加类对话框的基类"""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)

        # 设置对话框标题和大小
        self.titleLabel = SubtitleLabel(title, self)
        self.widget.setMinimumWidth(400)
        self.widget.setMinimumHeight(180)

        # 存储返回的项
        self.item = None

        # 连接确认按钮信号
        self.yesButton.clicked.connect(self.on_confirm)
        self.cancelButton.clicked.connect(self.on_cancel)

        # 设置按钮文本
        self.yesButton.setText(self.tr("Confirm"))
        self.cancelButton.setText(self.tr("Cancel"))

        # 添加标题到布局
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addSpacing(10)

    def on_confirm(self):
        """确认添加"""
        pass

    def on_cancel(self):
        """取消添加"""
        self.item = None
        self.reject()

    def show_error(self, message):
        """显示错误信息"""
        # 仍保留局部弹出的错误 InfoBar，供通用对话框使用
        InfoBar.error(
            title=self.tr("Error"),
            content=message,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=-1,
            parent=self.parent(),
        )


class AddConfigDialog(BaseAddDialog):
    def __init__(
        self,
        resource_bundles: list | None = None,
        default_resource: str | None = None,
        interface: dict | None = None,
        service_coordinator: ServiceCoordinator | None = None,
        parent=None,
    ):
        # 调用基类构造函数，设置标题
        super().__init__(self.tr("Add New Config"), parent)

        self.interface = interface or {}
        self._service_coordinator = service_coordinator
        # 配置名输入框
        self.name_layout = QVBoxLayout()
        self.name_label = BodyLabel(self.tr("Config Name:"), self)
        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText(self.tr("Enter the name of the config"))
        self.name_edit.setClearButtonEnabled(True)

        self.name_layout.addWidget(self.name_label)
        self.name_layout.addWidget(self.name_edit)

        # 资源包下拉框
        self.resource_layout = QVBoxLayout()
        self.resource_label = BodyLabel(self.tr("Resource Bundle:"), self)
        self.resource_combo = ComboBox(self)

        # 组合行：下拉框 + （可选）多资源按钮
        self.resource_row_layout = QHBoxLayout()
        self.resource_row_layout.addWidget(self.resource_combo)

        # 注意：添加 bundle 功能已移至 Bundle 管理界面

        # 加载可用的资源包
        self.resource_bundles = resource_bundles or []
        self.load_resource_bundles(self.resource_bundles, default_resource)

        self.resource_layout.addWidget(self.resource_label)
        self.resource_layout.addLayout(self.resource_row_layout)

        # 预设配置下拉框
        self.preset_layout = QVBoxLayout()
        self.preset_label = BodyLabel(self.tr("Preset:"), self)
        self.preset_combo = ComboBox(self)
        self._presets: list[dict] = []
        self._selected_preset_name: str | None = None
        self._selected_preset_index: int | None = None
        self._load_presets()
        self.resource_combo.currentTextChanged.connect(lambda _name: self._load_presets())

        self.preset_layout.addWidget(self.preset_label)
        self.preset_layout.addWidget(self.preset_combo)

        # 将布局添加到对话框
        self.viewLayout.addLayout(self.name_layout)
        self.viewLayout.addSpacing(10)
        self.viewLayout.addLayout(self.resource_layout)
        self.viewLayout.addSpacing(10)
        self.viewLayout.addLayout(self.preset_layout)

        # 存储数据的变量
        self.config_name = ""
        self.resource_name = ""


    def load_resource_bundles(self, resource_bundles, default_resource):
        """加载可用的资源包到下拉框"""
        # 使用传入的资源包列表
        if resource_bundles:
            # 清空下拉框
            self.resource_combo.clear()
            resource_bundles_name = [bundle["name"] for bundle in resource_bundles]
            self.resource_combo.addItems(resource_bundles_name)
            # 如果有默认资源包，选中它
            if default_resource and default_resource in resource_bundles_name:
                index = self.resource_combo.findText(default_resource)
                if index >= 0:
                    self.resource_combo.setCurrentIndex(index)

    def _load_presets(self):
        """从 interface 中加载预设配置到下拉框"""
        self.preset_combo.clear()
        self._presets = []
        self._selected_preset_name = None
        self._selected_preset_index = None

        # 默认选项：不使用预设
        default_label = self.tr("Default (all tasks)")
        self.preset_combo.addItem(default_label)

        # 从 service_coordinator 获取预设列表
        if self._service_coordinator:
            try:
                presets = self._service_coordinator.get_presets(self.resource_combo.currentText())
            except (OSError, UnicodeDecodeError, jsonc.JSONDecodeError) as exc:
                from app.utils.logger import logger
                logger.warning("读取资源包预设失败: %s", exc)
                presets = []
        else:
            presets = self.interface.get("preset", [])
        self._presets = usable_presets({"preset": presets}, include_default=True)
        used_labels = {default_label}
        for preset in self._presets:
            label = unique_config_name(preset.get("label") or preset["name"], used_labels)
            used_labels.add(label)
            self.preset_combo.addItem(label)

    def on_confirm(self):
        """确认添加配置"""
        self.config_name = self.name_edit.text().strip()
        self.resource_name = self.resource_combo.currentText()

        # 获取选中的预设
        preset_index = self.preset_combo.currentIndex()
        if preset_index > 0 and preset_index - 1 < len(self._presets):
            self._selected_preset_name = self._presets[preset_index - 1].get("name")
            self._selected_preset_index = preset_index - 1
        else:
            self._selected_preset_name = None
            self._selected_preset_index = None

        # 验证输入
        if not self.config_name:
            self.show_error(self.tr("Config name cannot be empty"))
            return

        if self.config_name.lower() == "default":
            self.show_error(self.tr("Cannot use 'default' as config name"))
            return

        # 创建 ConfigItem 对象
        if self.resource_bundles is None:
            raise ValueError("resource_bundles is None")

        # 验证所选资源包在可用列表中存在，并获取 bundle 信息
        selected_bundle = None
        for bundle in self.resource_bundles:
            if isinstance(bundle, dict) and bundle.get("name") == self.resource_name:
                selected_bundle = bundle
                break
        
        if not selected_bundle:
            self.show_error(self.tr("Resource bundle not found"))
            return
        
        # 根据选中的 bundle 路径加载对应的 interface
        bundle_path = selected_bundle.get("path", "./")
        if not bundle_path:
            bundle_path = "./"
        
        # 解析 bundle 路径（可能是相对路径或绝对路径）
        from pathlib import Path
        from app.utils.logger import logger
        
        if Path(bundle_path).is_absolute():
            interface_dir = Path(bundle_path)
        else:
            interface_dir = Path.cwd() / bundle_path
        
        # 查找 interface.json 或 interface.jsonc
        interface_path = None
        for candidate in [interface_dir / "interface.jsonc", interface_dir / "interface.json"]:
            if candidate.exists():
                interface_path = candidate
                break
        
        if not interface_path:
            self.show_error(
                self.tr("Interface file not found in bundle: {}").format(bundle_path)
            )
            return
        
        # 加载 interface 配置
        try:
            with open(interface_path, "r", encoding="utf-8") as f:
                bundle_interface = jsonc.load(f)
        except Exception as e:
            logger.error(f"加载 bundle interface 失败: {e}")
            self.show_error(
                self.tr("Failed to load interface from bundle: {}").format(str(e))
            )
            return
        
        # 从 bundle interface 中获取 controller 和 resource
        if "controller" not in bundle_interface or not bundle_interface["controller"]:
            self.show_error(self.tr("Controller not found in bundle interface"))
            return
        if "resource" not in bundle_interface or not bundle_interface["resource"]:
            self.show_error(self.tr("Resource not found in bundle interface"))
            return
        
        init_controller = bundle_interface["controller"][0]["name"]
        init_resource = bundle_interface["resource"][0]["name"]
        # 仅为配置创建所需的基础任务:资源 与 完成后操作
        default_tasks = [
            TaskItem(
                name="Pre-Configuration",
                item_id=_CONTROLLER_,
                is_checked=True,
                task_option={
                    "controller_type": init_controller,
                },
                is_special=False,  # 基础任务，不是特殊任务
            ),
            TaskItem(
                name="Resource",
                item_id=_RESOURCE_,
                is_checked=True,
                task_option={
                    "resource": init_resource,
                },
                is_special=False,  # 基础任务，不是特殊任务
            ),
            TaskItem(
                name="Post-Action",
                item_id=POST_ACTION,
                is_checked=True,
                task_option={},
                is_special=False,  # 基础任务，不是特殊任务
            ),
        ]

        # bundle 字段现在仅保存 bundle 名称字符串，由 ConfigService 通过主配置解析详情
        self.item = ConfigItem(
            name=self.config_name,
            item_id=ConfigItem.generate_id(),
            tasks=default_tasks,
            know_task=[],
            bundle=self.resource_name,
        )

        # 接受对话框
        self.accept()

    def get_config_item(self):
        """获取创建的配置项对象"""
        return self.item

    def get_selected_preset_name(self) -> str | None:
        """获取选中的预设名称，如果未选择预设则返回 None"""
        return self._selected_preset_name

    def get_selected_preset_index(self) -> int | None:
        """Catalog row identity distinguishes presets sharing the same name."""
        return self._selected_preset_index


class AddTaskDialog(BaseAddDialog):
    def __init__(
        self,
        task_map: dict[str, dict[str, dict]],
        interface: dict | None = None,
        parent=None,
        interface_path: Path | str | None = None,
    ):
        # 调用基类构造函数，设置标题
        super().__init__(self.tr("Add New Task"), parent)

        self.task_map = task_map
        self.interface = interface or {}
        path = Path(interface_path) if interface_path else Path.cwd()
        self._interface_dir = path.parent if path.suffix.lower() in (".json", ".jsonc") else path
        self._selected_tasks = []
        self.items = []
        self._task_buttons = {}
        self._task_meta = {}
        self.task_name = ""
        self.task_type = "task"
        self.widget.setMinimumWidth(620)
        self.widget.setMinimumHeight(440)
        hint = BodyLabel(self.tr(
            "Click to add a task. Right-click to remove one. The same task can be added multiple times."
        ), self)
        hint.setWordWrap(True)
        self.viewLayout.addWidget(hint)
        self.task_scroll_area = ScrollArea(self)
        self.task_scroll_area.setWidgetResizable(True)
        self.task_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_scroll_area.enableTransparentBackground()
        content = QWidget(self.task_scroll_area)
        layout = QVBoxLayout(content)
        for group, definitions in grouped_task_catalog(self.interface, task_map):
            card = SimpleCardWidget(content)
            card_layout = QVBoxLayout(card)
            label = self.tr("Default Group") if group["name"] == DEFAULT_GROUP else group.get("label") or group["name"]
            title = BodyLabel(str(label), card)
            title.setToolTip(str(group.get("description") or ""))
            card_layout.addWidget(title)
            body = QWidget(card)
            flow = FlowLayout(body)
            flow.setHorizontalSpacing(8)
            flow.setVerticalSpacing(8)
            for definition in definitions:
                name = definition["name"]
                self._task_meta[name] = definition
                button = TogglePushButton(str(definition.get("label") or name), body)
                button.setProperty("taskName", name)
                button.setProperty("taskLabel", str(definition.get("label") or name))
                button.setToolTip(str(definition.get("description") or ""))
                icon = definition.get("icon")
                if isinstance(icon, str) and icon:
                    icon_path = Path(icon)
                    if not icon_path.is_absolute():
                        icon_path = self._interface_dir / icon_path
                    if icon_path.is_file():
                        button.setIcon(QIcon(str(icon_path)))
                button.clicked.connect(lambda _checked, key=name: self._add_task_selection(key))
                button.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
                button.installEventFilter(self)
                self._task_buttons.setdefault(name, []).append(button)
                flow.addWidget(button)
            card_layout.addWidget(body)
            layout.addWidget(card)
        layout.addStretch(1)
        self.task_scroll_area.setWidget(content)
        self.viewLayout.addWidget(self.task_scroll_area)
        self.selection_label = BodyLabel("", self)
        self.viewLayout.addWidget(self.selection_label)
        self._update_selection_label()

    def eventFilter(self, watched, event):
        if isinstance(watched, TogglePushButton) and event.type() in (
            QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease
        ) and event.button() == Qt.MouseButton.RightButton:
            if event.type() != QEvent.Type.MouseButtonRelease:
                self._remove_task_selection(str(watched.property("taskName")))
            return True
        return super().eventFilter(watched, event)

    def _add_task_selection(self, name):
        if name in self.task_map:
            self._selected_tasks.append(name)
            self._update_task_button_display(name)

    def _remove_task_selection(self, name):
        for index in range(len(self._selected_tasks) - 1, -1, -1):
            if self._selected_tasks[index] == name:
                del self._selected_tasks[index]
                break
        self._update_task_button_display(name)

    def _update_task_button_display(self, name):
        count = self._selected_tasks.count(name)
        for button in self._task_buttons.get(name, []):
            button.blockSignals(True)
            button.setChecked(count > 0)
            label = str(button.property("taskLabel"))
            button.setText(f"{label} ×{count}" if count else label)
            button.blockSignals(False)
        self._update_selection_label()

    def _update_selection_label(self):
        self.selection_label.setText(self.tr("Selected: {} task(s)").format(len(self._selected_tasks)))

    def _selected_task_names(self):
        return list(self._selected_tasks)

    def _create_task_item(self, name):
        definition = self._task_meta.get(name, {})
        special = bool(definition.get("spt", False))
        return TaskItem(
            name=name, item_id=TaskItem.generate_id(special),
            is_checked=False if special else bool(definition.get("default_check", True)),
            task_option=deepcopy(self.task_map[name]), is_special=special,
            task_source=definition.get("task_source", "resource"),
            builtin_key=definition.get("builtin_key", ""),
        )

    def on_confirm(self):
        """确认添加任务"""
        names = self._selected_task_names()
        if not names:
            self.show_error(self.tr("Please select at least one task"))
            return
        self.task_name = names[0]
        self.items = [self._create_task_item(name) for name in names]
        self.item = self.items[0]
        self.accept()

    def get_task_item(self):
        """获取创建的任务项对象"""
        return self.item

    def get_task_items(self):
        return list(self.items)

    def on_cancel(self):
        self.items = []
        super().on_cancel()


