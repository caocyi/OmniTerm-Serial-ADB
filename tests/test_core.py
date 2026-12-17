from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.adb_worker import (
    AdbManager,
    parse_adb_devices_output,
    parse_foreground_component,
    parse_pids_output,
)
from app.config import BAUD_RATES, resolve_adb_executable
from app.utils import (
    LogRecorder,
    format_bytes_as_hex,
    format_timestamp,
    parse_hex_string,
    strip_ansi,
)
from app.widgets.main_window import MainWindow


def test_baud_rates_range():
    assert 9600 in BAUD_RATES
    assert 115200 in BAUD_RATES
    assert 921600 in BAUD_RATES
    assert min(BAUD_RATES) <= 9600
    assert max(BAUD_RATES) >= 921600


def test_baud_combobox_stepping_and_width(qt_app):
    from app.widgets.session_pane import BaudComboBox

    cmb = BaudComboBox(BAUD_RATES)
    assert cmb.currentText() == "115200"
    assert cmb.step_baud(1) == 230400
    assert cmb.currentText() == "230400"
    assert cmb.step_baud(-1) == 115200
    assert cmb.step_baud(-1) == 74880

    # Custom intermediate baud rate steps cleanly to nearest higher/lower rate
    cmb.setCurrentText("100000")
    assert cmb.step_baud(1) == 115200
    cmb.setCurrentText("100000")
    assert cmb.step_baud(-1) == 74880

    # Max 7-digit baud rate fits without clipping cursor
    cmb.setCurrentText("3000000")
    assert cmb.minimumWidth() >= 112
    assert cmb.lineEdit().cursorPosition() == 0


def test_timestamp_precision():
    dt = datetime(2026, 12, 15, 12, 30, 45, 123456)
    assert format_timestamp("off", dt) == ""
    assert format_timestamp("ms", dt) == "[2026-12-15 12:30:45.123] "
    assert format_timestamp("us", dt) == "[2026-12-15 12:30:45.123456] "


def test_hex_parse_and_format():
    assert parse_hex_string("AA 55 01 0D 0A") == b"\xaa\x55\x01\r\n"
    assert parse_hex_string("0xaa,0x55;ff") == b"\xaa\x55\xff"
    assert parse_hex_string("deadbeef") == b"\xde\xad\xbe\xef"
    assert format_bytes_as_hex(b"\xaa\x55\x01") == "AA 55 01"

    with pytest.raises(ValueError):
        parse_hex_string("")
    with pytest.raises(ValueError):
        parse_hex_string("ABC")
    with pytest.raises(ValueError):
        parse_hex_string("ZZ 11")


def test_strip_ansi():
    assert strip_ansi("\x1b[32mOK\x1b[0m\r\n") == "OK\r\n"


def test_log_recorder(tmp_path: Path):
    rec = LogRecorder()
    assert not rec.is_recording
    path = rec.start(tmp_path, "COM11")
    assert rec.is_recording
    rec.write_line("[2026-12-15 12:00:00.001] hello")
    rec.write_line("[2026-12-15 12:00:00.002] world")
    lines, b = rec.stats
    assert lines == 2
    assert b > 0
    saved = rec.stop()
    assert saved == path
    assert not rec.is_recording
    content = path.read_text(encoding="utf-8")
    assert "hello" in content and "world" in content


def test_adb_parsers():
    devices_out = (
        "List of devices attached\n"
        "R58M123456A            device product:beyond1 model:SM_G973F device:beyond1\n"
        "emulator-5554          offline\n"
    )
    devs = parse_adb_devices_output(devices_out)
    assert len(devs) == 2
    assert devs[0].serial == "R58M123456A"
    assert devs[0].model == "SM_G973F"
    assert devs[1].state == "offline"

    dumpsys_activity = (
        "  topResumedActivity=ActivityRecord{12ab u0 com.tencent.mm/.ui.LauncherUI t45}\n"
    )
    assert parse_foreground_component(dumpsys_activity) == ("com.tencent.mm", ".ui.LauncherUI")

    dumpsys_window = (
        "  mCurrentFocus=Window{abcd u0 com.example.demo/com.example.demo.MainActivity}\n"
    )
    assert parse_foreground_component(dumpsys_window) == (
        "com.example.demo",
        "com.example.demo.MainActivity",
    )

    assert parse_pids_output("1234 5678\n") == [1234, 5678]


def test_adb_executable_resolution(monkeypatch):
    exe = resolve_adb_executable()
    assert exe.lower().endswith("adb.exe") or exe == "adb"
    mgr = AdbManager(exe)
    # Mock _run to verify list_devices flags empty stdout (e.g., corrupted/hijacked adb.exe)
    monkeypatch.setattr(mgr, "_run", lambda args, timeout=5.0: (0, "", ""))
    devices, err = mgr.list_devices()
    assert devices == []
    assert "空输出" in err

    monkeypatch.setattr(mgr, "_run", lambda args, timeout=5.0: (0, "List of devices attached\n", ""))
    devices, err = mgr.list_devices()
    assert devices == []
    assert err == ""


