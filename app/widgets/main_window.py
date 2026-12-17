from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..adb_worker import AdbManager
from ..config import APP_TITLE, LINE_ENDINGS, TIMESTAMP_MODES, AppSettings
from .flow_layout import FlowLayout
from .workspace import MultiPaneWorkspace

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #161920;
    color: #E2E8F0;
}
QWidget#MainToolbar {
    background-color: #1E222B;
    border-bottom: 1px solid #2A303C;
}
QWidget#SessionToolbar, QWidget#CommandBar, QWidget#FindBar {
    background-color: #1D212A;
    border-bottom: 1px solid #2A303C;
}
QWidget#CommandBar {
    border-top: 1px solid #2A303C;
    border-bottom: none;
}
QTabWidget::pane {
    border: none;
    background-color: #07090C;
}
QTabBar::tab {
    background-color: #1D212A;
    color: #94A3B8;
    padding: 5px 12px;
    margin-right: 2px;
    border-top: 2px solid transparent;
    font-size: 12px;
}
QTabBar::tab:selected {
    background-color: #0E131B;
    color: #FFFFFF;
    border-top: 2px solid #2D8CFF;
}
QTabBar::tab:hover:!selected {
    background-color: #252A36;
    color: #E2E8F0;
}
QLabel {
    color: #CBD5E1;
    font-size: 12px;
}
QComboBox, QLineEdit, QSpinBox {
    background-color: #12151C;
    color: #E2E8F0;
    border: 1px solid #323946;
    border-radius: 3px;
    padding: 3px 6px;
    font-size: 12px;
    min-height: 22px;
}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus {
    border-color: #2D8CFF;
}
QComboBox::drop-down {
    border: none;
    width: 18px;
}
QPushButton {
    background-color: #262C37;
    color: #E2E8F0;
    border: 1px solid #353D4B;
    border-radius: 3px;
    padding: 4px 10px;
    font-size: 12px;
    min-height: 20px;
}
QPushButton:hover {
    background-color: #313948;
    border-color: #475569;
}
QPushButton:checked {
    background-color: #1D4ED8;
    border-color: #3B82F6;
    color: #FFFFFF;
}
QPushButton#PrimaryBtn {
    background-color: #1E6CE0;
    border-color: #2D8CFF;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #2D8CFF;
}
QPushButton#ConnectBtn {
    background-color: #15803D;
    border-color: #22C55E;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#ConnectBtn:hover {
    background-color: #16A34A;
}
QPushButton#ConnectBtn[connected="true"] {
    background-color: #B91C1C;
    border-color: #EF4444;
}
QPushButton#ConnectBtn[connected="true"]:hover {
    background-color: #DC2626;
}
QPushButton#RecordBtn:checked {
    background-color: #B91C1C;
    border-color: #F87171;
    color: #FFFFFF;
}
QCheckBox {
    color: #CBD5E1;
    font-size: 12px;
    spacing: 4px;
}
QSplitter::handle {
    background-color: #262B36;
    width: 3px;
    height: 3px;
}
QSplitter::handle:hover {
    background-color: #2D8CFF;
}
QMenu {
    background-color: #1E222B;
    color: #E2E8F0;
    border: 1px solid #333B48;
}
QMenu::item:selected {
    background-color: #2D8CFF;
}
"""


class QuickCommandsDialog(QDialog):
    """Manage reusable ASCII / HEX quick commands."""

    def __init__(self, settings: AppSettings, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("快捷命令管理")
        self.resize(500, 360)

        root = QVBoxLayout(self)
        self.lst = QListWidget(self)
        root.addWidget(self.lst, 1)

        form = QFormLayout()
        self.edt_name = QLineEdit(self)
        self.edt_name.setPlaceholderText("名称 (如: 查询版本)")
        self.edt_payload = QLineEdit(self)
        self.edt_payload.setPlaceholderText("命令内容或 HEX (如: AA 55 01)")
        self.chk_hex = QCheckBox("HEX 格式", self)
        self.cmb_le = QComboBox(self)
        for label, val in LINE_ENDINGS:
            self.cmb_le.addItem(label, val)
        self.cmb_le.setCurrentIndex(1)

        form.addRow("名称:", self.edt_name)
        form.addRow("内容:", self.edt_payload)
        row_opts = QHBoxLayout()
        row_opts.addWidget(self.chk_hex)
        row_opts.addWidget(QLabel("换行:", self))
        row_opts.addWidget(self.cmb_le)
        row_opts.addStretch(1)
        form.addRow("选项:", row_opts)
        root.addLayout(form)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("添加到列表", self)
        btn_add.clicked.connect(self._add_item)
        btn_del = QPushButton("删除选中", self)
        btn_del.clicked.connect(self._del_item)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_del)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.accept)
        buttons.clicked.connect(lambda _: self.accept())
        root.addWidget(buttons)

        self._reload_list()

    def _reload_list(self) -> None:
        self.lst.clear()
        for item in self.settings.quick_commands:
            kind = "HEX" if item.get("is_hex") else "ASCII"
            self.lst.addItem(f"[{kind}] {item.get('name', '')}: {item.get('payload', '')}")

    def _add_item(self) -> None:
        name = self.edt_name.text().strip()
        payload = self.edt_payload.text().strip()
        if not payload:
            return
        self.settings.quick_commands.append({
            "name": name or payload[:16],
            "payload": payload,
            "is_hex": self.chk_hex.isChecked(),
            "line_ending": str(self.cmb_le.currentData() or ""),
        })
        self.settings.save()
        self._reload_list()
        self.edt_name.clear()
        self.edt_payload.clear()

    def _del_item(self) -> None:
        row = self.lst.currentRow()
        if 0 <= row < len(self.settings.quick_commands):
            self.settings.quick_commands.pop(row)
            self.settings.save()
            self._reload_list()


class SettingsDialog(QDialog):
    """Configure ADB tool path and log output directory."""

    def __init__(self, settings: AppSettings, adb_manager: AdbManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.adb_manager = adb_manager
        self.setWindowTitle("工具设置 (ADB 路径 & 日志目录)")
        self.resize(580, 180)

        layout = QFormLayout(self)

        adb_row = QHBoxLayout()
        self.edt_adb = QLineEdit(self.adb_manager.adb_path, self)
        btn_browse_adb = QPushButton("浏览...", self)
        btn_browse_adb.clicked.connect(self._browse_adb)
        adb_row.addWidget(self.edt_adb, 1)
        adb_row.addWidget(btn_browse_adb)

        log_row = QHBoxLayout()
        self.edt_log_dir = QLineEdit(self.settings.log_dir, self)
        btn_browse_log = QPushButton("浏览...", self)
        btn_browse_log.clicked.connect(self._browse_log_dir)
        log_row.addWidget(self.edt_log_dir, 1)
        log_row.addWidget(btn_browse_log)

        layout.addRow("ADB 可执行文件:", adb_row)
        layout.addRow("默认日志保存目录:", log_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _browse_adb(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 adb.exe", self.edt_adb.text(), "adb.exe (adb.exe);;Executable (*.exe)"
        )
        if path:
            self.edt_adb.setText(path)

    def _browse_log_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择日志保存目录", self.edt_log_dir.text())
        if d:
            self.edt_log_dir.setText(d)

    def _save(self) -> None:
        adb_p = self.edt_adb.text().strip()
        log_p = self.edt_log_dir.text().strip()
        if adb_p:
            self.settings.adb_path = adb_p
            self.adb_manager.set_adb_path(adb_p)
        if log_p:
            self.settings.log_dir = log_p
            Path(log_p).mkdir(parents=True, exist_ok=True)
        self.settings.save()
        self.accept()


class MainWindow(QMainWindow):
    """Main application window combining Xshell-style multi-pane serial & Android ADB logcat."""

    def __init__(self) -> None:
        super().__init__()
        self.settings = AppSettings.load()
        Path(self.settings.log_dir).mkdir(parents=True, exist_ok=True)
        self.adb_manager = AdbManager(self.settings.adb_path)

        self.setWindowTitle(APP_TITLE)
        self.setStyleSheet(DARK_STYLESHEET)
        self.setMinimumSize(460, 380)

        central = QWidget(self)
        central_lay = QVBoxLayout(central)
        central_lay.setContentsMargins(0, 0, 0, 0)
        central_lay.setSpacing(0)

        self.workspace = MultiPaneWorkspace(
            self.settings,
            self.adb_manager,
            parent=central,
        )

        self._top_bar = self._build_toolbar(central)
        central_lay.addWidget(self._top_bar)
        central_lay.addWidget(self.workspace, 1)
        self.setCentralWidget(central)

        self.workspace.layout_changed.connect(self._on_layout_changed)
        self._apply_initial_geometry()

    def _group(self, parent: QWidget, *widgets: QWidget) -> QWidget:
        box = QWidget(parent)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        for w in widgets:
            lay.addWidget(w)
        return box

    def _build_toolbar(self, parent: QWidget) -> QWidget:
        bar = QWidget(parent)
        bar.setObjectName("MainToolbar")
        flow = FlowLayout(bar, margin=6, h_spacing=8, v_spacing=4)

        btn_new_serial = QPushButton("+ 新建串口窗口", bar)
        btn_new_serial.clicked.connect(lambda: self.workspace.add_session_to_active("serial"))
        btn_new_adb = QPushButton("+ 新建手机日志", bar)
        btn_new_adb.clicked.connect(lambda: self.workspace.add_session_to_active("adb"))
        btn_split_h = QPushButton("横屏分屏", bar)
        btn_split_h.setToolTip("在当前窗口右侧新增并排分屏（也可直接拖动标签页到窗口边缘或中央自由选择横屏/竖屏）")
        btn_split_h.clicked.connect(lambda: self.workspace.split_active("h", "serial"))
        btn_split_v = QPushButton("竖屏分屏", bar)
        btn_split_v.setToolTip("在当前窗口下方新增叠放分屏（也可直接拖动标签页到窗口边缘或中央自由选择横屏/竖屏）")
        btn_split_v.clicked.connect(lambda: self.workspace.split_active("v", "adb"))
        flow.addWidget(self._group(bar, btn_new_serial, btn_new_adb, btn_split_h, btn_split_v))

        self.cmb_global_ts = QComboBox(bar)
        for label, code in TIMESTAMP_MODES:
            self.cmb_global_ts.addItem(label, code)
        self.cmb_global_ts.setCurrentIndex(1)
        self.cmb_global_ts.currentIndexChanged.connect(self._apply_global_timestamp)
        flow.addWidget(self._group(bar, QLabel("全局时间戳:", bar), self.cmb_global_ts))

        btn_quick = QPushButton("快捷命令", bar)
        btn_quick.clicked.connect(lambda: QuickCommandsDialog(self.settings, self).exec())

        btn_open_logs = QPushButton("打开日志目录", bar)
        btn_open_logs.clicked.connect(self._open_log_folder)

        btn_settings = QPushButton("ADB/路径设置", bar)
        btn_settings.clicked.connect(lambda: SettingsDialog(self.settings, self.adb_manager, self).exec())

        flow.addWidget(self._group(bar, btn_quick, btn_open_logs, btn_settings))
        return bar

    def _available_screen_size(self) -> tuple[int, int]:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            return avail.width(), avail.height()
        return 1366, 768

    def _apply_initial_geometry(self) -> None:
        avail_w, avail_h = self._available_screen_size()
        target_w = min(1100, int(avail_w * 0.84))
        target_h = min(780, int(avail_h * 0.86))
        self.resize(max(640, target_w), max(480, target_h))

    def _on_layout_changed(self, preset: str) -> None:
        QTimer.singleShot(0, lambda p=preset: self._adapt_window_to_layout(p))

    def _adapt_window_to_layout(self, preset: str) -> None:
        if self.isMaximized() or self.isFullScreen():
            return
        avail_w, avail_h = self._available_screen_size()
        cur_w, cur_h = self.width(), self.height()

        if preset == "1x1":
            desired_w = min(cur_w, min(1100, int(avail_w * 0.85)))
            desired_h = min(cur_h, int(avail_h * 0.92))
            if desired_w != cur_w or desired_h != cur_h:
                self.resize(max(460, desired_w), max(380, desired_h))
        else:
            desired_w = min(cur_w, avail_w - 20)
            desired_h = min(cur_h, avail_h - 20)
            if desired_w != cur_w or desired_h != cur_h:
                self.resize(max(460, desired_w), max(380, desired_h))
        self.workspace._equalize_splitters()

    def _apply_global_timestamp(self) -> None:
        mode = str(self.cmb_global_ts.currentData())
        for session in self.workspace.all_sessions():
            session.set_timestamp_mode(mode)

    def _open_log_folder(self) -> None:
        log_dir = Path(self.settings.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(log_dir))
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def closeEvent(self, event: QCloseEvent) -> None:
        self.workspace.cleanup()
        super().closeEvent(event)
