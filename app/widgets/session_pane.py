from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QWheelEvent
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
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..adb_worker import AdbLogConfig, AdbLogWorker, AdbManager
from ..config import (
    ADB_BUFFERS,
    ADB_LEVELS,
    ADB_LOG_TYPES,
    BAUD_RATES,
    DATA_BITS,
    DISPLAY_MODES,
    ENCODINGS,
    FLOW_CONTROLS,
    LINE_ENDINGS,
    PARITIES,
    STOP_BITS,
    TIMESTAMP_MODES,
    AppSettings,
)
from ..serial_worker import SerialConfig, SerialWorker, detect_best_baudrate, list_serial_ports
from ..utils import LogRecorder, format_timestamp
from .flow_layout import FlowLayout
from .terminal_view import TerminalView


class HistoryLineEdit(QLineEdit):
    """QLineEdit supporting Up/Down arrow command history navigation."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history: List[str] = []
        self._idx: int = 0

    def add_history(self, cmd: str) -> None:
        if not cmd:
            return
        if not self._history or self._history[-1] != cmd:
            self._history.append(cmd)
            if len(self._history) > 200:
                self._history.pop(0)
        self._idx = len(self._history)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Up and self._history:
            if self._idx > 0:
                self._idx -= 1
            self.setText(self._history[self._idx])
            return
        if event.key() == Qt.Key.Key_Down and self._history:
            if self._idx < len(self._history) - 1:
                self._idx += 1
                self.setText(self._history[self._idx])
            else:
                self._idx = len(self._history)
                self.clear()
            return
        super().keyPressEvent(event)


class BaudComboBox(QComboBox):
    """Editable baud-rate ComboBox supporting wheel/arrow stepping and full-digit display."""

    def __init__(self, baud_list: List[int], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._baud_list = sorted(baud_list)
        self.setEditable(True)
        for b in self._baud_list:
            self.addItem(str(b), b)
        self.setMaxVisibleItems(14)
        self.setMinimumContentsLength(8)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumWidth(112)
        if self.view() is not None:
            self.view().setMinimumWidth(120)
        self.setCurrentText("115200")
        self.currentTextChanged.connect(self._keep_left_visible)

    def _keep_left_visible(self, _text: str) -> None:
        le = self.lineEdit()
        if le is not None and not le.hasFocus():
            le.setCursorPosition(0)

    def step_baud(self, direction: int) -> int:
        """Step to next higher (direction > 0) or lower (direction < 0) standard baud rate."""
        try:
            cur = int(self.currentText().strip())
        except ValueError:
            cur = 115200

        if direction > 0:
            nxt = next((b for b in self._baud_list if b > cur), self._baud_list[-1])
        else:
            nxt = next((b for b in reversed(self._baud_list) if b < cur), self._baud_list[0])

        idx = self.findData(nxt)
        if idx >= 0:
            self.setCurrentIndex(idx)
        else:
            self.setCurrentText(str(nxt))
        le = self.lineEdit()
        if le is not None:
            le.setCursorPosition(0)
        return nxt

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.isEnabled():
            return
        dy = event.angleDelta().y()
        if dy > 0:
            self.step_baud(1)
        elif dy < 0:
            self.step_baud(-1)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Up and not self.view().isVisible():
            self.step_baud(1)
            return
        if event.key() == Qt.Key.Key_Down and not self.view().isVisible():
            self.step_baud(-1)
            return
        super().keyPressEvent(event)


class SerialAdvancedDialog(QDialog):
    """Dialog for configuring data bits, parity, stop bits, flow control, encoding, and TX echo."""

    def __init__(
        self,
        bytesize: int,
        parity: str,
        stopbits: float,
        flow_control: str,
        encoding: str,
        show_tx_echo: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("串口高级参数")
        self.setMinimumWidth(300)

        layout = QFormLayout(self)

        self.cmb_databits = QComboBox(self)
        for db in DATA_BITS:
            self.cmb_databits.addItem(str(db), db)
        self.cmb_databits.setCurrentIndex(max(0, self.cmb_databits.findData(bytesize)))

        self.cmb_parity = QComboBox(self)
        for label, code in PARITIES:
            self.cmb_parity.addItem(label, code)
        self.cmb_parity.setCurrentIndex(max(0, self.cmb_parity.findData(parity)))

        self.cmb_stopbits = QComboBox(self)
        for label, val in STOP_BITS:
            self.cmb_stopbits.addItem(label, val)
        self.cmb_stopbits.setCurrentIndex(max(0, self.cmb_stopbits.findData(stopbits)))

        self.cmb_flow = QComboBox(self)
        for label, val in FLOW_CONTROLS:
            self.cmb_flow.addItem(label, val)
        self.cmb_flow.setCurrentIndex(max(0, self.cmb_flow.findData(flow_control)))

        self.cmb_encoding = QComboBox(self)
        for label, enc in ENCODINGS:
            self.cmb_encoding.addItem(label, enc)
        self.cmb_encoding.setCurrentIndex(max(0, self.cmb_encoding.findData(encoding)))

        self.chk_tx_echo = QCheckBox("显示发送内容 ([TX] 回显)", self)
        self.chk_tx_echo.setChecked(show_tx_echo)

        layout.addRow("数据位 (Data Bits):", self.cmb_databits)
        layout.addRow("校验位 (Parity):", self.cmb_parity)
        layout.addRow("停止位 (Stop Bits):", self.cmb_stopbits)
        layout.addRow("流控 (Flow Control):", self.cmb_flow)
        layout.addRow("字符编码:", self.cmb_encoding)
        layout.addRow("", self.chk_tx_echo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)


class SessionWidget(QWidget):
    """
    A complete terminal session tab: supports either Serial Port or Android ADB Logcat,
    with ms/us timestamps, HEX send/display, real-time log recording, and export.
    """

    title_changed = Signal(str)
    status_changed = Signal(bool)
    _baud_probe_done = Signal(object, str)  # (best_baud: int|None, message: str)
    _adb_devices_ready = Signal(list, str, str)  # (devices, err, prev_serial)

    def __init__(
        self,
        settings: AppSettings,
        adb_manager: AdbManager,
        initial_mode: str = "serial",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.adb_manager = adb_manager
        self._mode = initial_mode  # 'serial' | 'adb'
        self._recorder = LogRecorder()

        # Serial advanced defaults
        self._bytesize = 8
        self._parity = "N"
        self._stopbits = 1.0
        self._flow_control = "none"
        self._encoding = "auto"
        self._show_tx_echo = True

        # Workers
        self.serial_worker = SerialWorker(self)
        self.adb_worker = AdbLogWorker(self.adb_manager, self)

        # Cyclic send timer
        self._repeat_timer = QTimer(self)
        self._repeat_timer.timeout.connect(self._on_send_clicked)

        self._build_ui()
        self._wire_signals()

        # Initial data population
        self._set_mode(initial_mode)
        if initial_mode == "serial":
            self.refresh_serial_ports()
        else:
            self.refresh_adb_devices()

    def _group(self, parent: QWidget, *widgets: QWidget) -> QWidget:
        box = QWidget(parent)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        for w in widgets:
            lay.addWidget(w)
        return box

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- Top Config Bar (Responsive FlowLayout so panes adapt to any width) ---
        top_panel = QWidget(self)
        top_panel.setObjectName("SessionToolbar")
        top_layout = QVBoxLayout(top_panel)
        top_layout.setContentsMargins(6, 5, 6, 5)
        top_layout.setSpacing(4)

        # Row 1: Type selector + Mode-specific connection groups (direct FlowLayout so items fill full width)
        self._row1_flow = FlowLayout(margin=0, h_spacing=6, v_spacing=4)

        self.cmb_session_type = QComboBox(top_panel)
        self.cmb_session_type.addItem("串口 Serial", "serial")
        self.cmb_session_type.addItem("手机日志 ADB", "adb")
        self.cmb_session_type.setFixedWidth(108)
        self.cmb_session_type.currentIndexChanged.connect(self._on_session_type_changed)
        self._row1_flow.addWidget(self.cmb_session_type)

        self._serial_groups = self._build_serial_groups(top_panel)
        self._adb_groups = self._build_adb_groups(top_panel)
        for g in self._serial_groups:
            self._row1_flow.addWidget(g)
        for g in self._adb_groups:
            self._row1_flow.addWidget(g)
        top_layout.addLayout(self._row1_flow)

        # Row 2: Timestamp, Display/Encoding (Serial) or Filter (ADB), Recording, Export, Clear
        row2_flow = FlowLayout(margin=0, h_spacing=6, v_spacing=4)

        self.cmb_timestamp = QComboBox(top_panel)
        for label, code in TIMESTAMP_MODES:
            self.cmb_timestamp.addItem(label, code)
        self.cmb_timestamp.setCurrentIndex(1)
        self.cmb_timestamp.currentIndexChanged.connect(self._on_timestamp_changed)
        row2_flow.addWidget(self._group(top_panel, QLabel("时间戳:", top_panel), self.cmb_timestamp))

        self.cmb_display_mode = QComboBox(top_panel)
        for label, code in DISPLAY_MODES:
            self.cmb_display_mode.addItem(label, code)
        self.cmb_display_mode.currentIndexChanged.connect(self._on_display_mode_changed)

        self.cmb_encoding = QComboBox(top_panel)
        for label, code in ENCODINGS:
            self.cmb_encoding.addItem(label, code)
        self.cmb_encoding.currentIndexChanged.connect(self._on_encoding_changed)

        self.serial_display_mode_grp = self._group(top_panel, QLabel("显示:", top_panel), self.cmb_display_mode)
        self.serial_encoding_grp = self._group(top_panel, QLabel("编码:", top_panel), self.cmb_encoding)
        row2_flow.addWidget(self.serial_display_mode_grp)
        row2_flow.addWidget(self.serial_encoding_grp)

        self.cmb_adb_level = QComboBox(top_panel)
        for lvl in ADB_LEVELS:
            self.cmb_adb_level.addItem(f"级别:{lvl}+", lvl)
        self.edt_adb_filter = QLineEdit(top_panel)
        self.edt_adb_filter.setPlaceholderText("关键字/Tag过滤...")
        self.edt_adb_filter.setFixedWidth(115)
        self.edt_adb_filter.textChanged.connect(self._on_adb_keyword_changed)
        self.chk_adb_clear = QCheckBox("清旧日志(-c)", top_panel)
        self.adb_filter_wrap = self._group(
            top_panel, self.cmb_adb_level, self.edt_adb_filter, self.chk_adb_clear
        )
        row2_flow.addWidget(self.adb_filter_wrap)

        self.btn_record = QPushButton("● 开始录制", top_panel)
        self.btn_record.setCheckable(True)
        self.btn_record.setObjectName("RecordBtn")
        self.btn_record.toggled.connect(self._on_record_toggled)

        self.btn_export = QPushButton("导出日志", top_panel)
        self.btn_export.clicked.connect(self.export_log)

        self.btn_autoscroll = QPushButton("自动滚屏", top_panel)
        self.btn_autoscroll.setCheckable(True)
        self.btn_autoscroll.setChecked(True)
        self.btn_autoscroll.toggled.connect(lambda on: self.terminal.set_auto_scroll(on))

        self.btn_clear = QPushButton("清屏", top_panel)
        self.btn_clear.clicked.connect(self._clear_terminal)

        row2_flow.addWidget(self._group(top_panel, self.btn_record, self.btn_export))
        row2_flow.addWidget(self._group(top_panel, self.btn_autoscroll, self.btn_clear))

        top_layout.addLayout(row2_flow)
        root.addWidget(top_panel)

        # --- Terminal View ---
        self.terminal = TerminalView(
            max_lines=self.settings.max_terminal_lines,
            font_family=self.settings.font_family,
            font_size=self.settings.font_size,
            parent=self,
        )
        self.terminal.export_requested.connect(self.export_log)
        root.addWidget(self.terminal, 1)

        # --- Bottom Command Bar ---
        bottom_panel = QWidget(self)
        bottom_panel.setObjectName("CommandBar")
        bottom_layout = QVBoxLayout(bottom_panel)
        bottom_layout.setContentsMargins(6, 5, 6, 4)
        bottom_layout.setSpacing(4)

        self.serial_cmd_widget = self._build_serial_cmd_bar(bottom_panel)
        self.adb_cmd_widget = self._build_adb_cmd_bar(bottom_panel)
        bottom_layout.addWidget(self.serial_cmd_widget)
        bottom_layout.addWidget(self.adb_cmd_widget)

        # Mini Status Bar
        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self.lbl_conn_dot = QLabel("●", bottom_panel)
        self.lbl_conn_dot.setStyleSheet("color: #64748B; font-size: 11px;")
        self.lbl_status = QLabel("就绪", bottom_panel)
        self.lbl_status.setStyleSheet("color: #94A3B8; font-size: 11px;")
        self.lbl_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_status.setMinimumWidth(40)
        self.lbl_fg_app = QLabel("", bottom_panel)
        self.lbl_fg_app.setStyleSheet("color: #38BDF8; font-size: 11px;")
        self.lbl_stats = QLabel("RX: 0 B | TX: 0 B", bottom_panel)
        self.lbl_stats.setStyleSheet("color: #94A3B8; font-size: 11px;")
        self.lbl_record_path = QLabel("", bottom_panel)
        self.lbl_record_path.setStyleSheet("color: #F87171; font-size: 11px;")

        status_row.addWidget(self.lbl_conn_dot)
        status_row.addWidget(self.lbl_status, 1)
        status_row.addWidget(self.lbl_fg_app)
        status_row.addWidget(self.lbl_record_path)
        status_row.addWidget(self.lbl_stats)
        bottom_layout.addLayout(status_row)

        root.addWidget(bottom_panel)

    def _build_serial_groups(self, parent: QWidget) -> List[QWidget]:
        self.cmb_port = QComboBox(parent)
        self.cmb_port.setEditable(True)
        self.cmb_port.setMinimumWidth(140)
        self.cmb_port.setMaximumWidth(260)
        self.cmb_port.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

        self.btn_refresh_ports = QPushButton("↻", parent)
        self.btn_refresh_ports.setFixedWidth(28)
        self.btn_refresh_ports.setStyleSheet("padding: 2px 4px;")
        self.btn_refresh_ports.setToolTip("刷新串口列表")
        self.btn_refresh_ports.clicked.connect(self.refresh_serial_ports)

        self.cmb_baud = BaudComboBox(BAUD_RATES, parent)
        self.cmb_baud.setToolTip("波特率 (支持 1200 - 3000000，支持鼠标滚轮滑动、上下按钮及手动输入)")

        baud_step_box = QWidget(parent)
        step_lay = QVBoxLayout(baud_step_box)
        step_lay.setContentsMargins(0, 0, 0, 0)
        step_lay.setSpacing(1)
        self.btn_baud_up = QPushButton("▲", baud_step_box)
        self.btn_baud_up.setFixedSize(20, 14)
        self.btn_baud_up.setAutoRepeat(True)
        self.btn_baud_up.setStyleSheet("padding: 0px; font-size: 9px; min-height: 12px;")
        self.btn_baud_up.setToolTip("切换到更高波特率")
        self.btn_baud_up.clicked.connect(lambda: self.cmb_baud.step_baud(1))

        self.btn_baud_down = QPushButton("▼", baud_step_box)
        self.btn_baud_down.setFixedSize(20, 14)
        self.btn_baud_down.setAutoRepeat(True)
        self.btn_baud_down.setStyleSheet("padding: 0px; font-size: 9px; min-height: 12px;")
        self.btn_baud_down.setToolTip("切换到更低波特率")
        self.btn_baud_down.clicked.connect(lambda: self.cmb_baud.step_baud(-1))

        step_lay.addWidget(self.btn_baud_up)
        step_lay.addWidget(self.btn_baud_down)

        self.btn_auto_baud = QPushButton("测速", parent)
        self.btn_auto_baud.setToolTip("自动扫描常见波特率并选择最匹配当前数据流的波特率")
        self.btn_auto_baud.clicked.connect(self._auto_detect_baud)

        self.chk_dtr = QCheckBox("DTR", parent)
        self.chk_dtr.setChecked(False)
        self.chk_dtr.setToolTip("控制串口 DTR 引脚电平（默认关闭，防止 CH340/ESP/MCU 被复位）")
        self.chk_dtr.toggled.connect(self._on_dtr_toggled)

        self.chk_rts = QCheckBox("RTS", parent)
        self.chk_rts.setChecked(False)
        self.chk_rts.setToolTip("控制串口 RTS 引脚电平（默认关闭，防止进入下载模式或复位）")
        self.chk_rts.toggled.connect(self._on_rts_toggled)

        self.btn_serial_adv = QPushButton("参数⚙", parent)
        self.btn_serial_adv.setToolTip("数据位/校验位/停止位/流控/编码")
        self.btn_serial_adv.clicked.connect(self._open_serial_advanced)

        self.btn_serial_connect = QPushButton("打开串口", parent)
        self.btn_serial_connect.setObjectName("ConnectBtn")
        self.btn_serial_connect.clicked.connect(self._toggle_serial_connection)

        return [
            self._group(parent, QLabel("串口:", parent), self.cmb_port, self.btn_refresh_ports),
            self._group(parent, QLabel("波特率:", parent), self.cmb_baud, baud_step_box, self.btn_auto_baud),
            self._group(parent, self.chk_dtr, self.chk_rts, self.btn_serial_adv, self.btn_serial_connect),
        ]

    def _build_adb_groups(self, parent: QWidget) -> List[QWidget]:
        self.cmb_adb_device = QComboBox(parent)
        self.cmb_adb_device.setMinimumWidth(110)
        self.cmb_adb_device.setMaximumWidth(210)
        self.cmb_adb_device.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

        self.btn_refresh_adb = QPushButton("↻", parent)
        self.btn_refresh_adb.setFixedWidth(28)
        self.btn_refresh_adb.setStyleSheet("padding: 2px 4px;")
        self.btn_refresh_adb.setToolTip("刷新已连接手机 (adb devices)")
        self.btn_refresh_adb.clicked.connect(self.refresh_adb_devices)

        self.cmb_adb_mode = QComboBox(parent)
        for label, code in ADB_LOG_TYPES:
            self.cmb_adb_mode.addItem(label, code)
        self.cmb_adb_mode.currentIndexChanged.connect(self._on_adb_mode_changed)

        self.cmb_adb_buffer = QComboBox(parent)
        for label, val in ADB_BUFFERS:
            self.cmb_adb_buffer.addItem(label, val)

        self.cmb_adb_package = QComboBox(parent)
        self.cmb_adb_package.setEditable(True)
        self.cmb_adb_package.setMinimumWidth(130)
        self.cmb_adb_package.setMaximumWidth(220)
        self.cmb_adb_package.lineEdit().setPlaceholderText("选择或输入包名...")
        self.btn_fetch_pkgs = QPushButton("获取APP", parent)
        self.btn_fetch_pkgs.setToolTip("读取手机已安装的第三方 APP 包名列表")
        self.btn_fetch_pkgs.clicked.connect(self._fetch_adb_packages)
        self.btn_detect_fg = QPushButton("识别前台", parent)
        self.btn_detect_fg.setToolTip("立即检测当前手机屏幕前台页面 APP")
        self.btn_detect_fg.clicked.connect(self._detect_foreground_now)
        self.chk_follow_fg = QCheckBox("自动跟随切换", parent)
        self.chk_follow_fg.setChecked(True)
        self.chk_follow_fg.toggled.connect(self._on_follow_fg_toggled)

        self.adb_app_pkg_grp = self._group(parent, self.cmb_adb_package, self.btn_fetch_pkgs)
        self.adb_app_fg_grp = self._group(parent, self.btn_detect_fg, self.chk_follow_fg)

        self.btn_adb_start = QPushButton("开始抓取", parent)
        self.btn_adb_start.setObjectName("ConnectBtn")
        self.btn_adb_start.clicked.connect(self._toggle_adb_capture)

        return [
            self._group(parent, QLabel("设备:", parent), self.cmb_adb_device, self.btn_refresh_adb),
            self._group(parent, QLabel("类型:", parent), self.cmb_adb_mode, self.cmb_adb_buffer),
            self.adb_app_pkg_grp,
            self.adb_app_fg_grp,
            self.btn_adb_start,
        ]

    def _build_serial_cmd_bar(self, parent: QWidget) -> QWidget:
        w = QWidget(parent)
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(5)

        self.btn_quick_cmds = QPushButton("快捷▾", w)
        self.btn_quick_cmds.clicked.connect(self._show_quick_commands_menu)

        self.edt_serial_cmd = HistoryLineEdit(w)
        self.edt_serial_cmd.setMinimumWidth(60)
        self.edt_serial_cmd.setPlaceholderText("输入发送内容 (↑/↓ 切换历史，HEX可用空格分隔如 AA 55 01)...")
        self.edt_serial_cmd.returnPressed.connect(self._on_send_clicked)

        self.btn_send = QPushButton("发送", w)
        self.btn_send.setObjectName("PrimaryBtn")
        self.btn_send.clicked.connect(self._on_send_clicked)

        top_row.addWidget(self.btn_quick_cmds)
        top_row.addWidget(self.edt_serial_cmd, 1)
        top_row.addWidget(self.btn_send)
        outer.addLayout(top_row)

        opts_flow = FlowLayout(margin=0, h_spacing=6, v_spacing=3)
        self.chk_hex_send = QCheckBox("HEX发送", w)

        self.cmb_line_ending = QComboBox(w)
        for label, val in LINE_ENDINGS:
            self.cmb_line_ending.addItem(label, val)
        self.cmb_line_ending.setCurrentIndex(1)  # \r\n default
        self.cmb_line_ending.setFixedWidth(64)

        self.chk_repeat = QCheckBox("定时", w)
        self.chk_repeat.toggled.connect(self._on_repeat_toggled)
        self.spn_repeat_ms = QSpinBox(w)
        self.spn_repeat_ms.setRange(50, 3600000)
        self.spn_repeat_ms.setValue(1000)
        self.spn_repeat_ms.setSuffix("ms")
        self.spn_repeat_ms.setFixedWidth(94)

        opts_flow.addWidget(self._group(w, self.chk_hex_send, self.cmb_line_ending))
        opts_flow.addWidget(self._group(w, self.chk_repeat, self.spn_repeat_ms))
        outer.addLayout(opts_flow)
        return w

    def _build_adb_cmd_bar(self, parent: QWidget) -> QWidget:
        w = QWidget(parent)
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(5)

        self.edt_adb_shell = HistoryLineEdit(w)
        self.edt_adb_shell.setMinimumWidth(60)
        self.edt_adb_shell.setPlaceholderText("输入 adb shell 命令执行 (如 getprop, ps -A)...")
        self.edt_adb_shell.returnPressed.connect(self._run_adb_shell_cmd)

        self.btn_adb_shell = QPushButton("执行 Shell", w)
        self.btn_adb_shell.setObjectName("PrimaryBtn")
        self.btn_adb_shell.clicked.connect(self._run_adb_shell_cmd)

        top_row.addWidget(self.edt_adb_shell, 1)
        top_row.addWidget(self.btn_adb_shell)
        outer.addLayout(top_row)

        opts_flow = FlowLayout(margin=0, h_spacing=6, v_spacing=3)
        self.btn_adb_fg_check = QPushButton("查前台APP", w)
        self.btn_adb_fg_check.clicked.connect(self._detect_foreground_now)

        self.btn_adb_clear_dev = QPushButton("清手机缓存(-c)", w)
        self.btn_adb_clear_dev.clicked.connect(self._clear_device_logcat)

        opts_flow.addWidget(self._group(w, self.btn_adb_fg_check, self.btn_adb_clear_dev))
        outer.addLayout(opts_flow)
        return w

    def _wire_signals(self) -> None:
        self.serial_worker.line_received.connect(self._on_line_received)
        self.serial_worker.state_changed.connect(self._on_serial_state_changed)
        self.serial_worker.error_occurred.connect(self._on_worker_error)
        self.serial_worker.stats_updated.connect(self._on_serial_stats)

        self.adb_worker.line_received.connect(self._on_line_received)
        self.adb_worker.state_changed.connect(self._on_adb_state_changed)
        self.adb_worker.foreground_changed.connect(self._on_adb_fg_changed)
        self.adb_worker.error_occurred.connect(self._on_worker_error)
        self.adb_worker.stats_updated.connect(self._on_adb_stats)
        self._baud_probe_done.connect(self._on_baud_probe_done)
        self._adb_devices_ready.connect(self._on_adb_devices_ready)

    # --- Mode & Settings Synchronization ---

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        idx = self.cmb_session_type.findData(mode)
        if idx >= 0 and self.cmb_session_type.currentIndex() != idx:
            self.cmb_session_type.blockSignals(True)
            self.cmb_session_type.setCurrentIndex(idx)
            self.cmb_session_type.blockSignals(False)

        is_serial = mode == "serial"
        for g in self._serial_groups:
            g.setVisible(is_serial)
        for g in self._adb_groups:
            g.setVisible(not is_serial)
        self.serial_cmd_widget.setVisible(is_serial)
        self.adb_cmd_widget.setVisible(not is_serial)
        self.serial_display_mode_grp.setVisible(is_serial)
        self.serial_encoding_grp.setVisible(is_serial)
        self.adb_filter_wrap.setVisible(not is_serial)
        self.lbl_fg_app.setVisible(not is_serial)
        if not is_serial:
            self._on_adb_mode_changed()
            self.lbl_stats.setText("Lines: 0 | 0 B")
        else:
            self.lbl_stats.setText("RX: 0 B | TX: 0 B")
        self._row1_flow.invalidate()
        self._update_tab_title()

    def _on_session_type_changed(self) -> None:
        target_mode = self.cmb_session_type.currentData()
        if target_mode == self._mode:
            return
        if self.serial_worker.is_connected or self.adb_worker.is_running:
            QMessageBox.information(self, "提示", "请先断开当前连接/停止抓取后再切换会话类型。")
            idx = self.cmb_session_type.findData(self._mode)
            self.cmb_session_type.blockSignals(True)
            self.cmb_session_type.setCurrentIndex(idx)
            self.cmb_session_type.blockSignals(False)
            return
        self._set_mode(target_mode)
        if target_mode == "serial":
            self.refresh_serial_ports()
        else:
            self.refresh_adb_devices()

    def set_timestamp_mode(self, mode: str) -> None:
        idx = self.cmb_timestamp.findData(mode)
        if idx >= 0:
            self.cmb_timestamp.setCurrentIndex(idx)

    def _on_timestamp_changed(self) -> None:
        mode = self.cmb_timestamp.currentData()
        self.serial_worker.timestamp_mode = mode
        self.adb_worker.timestamp_mode = mode
        if self._mode == "serial":
            self._rerender_serial_buffer()

    def _on_display_mode_changed(self) -> None:
        self.serial_worker.display_mode = str(self.cmb_display_mode.currentData() or "auto")
        self._rerender_serial_buffer()

    def _on_encoding_changed(self) -> None:
        enc = str(self.cmb_encoding.currentData() or "auto")
        self._encoding = enc
        self.serial_worker.encoding = enc
        self._rerender_serial_buffer()

    def _rerender_serial_buffer(self) -> None:
        if self._mode != "serial":
            return
        lines = self.serial_worker.render_history_lines()
        if lines:
            self.terminal.replace_lines(lines)

    def _on_adb_keyword_changed(self, text: str) -> None:
        self.adb_worker.keyword_filter = text

    def _on_follow_fg_toggled(self, checked: bool) -> None:
        self.adb_worker.follow_foreground = checked

    def _on_adb_mode_changed(self) -> None:
        log_type = self.cmb_adb_mode.currentData()
        is_full = log_type == "full"
        is_fg = log_type == "foreground"
        is_pkg = log_type == "package"
        self.cmb_adb_buffer.setVisible(is_full)
        self.adb_app_pkg_grp.setVisible(is_pkg)
        self.adb_app_fg_grp.setVisible(is_fg)
        self._row1_flow.invalidate()
        self._update_tab_title()

    # --- Serial Operations ---

    def refresh_serial_ports(self) -> None:
        current_port = self._selected_serial_port()
        self.cmb_port.clear()
        ports = list_serial_ports()
        for p in ports:
            self.cmb_port.addItem(p.display_name, p.device)
        if not ports:
            self.cmb_port.setEditText("COM1")
        elif current_port:
            idx = self.cmb_port.findData(current_port)
            if idx >= 0:
                self.cmb_port.setCurrentIndex(idx)
            else:
                self.cmb_port.setEditText(current_port)
        if self.cmb_port.lineEdit() is not None:
            self.cmb_port.lineEdit().setCursorPosition(0)

    def _selected_serial_port(self) -> str:
        idx = self.cmb_port.currentIndex()
        text = self.cmb_port.currentText().strip()
        if idx >= 0 and self.cmb_port.itemText(idx) == text:
            data = self.cmb_port.itemData(idx)
            if data:
                return str(data)
        return text.split(" - ")[0].strip()

    def _open_serial_advanced(self) -> None:
        dlg = SerialAdvancedDialog(
            bytesize=self._bytesize,
            parity=self._parity,
            stopbits=self._stopbits,
            flow_control=self._flow_control,
            encoding=self._encoding,
            show_tx_echo=self._show_tx_echo,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._bytesize = int(dlg.cmb_databits.currentData())
            self._parity = str(dlg.cmb_parity.currentData())
            self._stopbits = float(dlg.cmb_stopbits.currentData())
            self._flow_control = str(dlg.cmb_flow.currentData())
            self._encoding = str(dlg.cmb_encoding.currentData())
            self._show_tx_echo = dlg.chk_tx_echo.isChecked()
            self.serial_worker.encoding = self._encoding
            self.serial_worker.show_tx_echo = self._show_tx_echo
            enc_idx = self.cmb_encoding.findData(self._encoding)
            if enc_idx >= 0:
                self.cmb_encoding.blockSignals(True)
                self.cmb_encoding.setCurrentIndex(enc_idx)
                self.cmb_encoding.blockSignals(False)
            self._rerender_serial_buffer()

    def _on_dtr_toggled(self, checked: bool) -> None:
        self.serial_worker.set_dtr(checked)

    def _on_rts_toggled(self, checked: bool) -> None:
        self.serial_worker.set_rts(checked)

    def _auto_detect_baud(self) -> None:
        if self.serial_worker.is_connected:
            QMessageBox.information(self, "提示", "请先断开串口后再执行自动测速。")
            return
        port = self._selected_serial_port()
        if not port:
            QMessageBox.warning(self, "提示", "请先选择串口。")
            return
        self.btn_auto_baud.setEnabled(False)
        self.btn_auto_baud.setText("测速中")
        self.lbl_status.setText(f"正在检测 {port} 波特率...")
        cfg = SerialConfig(
            port=port,
            bytesize=self._bytesize,
            parity=self._parity,
            stopbits=self._stopbits,
            flow_control=self._flow_control,
            dtr=self.chk_dtr.isChecked(),
            rts=self.chk_rts.isChecked(),
        )

        def _worker() -> None:
            best, msg = detect_best_baudrate(cfg)
            self._baud_probe_done.emit(best, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_baud_probe_done(self, best_baud: object, msg: str) -> None:
        self.btn_auto_baud.setEnabled(not self.serial_worker.is_connected)
        self.btn_auto_baud.setText("测速")
        self.lbl_status.setText(msg)
        ts = format_timestamp(self.cmb_timestamp.currentData())
        if isinstance(best_baud, int):
            self.cmb_baud.setCurrentText(str(best_baud))
            self.terminal.append_line(f"{ts}[AUTO-BAUD] {msg}", "I")
        else:
            self.terminal.append_line(f"{ts}[AUTO-BAUD] {msg}", "W")

    def _toggle_serial_connection(self) -> None:
        if self.serial_worker.is_connected:
            self.chk_repeat.setChecked(False)
            self.serial_worker.disconnect_port()
            return

        port = self._selected_serial_port()
        if not port:
            QMessageBox.warning(self, "串口错误", "请先选择或输入串口号 (例如 COM3)。")
            return
        try:
            baud = int(self.cmb_baud.currentText().strip())
            if baud <= 0:
                raise ValueError()
        except ValueError:
            QMessageBox.warning(self, "波特率错误", "请输入有效的正整数波特率 (如 9600 - 921600)。")
            return

        self.serial_worker.timestamp_mode = self.cmb_timestamp.currentData()
        self.serial_worker.display_mode = str(self.cmb_display_mode.currentData() or "auto")
        self.serial_worker.encoding = str(self.cmb_encoding.currentData() or "auto")
        self.serial_worker.show_tx_echo = self._show_tx_echo

        cfg = SerialConfig(
            port=port,
            baudrate=baud,
            bytesize=self._bytesize,
            parity=self._parity,
            stopbits=self._stopbits,
            flow_control=self._flow_control,
            dtr=self.chk_dtr.isChecked(),
            rts=self.chk_rts.isChecked(),
        )
        self.serial_worker.connect_port(cfg)

    def _on_serial_state_changed(self, connected: bool, msg: str) -> None:
        self.btn_serial_connect.setText("断开串口" if connected else "打开串口")
        self.btn_serial_connect.setProperty("connected", connected)
        self.btn_serial_connect.style().unpolish(self.btn_serial_connect)
        self.btn_serial_connect.style().polish(self.btn_serial_connect)
        self.cmb_port.setEnabled(not connected)
        self.cmb_baud.setEnabled(not connected)
        self.btn_baud_up.setEnabled(not connected)
        self.btn_baud_down.setEnabled(not connected)
        self.btn_refresh_ports.setEnabled(not connected)
        self.btn_auto_baud.setEnabled(not connected)
        self.btn_serial_adv.setEnabled(not connected)
        self.lbl_conn_dot.setStyleSheet(
            f"color: {'#22C55E' if connected else '#64748B'}; font-size: 11px;"
        )
        self.lbl_status.setText(msg)
        self._update_tab_title()
        self.status_changed.emit(connected)

    def _on_serial_stats(self, rx: int, tx: int) -> None:
        self.lbl_stats.setText(f"RX: {rx:,} B | TX: {tx:,} B")

    def _on_repeat_toggled(self, checked: bool) -> None:
        if checked:
            if not self.serial_worker.is_connected:
                self.chk_repeat.setChecked(False)
                QMessageBox.information(self, "提示", "请先打开串口再启用定时发送。")
                return
            self._repeat_timer.start(self.spn_repeat_ms.value())
        else:
            self._repeat_timer.stop()

    def _on_send_clicked(self) -> None:
        text = self.edt_serial_cmd.text()
        is_hex = self.chk_hex_send.isChecked()
        ending = str(self.cmb_line_ending.currentData() or "")
        if not text and not ending:
            return
        ok = self.serial_worker.send_data(text, is_hex=is_hex, line_ending=ending)
        if ok and text:
            self.edt_serial_cmd.add_history(text)

    def _show_quick_commands_menu(self) -> None:
        menu = QMenu(self)
        for item in self.settings.quick_commands:
            name = item.get("name", item.get("payload", ""))
            payload = item.get("payload", "")
            is_hex = bool(item.get("is_hex", False))
            ending = item.get("line_ending", "\r\n")
            label = f"{name} [{'HEX' if is_hex else 'ASCII'}]: {payload}"
            act = menu.addAction(label)
            act.triggered.connect(
                lambda _=False, p=payload, hx=is_hex, le=ending: self._trigger_quick_command(p, hx, le)
            )
        if not self.settings.quick_commands:
            empty = menu.addAction("(暂无快捷命令)")
            empty.setEnabled(False)
        menu.exec(self.btn_quick_cmds.mapToGlobal(self.btn_quick_cmds.rect().bottomLeft()))

    def _trigger_quick_command(self, payload: str, is_hex: bool, line_ending: str) -> None:
        self.edt_serial_cmd.setText(payload)
        self.chk_hex_send.setChecked(is_hex)
        idx = self.cmb_line_ending.findData(line_ending)
        if idx >= 0:
            self.cmb_line_ending.setCurrentIndex(idx)
        if self.serial_worker.is_connected:
            self.serial_worker.send_data(payload, is_hex=is_hex, line_ending=line_ending)
            self.edt_serial_cmd.add_history(payload)

    # --- ADB Operations ---

    def refresh_adb_devices(self) -> None:
        prev_serial = self._selected_adb_serial()
        self.btn_refresh_adb.setEnabled(False)
        if self.cmb_adb_device.count() == 0:
            self.cmb_adb_device.addItem("正在扫描设备...", "")
        self.lbl_status.setText("正在扫描 ADB 设备...")

        def _scan() -> None:
            devices, err = self.adb_manager.list_devices()
            self._adb_devices_ready.emit(devices, err, prev_serial)

        threading.Thread(target=_scan, daemon=True).start()

    def _on_adb_devices_ready(self, devices: list, err: str, prev_serial: str) -> None:
        self.btn_refresh_adb.setEnabled(True)
        self.cmb_adb_device.clear()
        if err:
            self.cmb_adb_device.addItem("ADB异常 (请检查状态栏)", "")
            self.lbl_status.setText(err)
            if hasattr(self, "terminal"):
                self.terminal.append_line(f"{format_timestamp(self.cmb_timestamp.currentData())}[ADB] {err}", "E")
            return
        for dev in devices:
            self.cmb_adb_device.addItem(dev.display_name, dev.serial)
        if not devices:
            self.cmb_adb_device.addItem("未检测到设备", "")
            self.lbl_status.setText("未检测到 ADB 设备")
        else:
            self.lbl_status.setText(f"已检测到 {len(devices)} 台设备")
            if prev_serial:
                idx = self.cmb_adb_device.findData(prev_serial)
                if idx >= 0:
                    self.cmb_adb_device.setCurrentIndex(idx)

    def _selected_adb_serial(self) -> str:
        data = self.cmb_adb_device.currentData()
        return str(data) if data else ""

    def _fetch_adb_packages(self) -> None:
        serial = self._selected_adb_serial()
        if not serial:
            QMessageBox.warning(self, "提示", "请先连接并选择 Android 设备。")
            return
        pkgs = self.adb_manager.list_packages(serial, third_party_only=True)
        if not pkgs:
            pkgs = self.adb_manager.list_packages(serial, third_party_only=False)
        current = self.cmb_adb_package.currentText().strip()
        self.cmb_adb_package.clear()
        for p in pkgs:
            self.cmb_adb_package.addItem(p)
        if current:
            self.cmb_adb_package.setCurrentText(current)
        self.terminal.append_line(
            f"{format_timestamp(self.cmb_timestamp.currentData())}[ADB] 已加载 {len(pkgs)} 个 APP 包名",
            "I",
        )

    def _detect_foreground_now(self) -> None:
        serial = self._selected_adb_serial()
        if not serial:
            QMessageBox.warning(self, "提示", "请先连接并选择 Android 设备。")
            return
        fg = self.adb_manager.get_foreground_app(serial)
        ts = format_timestamp(self.cmb_timestamp.currentData())
        if fg:
            pid_str = ",".join(map(str, fg.pids)) if fg.pids else "未知"
            self.lbl_fg_app.setText(f"前台: {fg.package} (PID:{pid_str})")
            if self.cmb_adb_mode.currentData() == "package":
                self.cmb_adb_package.setCurrentText(fg.package)
            self.terminal.append_line(
                f"{ts}[ADB] 当前前台页面 APP: {fg.package} | Activity: {fg.activity} | PID: {pid_str}",
                "I",
            )
        else:
            self.terminal.append_line(f"{ts}[ADB] 未检测到当前前台 APP（请确保屏幕已解锁亮屏）", "W")

    def _clear_device_logcat(self) -> None:
        serial = self._selected_adb_serial()
        if not serial:
            return
        ok, msg = self.adb_manager.clear_logcat(serial)
        ts = format_timestamp(self.cmb_timestamp.currentData())
        self.terminal.append_line(f"{ts}[ADB] {msg}", "I" if ok else "W")

    def _run_adb_shell_cmd(self) -> None:
        serial = self._selected_adb_serial()
        cmd = self.edt_adb_shell.text().strip()
        if not serial:
            QMessageBox.warning(self, "提示", "请先选择 Android 设备。")
            return
        if not cmd:
            return
        self.edt_adb_shell.add_history(cmd)
        ts = format_timestamp(self.cmb_timestamp.currentData())
        self.terminal.append_line(f"{ts}$ adb -s {serial} shell {cmd}", "TX")
        code, out, err = self.adb_manager.run_shell(serial, cmd)
        if out:
            for ln in out.splitlines():
                self.terminal.append_line(ln, "")
        if err:
            for ln in err.splitlines():
                self.terminal.append_line(ln, "E")
        if code != 0 and not err:
            self.terminal.append_line(f"[exit {code}]", "W")

    def _toggle_adb_capture(self) -> None:
        if self.adb_worker.is_running:
            self.adb_worker.stop_capture()
            return

        serial = self._selected_adb_serial()
        if not serial:
            devices, err = self.adb_manager.list_devices()
            self._on_adb_devices_ready(devices, err, "")
            serial = self._selected_adb_serial()
        if not serial:
            QMessageBox.warning(self, "未检测到手机", "请通过 USB 连接手机并开启开发者选项中的「USB调试」。")
            return

        self.adb_worker.timestamp_mode = self.cmb_timestamp.currentData()
        self.adb_worker.keyword_filter = self.edt_adb_filter.text()

        cfg = AdbLogConfig(
            serial=serial,
            mode=str(self.cmb_adb_mode.currentData()),
            package_name=self.cmb_adb_package.currentText().strip(),
            follow_foreground=self.chk_follow_fg.isChecked(),
            buffers=str(self.cmb_adb_buffer.currentData() or "main,system,crash"),
            min_level=str(self.cmb_adb_level.currentData() or "V"),
            tag_filter="",
            clear_before_start=self.chk_adb_clear.isChecked(),
        )
        self.adb_worker.start_capture(cfg)

    def _on_adb_state_changed(self, running: bool, msg: str) -> None:
        self.btn_adb_start.setText("停止抓取" if running else "开始抓取")
        self.btn_adb_start.setProperty("connected", running)
        self.btn_adb_start.style().unpolish(self.btn_adb_start)
        self.btn_adb_start.style().polish(self.btn_adb_start)
        self.cmb_adb_device.setEnabled(not running)
        self.cmb_adb_mode.setEnabled(not running)
        self.cmb_adb_buffer.setEnabled(not running)
        self.cmb_adb_level.setEnabled(not running)
        self.lbl_conn_dot.setStyleSheet(
            f"color: {'#22C55E' if running else '#64748B'}; font-size: 11px;"
        )
        self.lbl_status.setText(msg)
        self._update_tab_title()
        self.status_changed.emit(running)

    def _on_adb_fg_changed(self, pkg: str, pids: list) -> None:
        pid_str = ",".join(map(str, pids)) if pids else "等待中"
        self.lbl_fg_app.setText(f"APP: {pkg} (PID:{pid_str})")

    def _on_adb_stats(self, lines: int, b: int) -> None:
        self.lbl_stats.setText(f"Lines: {lines:,} | {b:,} B")

    # --- Output, Recording, Export ---

    def _on_line_received(self, line: str, hint: str) -> None:
        self.terminal.append_line(line, hint)
        if self._recorder.is_recording:
            self._recorder.write_line(line)

    def _on_worker_error(self, msg: str) -> None:
        ts = format_timestamp(self.cmb_timestamp.currentData())
        self.terminal.append_line(f"{ts}[ERROR] {msg}", "E")

    def _on_record_toggled(self, checked: bool) -> None:
        if checked:
            prefix = self._session_prefix()
            try:
                path = self._recorder.start(self.settings.log_dir, prefix)
            except Exception as exc:
                self.btn_record.setChecked(False)
                QMessageBox.critical(self, "录制失败", f"无法创建日志文件: {exc}")
                return
            self.btn_record.setText("■ 停止录制")
            self.lbl_record_path.setText(f"录制中: {path.name}")
            self.lbl_record_path.setToolTip(str(path))
            self.terminal.append_line(
                f"{format_timestamp(self.cmb_timestamp.currentData())}[LOG] 开始实时录制到: {path}",
                "I",
            )
        else:
            path = self._recorder.stop()
            self.btn_record.setText("● 开始录制")
            self.lbl_record_path.setText("")
            self.lbl_record_path.setToolTip("")
            if path:
                self.terminal.append_line(
                    f"{format_timestamp(self.cmb_timestamp.currentData())}[LOG] 录制已保存: {path}",
                    "I",
                )

    def export_log(self) -> None:
        text = self.terminal.get_all_text()
        if not text.strip():
            QMessageBox.information(self, "导出日志", "当前窗口没有可导出的日志内容。")
            return
        Path(self.settings.log_dir).mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"{self._session_prefix()}_{ts}.log"
        target, _ = QFileDialog.getSaveFileName(
            self,
            "导出日志",
            str(Path(self.settings.log_dir) / default_name),
            "Log Files (*.log *.txt);;All Files (*.*)",
        )
        if not target:
            return
        try:
            Path(target).write_text(text, encoding="utf-8")
            self.terminal.append_line(
                f"{format_timestamp(self.cmb_timestamp.currentData())}[LOG] 已导出日志到: {target}",
                "I",
            )
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", f"保存文件失败: {exc}")

    def _clear_terminal(self) -> None:
        self.serial_worker.clear_history()
        self.terminal.clear_output()

    def _session_prefix(self) -> str:
        if self._mode == "serial":
            port = self._selected_serial_port() or "serial"
            return f"serial_{port}"
        log_type = self.cmb_adb_mode.currentData()
        if log_type == "package":
            pkg = self.cmb_adb_package.currentText().strip() or "app"
            return f"adb_{pkg}"
        if log_type == "foreground":
            return "adb_foreground_app"
        return "adb_device"

    def suggested_title(self) -> str:
        if self._mode == "serial":
            port = self._selected_serial_port() or "串口"
            return f"{port}" if self.serial_worker.is_connected else f"串口 ({port})"
        log_type = self.cmb_adb_mode.currentData()
        if log_type == "full":
            return "手机整机日志"
        if log_type == "foreground":
            return "前台APP日志"
        pkg = self.cmb_adb_package.currentText().strip()
        return f"APP:{pkg.split('.')[-1]}" if pkg else "指定APP日志"

    def _update_tab_title(self) -> None:
        self.title_changed.emit(self.suggested_title())

    def cleanup(self) -> None:
        self._repeat_timer.stop()
        if self.serial_worker.is_connected:
            self.serial_worker.disconnect_port()
        if self.adb_worker.is_running:
            self.adb_worker.stop_capture()
        if self._recorder.is_recording:
            self._recorder.stop()