def test_gui_window_and_layouts(qt_app, monkeypatch, tmp_path):
    import app.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "SETTINGS_FILE", tmp_path / "settings.json")

    win = MainWindow()
    assert win.workspace.current_layout == "1x1"
    assert len(win.workspace.all_sessions()) == 1
    assert win.minimumWidth() <= 600
    assert not hasattr(win, "_layout_btns")

    # Split horizontally 3 times to verify 3 horizontal panes stay compact inside screen width
    win.workspace.split_active("h", "adb")
    qt_app.processEvents()
    assert len(win.workspace._panes) == 2
    assert win.workspace.current_layout == "1x2"

    win.workspace.split_active("h", "serial")
    qt_app.processEvents()
    assert len(win.workspace._panes) == 3
    assert win.minimumSizeHint().width() <= 1150

    # Closing extra panes collapses cleanly back to 1x1
    while len(win.workspace._panes) > 1:
        win.workspace._panes[-1].close_tab(0)
        qt_app.processEvents()
    assert win.workspace.current_layout == "1x1"
    assert len(win.workspace._panes) == 1

    # Test adding a session and switching timestamp mode globally
    win.workspace.add_session_to_active("serial")
    for s in win.workspace.all_sessions():
        s.set_timestamp_mode("us")
        assert s.serial_worker.timestamp_mode == "us"
        assert s.adb_worker.timestamp_mode == "us"

    win.workspace.cleanup()
    win.close()


def test_dynamic_drag_drop_horizontal_and_vertical_splits(qt_app, monkeypatch, tmp_path):
    from PySide6.QtCore import QPoint
    import app.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "SETTINGS_FILE", tmp_path / "settings.json")

    win = MainWindow()
    win.resize(1000, 700)
    qt_app.processEvents()

    pane0 = win.workspace._panes[0]
    pane0.resize(1000, 700)

    # Single tab cannot split onto itself
    assert pane0._compute_drop_zone(QPoint(20, 350), pane0) == ""

    # Add a second tab to pane0, now edge zones & center work
    sess2 = pane0.add_session("adb")
    assert pane0._compute_drop_zone(QPoint(20, 350), pane0) == "left"
    assert pane0._compute_drop_zone(QPoint(980, 350), pane0) == "right"
    assert pane0._compute_drop_zone(QPoint(500, 20), pane0) == "top"
    assert pane0._compute_drop_zone(QPoint(500, 680), pane0) == "bottom"
    assert pane0._compute_drop_zone(QPoint(500, 350), pane0) == "center"

    # Drop sess2 onto right -> horizontal split (2 panes)
    win.workspace._on_drop_action(pane0, sess2, pane0, "right")
    qt_app.processEvents()
    assert len(win.workspace._panes) == 2
    assert win.workspace.current_layout == "1x2"

    # Split pane1 vertically (top/bottom) via drag-drop on bottom
    pane1 = win.workspace._panes[1]
    sess3 = pane1.add_session("serial")
    win.workspace._on_drop_action(pane1, sess3, pane1, "bottom")
    qt_app.processEvents()
    assert len(win.workspace._panes) == 3
    assert win.workspace.current_layout == "custom"

    # Merge sess3 back into pane0 -> pane2 empties and collapses cleanly back to 1x2
    pane2 = win.workspace._panes[2]
    win.workspace._on_drop_action(pane2, sess3, pane0, "merge")
    qt_app.processEvents()
    assert len(win.workspace._panes) == 2
    assert win.workspace.current_layout == "1x2"
    assert pane0.tabs.count() == 2

    win.workspace.cleanup()
    win.close()


def test_serial_worker_loopback_ascii_and_hex(qt_app, monkeypatch):
    import serial as pyserial
    from app.serial_worker import SerialConfig, SerialWorker

    # Redirect serial.Serial to pyserial's built-in loopback protocol
    orig_serial = pyserial.Serial

    def fake_serial(*args, **kwargs):
        kwargs["port"] = "loop://"
        return pyserial.serial_for_url("loop://", baudrate=kwargs.get("baudrate", 115200), timeout=0.05)

    monkeypatch.setattr(pyserial, "Serial", fake_serial)

    worker = SerialWorker()
    worker.timestamp_mode = "us"
    received = []
    worker.line_received.connect(lambda line, hint: received.append((line, hint)))

    worker.connect_port(SerialConfig(port="COM99", baudrate=921600))
    assert worker.is_connected

    # ASCII send & loopback receive
    assert worker.send_data("hello_serial", is_hex=False, line_ending="\n")
    for _ in range(30):
        qt_app.processEvents()
        if any("hello_serial" in ln and hint != "TX" for ln, hint in received):
            break
        import time
        time.sleep(0.02)

    assert any("hello_serial" in ln and hint != "TX" for ln, hint in received)

    # HEX display & HEX send
    received.clear()
    worker.hex_display = True
    assert worker.send_data("AA 55 01", is_hex=True, line_ending="")
    for _ in range(30):
        qt_app.processEvents()
        if any("AA 55 01" in ln and hint == "HEX" for ln, hint in received):
            break
        import time
        time.sleep(0.02)

    assert any("AA 55 01" in ln and hint == "HEX" for ln, hint in received)
    worker.disconnect_port()
    assert not worker.is_connected
    assert orig_serial is not None


