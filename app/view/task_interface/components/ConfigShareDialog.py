"""Configuration sharing is independent of the runner and preset initialization."""
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QPlainTextEdit, QLabel, QFileDialog, QMessageBox

from app.utils.config_share import decode_import, encode_config_tasks, resource_version, validate_share_for_import, validate_tasks


class ConfigShareDialog(QDialog):
    def __init__(self, coordinator, config_id, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.config = coordinator.config.get_config(config_id)
        from app.core.service.interface_manager import get_interface_manager
        manager = get_interface_manager()
        bundle = coordinator.config.get_bundle(self.config.bundle)
        path = Path(bundle.get("path") or "./")
        file = path / "interface.jsonc"
        if not file.exists(): file = path / "interface.json"
        self.interface = manager.preview_interface(file, language=manager.get_language())
        self.setWindowTitle("配置分享 / Configuration sharing")
        self.resize(650, 480)
        layout = QVBoxLayout(self)
        hint = QLabel("导出当前配置；粘贴 MFW 分享码或 MXU 文件/分享码后导入为新配置。\n密码将清空，导入后重新填写。/ Passwords are removed.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.editor = QPlainTextEdit()
        layout.addWidget(self.editor)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for label, handler in [("生成 / Export", self.export), ("复制 / Copy", self.copy), ("打开文件 / Open", self.open_file), ("保存 / Save", self.save_file), ("导入 / Import", self.import_config)]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        self.file_name = ""
        self.editor.textChanged.connect(self._clear_file_name)

    def _clear_file_name(self):
        self.file_name = ""

    def export(self):
        try:
            self.config = self.coordinator.config.get_config(self.config.item_id)
            self.editor.setPlainText(encode_config_tasks(self.config, bundle=self.interface.get("name") or self.config.bundle,
                resource_version=resource_version(self.interface), interface=self.interface))
            self.file_name = ""
        except Exception as exc:
            QMessageBox.warning(self, "分享失败 / Sharing failed", str(exc))

    def copy(self):
        QGuiApplication.clipboard().setText(self.editor.toPlainText())

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开配置 / Open configuration", "", "Configuration (*.txt *.json);;All files (*)")
        if path:
            try:
                from app.utils.config_share import MAX_BYTES
                with open(path, "rb") as handle:
                    raw = handle.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES: raise ValueError("Configuration exceeds 4 MiB")
                self.editor.setPlainText(raw.decode("utf-8-sig"))
                self.file_name = Path(path).name
            except Exception as exc:
                QMessageBox.warning(self, "读取失败 / Read failed", str(exc))

    def save_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存分享码 / Save share code", "configuration.txt", "Text (*.txt)")
        if path:
            try: Path(path).write_text(self.editor.toPlainText(), encoding="utf-8")
            except OSError as exc: QMessageBox.warning(self, "保存失败 / Save failed", str(exc))

    def _ensure_import_idle(self):
        if self.coordinator.run_manager.is_running:
            raise RuntimeError("请在任务停止后导入配置。 / Stop the task before importing configurations.")

    def import_config(self):
        try:
            self._ensure_import_idle()
            payloads = decode_import(self.editor.toPlainText(), self.interface, self.file_name)
            versions = []
            for payload in payloads:
                mismatch = validate_share_for_import(payload, target_bundle=self.interface.get("name") or self.config.bundle,
                    aliases=(self.config.bundle,), target_resource_version=resource_version(self.interface),
                    resource_names=[r["name"] for r in self.interface.get("resource", [])])
                validate_tasks(payload, self.interface)
                if mismatch: versions.append(f"{mismatch[0] or '?'} → {mismatch[1] or '?'}")
            message = f"将新增 {len(payloads)} 个配置，密码为空。 / Append {len(payloads)} configurations; passwords are empty."
            if versions: message += "\n资源版本不同或未知 / Resource versions differ or are unknown:\n" + "\n".join(versions)
            if QMessageBox.question(self, "确认导入 / Confirm import", message) != QMessageBox.StandardButton.Yes: return
            for payload in payloads:
                self._ensure_import_idle()
                added = self.coordinator.config.create_shared_config(self.config, payload, self.interface)
                self.coordinator.fs_signal_bus.fs_config_added.emit(added)
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "导入失败 / Import failed", str(exc))