def test_all_data_types_and_rerender(qt_app):
    from app.serial_worker import SerialConfig, SerialWorker
    from app.utils import (
        format_hexdump_lines,
        is_mostly_binary,
        sanitize_for_qt,
        score_baud_sample,
        smart_decode_bytes,
    )

    # 1. Text vs Binary detection across UTF-8, GBK, ANSI, NULs, binary frames
    utf8_bytes = "设备启动成功: 状态正常\r\n".encode("utf-8")
    gbk_bytes = "串口中文GBK测试正常\r\n".encode("gbk")
    bin_bytes = b"\x00\x00\xaa\x55\x01\xff\x10"
    assert not is_mostly_binary(utf8_bytes)
    assert not is_mostly_binary(gbk_bytes)
    assert is_mostly_binary(bin_bytes)

    assert "设备启动成功" in smart_decode_bytes(utf8_bytes, "auto")
    assert "串口中文GBK测试正常" in smart_decode_bytes(gbk_bytes, "auto")
    assert "\\x00" in sanitize_for_qt("abc\x00def")

    # 2. HexDump formatting (8 bytes/line default so narrow panes don't wrap)
    dump = format_hexdump_lines(b"\x48\x65\x6c\x6c\x6f\x00\xaa", bytes_per_line=8)
    assert len(dump) == 1
    assert "48 65 6C 6C 6F 00 AA" in dump[0]
    assert "| Hello.." in dump[0]

    # 3. Auto-baud scorer prefers clean text over 0x00 noise
    assert score_baud_sample(b"[INFO] boot ok\r\n") > score_baud_sample(b"\x00" * 64)

    # 4. Default DTR/RTS are False so CH340/MCU boards don't reset on open
    cfg = SerialConfig(port="COM20", baudrate=115200)
    assert cfg.dtr is False
    assert cfg.rts is False

    # 5. Live re-rendering of mixed raw history
    w = SerialWorker()
    w.display_mode = "auto"
    w.encoding = "auto"
    w.timestamp_mode = "ms"
    w._emit_rx_packet(utf8_bytes, datetime(2026, 12, 15, 12, 0, 0, 1000))
    w._emit_rx_packet(bin_bytes, datetime(2026, 12, 15, 12, 0, 0, 2000))

    auto_lines = w.render_history_lines()
    assert any("设备启动成功" in ln for ln, _ in auto_lines)
    assert any("[HEX]" in ln and "AA 55 01 FF 10" in ln for ln, _ in auto_lines)

    w.display_mode = "hexdump"
    hd_lines = w.render_history_lines()
    assert any("00 00 AA 55 01 FF 10" in ln and "| ...U..." in ln for ln, _ in hd_lines)

    w.display_mode = "hex"
    hex_lines = w.render_history_lines()
    assert any("00 00 AA 55 01 FF 10" in ln for ln, _ in hex_lines)

    # 6. Regression test from screenshot: long (>64B) UTF-8 line & 1 glitch byte must stay UTF-8 text (no [HEX] chop, no GBK mojibake)
    long_utf8 = (
        b"(224252):cifd_in_power_up_host ===============T32"
        + "刷新".encode("utf-8")
        + b"7236 60s"
        + "休眠".encode("utf-8")
        + b"========================\r\n"
    )
    assert len(long_utf8) > 64
    assert not is_mostly_binary(long_utf8)
    decoded_long = smart_decode_bytes(long_utf8, "auto")
    assert "刷新7236 60s休眠" in decoded_long

    glitch_utf8 = bytes.fromhex(
        "68635F756172743A4928323235373532293A3639353120"
        "E594A4E98692E7AD89E5BE85E7BB93E69D9F2C20"
        "E7BDAEE59CA8E7BABF2C20"
        "E9878D85E58F91E6ADA3E5B8B80D0A"
    )
    assert not is_mostly_binary(glitch_utf8)
    decoded_glitch = smart_decode_bytes(glitch_utf8, "auto")
    assert "hc_uart:I(225752):6951 唤醒等待结束, 置在线" in decoded_glitch
    assert "紡" not in decoded_glitch


@pytest.fixture(scope="session")
def qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app
