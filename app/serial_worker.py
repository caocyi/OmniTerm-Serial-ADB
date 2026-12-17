from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Deque, List, Optional, Tuple

import serial
import serial.tools.list_ports
from PySide6.QtCore import QObject, Signal

from .config import AUTO_BAUD_CANDIDATES
from .utils import (
    format_bytes_as_hex,
    format_hex_lines,
    format_hexdump_lines,
    format_timestamp,
    is_mostly_binary,
    parse_hex_string,
    score_baud_sample,
    smart_decode_bytes,
)


@dataclass
class SerialPortInfo:
    device: str
    description: str
    hwid: str

    @property
    def display_name(self) -> str:
        if self.description and self.description != "n/a":
            return f"{self.device} - {self.description}"
        return self.device


def _com_sort_key(port: SerialPortInfo) -> tuple[int, str]:
    m = re.search(r"COM(\d+)", port.device, re.IGNORECASE)
    if m:
        return (int(m.group(1)), port.device)
    return (999999, port.device)


def list_serial_ports() -> List[SerialPortInfo]:
    ports = [
        SerialPortInfo(
            device=p.device,
            description=p.description or "",
            hwid=p.hwid or "",
        )
        for p in serial.tools.list_ports.comports()
    ]
    ports.sort(key=_com_sort_key)
    return ports


@dataclass
class SerialConfig:
    port: str
    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "N"
    stopbits: float = 1.0
    flow_control: str = "none"  # 'none' | 'rtscts' | 'xonxoff'
    dtr: bool = False
    rts: bool = False


_PARITY_MAP = {
    "N": serial.PARITY_NONE,
    "E": serial.PARITY_EVEN,
    "O": serial.PARITY_ODD,
    "M": serial.PARITY_MARK,
    "S": serial.PARITY_SPACE,
}

_STOP_MAP = {
    1.0: serial.STOPBITS_ONE,
    1.5: serial.STOPBITS_ONE_POINT_FIVE,
    2.0: serial.STOPBITS_TWO,
}


def format_packet_for_display(
    raw: bytes,
    arrival_dt: datetime,
    direction: str,
    display_mode: str,
    encoding: str,
    timestamp_mode: str,
) -> List[Tuple[str, str]]:
    """
    Convert a raw RX/TX byte frame into display lines [(line_text, level_hint), ...].
    Handles 'auto' (smart text + binary fallback), 'text', 'hex', and 'hexdump'.
    """
    ts = format_timestamp(timestamp_mode, arrival_dt)

    if direction == "TX":
        if display_mode in ("hex", "hexdump"):
            return [(f"{ts}[TX] {format_bytes_as_hex(raw)}", "TX")]
        if is_mostly_binary(raw):
            return [(f"{ts}[TX HEX] {format_bytes_as_hex(raw)}", "TX")]
        text = smart_decode_bytes(raw, encoding).rstrip("\r\n")
        return [(f"{ts}[TX] {text}", "TX")]

    if display_mode == "hex":
        return [(f"{ts}{ln}", "HEX") for ln in format_hex_lines(raw, bytes_per_line=16)]

    if display_mode == "hexdump":
        return [(f"{ts}{ln}", "HEX") for ln in format_hexdump_lines(raw, bytes_per_line=8)]

    if display_mode == "auto":
        if is_mostly_binary(raw):
            return [(f"{ts}[HEX] {ln}", "HEX") for ln in format_hex_lines(raw, bytes_per_line=16)]
        text = smart_decode_bytes(raw, encoding).rstrip("\r\n")
        return [(f"{ts}{text}", "")]

    # 'text' mode
    text = smart_decode_bytes(raw, encoding).rstrip("\r\n")
    return [(f"{ts}{text}", "")]


def detect_best_baudrate(
    cfg: SerialConfig,
    candidates: Optional[List[int]] = None,
    sample_seconds: float = 0.28,
) -> Tuple[Optional[int], str]:
    """
    Probe candidate baud rates on an unopened port and choose the baud rate
    producing the cleanest framing/text score.
    """
    probe_list = candidates or AUTO_BAUD_CANDIDATES
    best_baud: Optional[int] = None
    best_score = -9999.0
    total_bytes = 0

    for baud in probe_list:
        ser = None
        try:
            ser = serial.Serial()
            ser.port = cfg.port
            ser.baudrate = baud
            ser.bytesize = cfg.bytesize
            ser.parity = _PARITY_MAP.get(cfg.parity, serial.PARITY_NONE)
            ser.stopbits = _STOP_MAP.get(cfg.stopbits, serial.STOPBITS_ONE)
            ser.timeout = 0.03
            ser.rtscts = cfg.flow_control == "rtscts"
            ser.xonxoff = cfg.flow_control == "xonxoff"
            ser.dtr = cfg.dtr
            ser.rts = cfg.rts
            ser.open()

            ser.reset_input_buffer()
            deadline = time.monotonic() + sample_seconds
            buf = bytearray()
            while time.monotonic() < deadline and len(buf) < 2048:
                waiting = ser.in_waiting
                chunk = ser.read(waiting if waiting > 0 else 1)
                if chunk:
                    buf.extend(chunk)
            if buf:
                total_bytes += len(buf)
                sc = score_baud_sample(bytes(buf))
                if sc > best_score:
                    best_score = sc
                    best_baud = baud
                # Early exit when clearly clean text
                if sc >= 115.0 and len(buf) >= 24:
                    break
        except Exception as exc:
            return None, f"测速打开串口失败: {exc}"
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass

    if total_bytes == 0:
        return None, "采样期间串口无数据输入，请确认设备正在发送数据"
    return best_baud, f"最佳波特率: {best_baud} (得分 {best_score:.1f})"


class SerialWorker(QObject):
    """
    Thread-safe serial port worker supporting all data types:
    - Smart mixed (Auto Text + Binary HexDump)
    - Pure Text (Auto UTF-8/GBK/ASCII/Latin-1, NUL-safe)
    - HEX & HEX+ASCII HexDump
    - Live DTR/RTS control & raw buffer re-rendering
    """

    line_received = Signal(str, str)  # (formatted_line, level_hint)
    state_changed = Signal(bool, str)  # (connected, status_message)
    error_occurred = Signal(str)
    stats_updated = Signal(int, int)  # (rx_bytes, tx_bytes)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._ser: Optional[serial.Serial] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._write_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._rx_bytes = 0
        self._tx_bytes = 0

        # Store raw packets for instant re-render when display mode / encoding / timestamp changes
        self._raw_history: Deque[Tuple[datetime, str, bytes]] = deque(maxlen=4000)
        self._baud_hint_checked = False
        self._baud_probe_buf = bytearray()

        # Live-updatable display settings
        self.timestamp_mode: str = "ms"
        self.display_mode: str = "auto"  # 'auto' | 'text' | 'hex' | 'hexdump'
        self.encoding: str = "auto"      # 'auto' | 'utf-8' | 'gbk' | 'ascii' | 'latin-1'
        self.show_tx_echo: bool = True

    @property
    def hex_display(self) -> bool:
        return self.display_mode in ("hex", "hexdump")

    @hex_display.setter
    def hex_display(self, enabled: bool) -> None:
        self.display_mode = "hex" if enabled else "auto"

    @property
    def is_connected(self) -> bool:
        return self._ser is not None and self._ser.is_open

    def connect_port(self, cfg: SerialConfig) -> None:
        self.disconnect_port()
        try:
            # Open with port=None first so DTR/RTS are configured BEFORE opening hardware lines
            ser = serial.Serial(
                port=None,
                baudrate=cfg.baudrate,
                bytesize=cfg.bytesize,
                parity=_PARITY_MAP.get(cfg.parity, serial.PARITY_NONE),
                stopbits=_STOP_MAP.get(cfg.stopbits, serial.STOPBITS_ONE),
                timeout=0.04,
                write_timeout=2.0,
                rtscts=(cfg.flow_control == "rtscts"),
                xonxoff=(cfg.flow_control == "xonxoff"),
            )
            if not ser.is_open:
                ser.port = cfg.port
                try:
                    ser.dtr = cfg.dtr
                    ser.rts = cfg.rts
                except Exception:
                    pass
                ser.open()
            else:
                # Compatible with test mocks such as pyserial loop://
                try:
                    ser.dtr = cfg.dtr
                    ser.rts = cfg.rts
                except Exception:
                    pass
        except Exception as exc:
            self.error_occurred.emit(f"打开串口 {cfg.port} 失败: {exc}")
            self.state_changed.emit(False, f"打开失败: {cfg.port}")
            return

        self._ser = ser
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._baud_hint_checked = False
        self._baud_probe_buf.clear()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._read_loop,
            name=f"SerialRead-{cfg.port}",
            daemon=True,
        )
        self._thread.start()
        self.stats_updated.emit(0, 0)
        self.state_changed.emit(True, f"已连接 {cfg.port} @ {cfg.baudrate}")

    def disconnect_port(self) -> None:
        self._stop_event.set()
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._ser = None
        self.state_changed.emit(False, "未连接")

    def set_dtr(self, value: bool) -> None:
        if self._ser is not None and self._ser.is_open:
            try:
                self._ser.dtr = value
            except Exception as exc:
                self.error_occurred.emit(f"设置 DTR 失败: {exc}")

    def set_rts(self, value: bool) -> None:
        if self._ser is not None and self._ser.is_open:
            try:
                self._ser.rts = value
            except Exception as exc:
                self.error_occurred.emit(f"设置 RTS 失败: {exc}")

    def clear_history(self) -> None:
        with self._history_lock:
            self._raw_history.clear()

    def render_history_lines(self) -> List[Tuple[str, str]]:
        """Re-render buffered raw packets using current display_mode, encoding, and timestamp_mode."""
        with self._history_lock:
            snapshot = list(self._raw_history)
        out: List[Tuple[str, str]] = []
        for dt, direction, raw in snapshot:
            out.extend(
                format_packet_for_display(
                    raw=raw,
                    arrival_dt=dt,
                    direction=direction,
                    display_mode=self.display_mode,
                    encoding=self.encoding,
                    timestamp_mode=self.timestamp_mode,
                )
            )
        return out

    def send_data(self, text: str, is_hex: bool = False, line_ending: str = "") -> bool:
        if not self.is_connected or self._ser is None:
            self.error_occurred.emit("串口未连接，无法发送数据")
            return False

        try:
            if is_hex:
                payload = parse_hex_string(text)
                if line_ending:
                    payload += line_ending.encode("ascii", errors="ignore")
            else:
                enc = "utf-8" if self.encoding == "auto" else (
                    "gb18030" if self.encoding.lower() in ("gbk", "gb2312") else self.encoding
                )
                payload = (text + line_ending).encode(enc, errors="replace")
        except ValueError as exc:
            self.error_occurred.emit(f"HEX 格式错误: {exc}")
            return False

        try:
            with self._write_lock:
                written = self._ser.write(payload)
                self._ser.flush()
            self._tx_bytes += written if written is not None else len(payload)
            self.stats_updated.emit(self._rx_bytes, self._tx_bytes)
            if self.show_tx_echo:
                now_dt = datetime.now()
                with self._history_lock:
                    self._raw_history.append((now_dt, "TX", payload))
                for line, hint in format_packet_for_display(
                    raw=payload,
                    arrival_dt=now_dt,
                    direction="TX",
                    display_mode=self.display_mode,
                    encoding=self.encoding,
                    timestamp_mode=self.timestamp_mode,
                ):
                    self.line_received.emit(line, hint)
            return True
        except Exception as exc:
            self.error_occurred.emit(f"发送失败: {exc}")
            return False

    def _emit_rx_packet(self, raw_bytes: bytes, arrival_dt: datetime) -> None:
        if not raw_bytes:
            return
        if not self._baud_hint_checked:
            self._baud_probe_buf.extend(raw_bytes)
            if len(self._baud_probe_buf) >= 256:
                self._baud_hint_checked = True
                sample = bytes(self._baud_probe_buf[:512])
                self._baud_probe_buf.clear()
                noise = sum(1 for b in sample if b in (0x00, 0x80, 0xFF))
                if noise / len(sample) >= 0.85:
                    ts = format_timestamp(self.timestamp_mode, arrival_dt)
                    self.line_received.emit(
                        f"{ts}[提示] 检测到大量 00/80/FF 数据，若非预期二进制帧，可能是波特率不匹配；可断开后点「测速」或切换波特率。",
                        "W",
                    )
        with self._history_lock:
            self._raw_history.append((arrival_dt, "RX", raw_bytes))
        for line, hint in format_packet_for_display(
            raw=raw_bytes,
            arrival_dt=arrival_dt,
            direction="RX",
            display_mode=self.display_mode,
            encoding=self.encoding,
            timestamp_mode=self.timestamp_mode,
        ):
            self.line_received.emit(line, hint)

    def _read_loop(self) -> None:
        ser = self._ser
        if ser is None:
            return

        line_buf = bytearray()
        line_start_dt: Optional[datetime] = None
        pkt_buf = bytearray()
        pkt_start_dt: Optional[datetime] = None
        last_rx_monotonic = time.monotonic()

        try:
            while not self._stop_event.is_set() and ser.is_open:
                try:
                    waiting = ser.in_waiting
                    chunk = ser.read(waiting if waiting > 0 else 1)
                    if chunk and ser.in_waiting > 0:
                        chunk += ser.read(ser.in_waiting)
                except serial.SerialException as exc:
                    if not self._stop_event.is_set():
                        self.error_occurred.emit(f"串口读取异常: {exc}")
                    break
                except Exception as exc:
                    if not self._stop_event.is_set():
                        self.error_occurred.emit(f"读取异常: {exc}")
                    break

                now_dt = datetime.now()
                now_mono = time.monotonic()

                if chunk:
                    self._rx_bytes += len(chunk)
                    self.stats_updated.emit(self._rx_bytes, self._tx_bytes)
                    last_rx_monotonic = now_mono

                    mode = self.display_mode
                    if mode in ("hex", "hexdump"):
                        if line_buf:
                            self._emit_rx_packet(bytes(line_buf), line_start_dt or now_dt)
                            line_buf.clear()
                            line_start_dt = None
                        if pkt_start_dt is None:
                            pkt_start_dt = now_dt
                        pkt_buf.extend(chunk)
                        max_pkt = 64 if mode == "hexdump" else 128
                        if len(pkt_buf) >= max_pkt:
                            self._emit_rx_packet(bytes(pkt_buf), pkt_start_dt)
                            pkt_buf.clear()
                            pkt_start_dt = None
                        continue

                    if pkt_buf:
                        self._emit_rx_packet(bytes(pkt_buf), pkt_start_dt or now_dt)
                        pkt_buf.clear()
                        pkt_start_dt = None

                    # Text / Smart-Mixed framing
                    for b in chunk:
                        if line_start_dt is None:
                            line_start_dt = now_dt
                        line_buf.append(b)
                        if b == 0x0A:  # '\n'
                            self._emit_rx_packet(bytes(line_buf), line_start_dt)
                            line_buf.clear()
                            line_start_dt = None
                        elif mode == "auto" and len(line_buf) >= 64:
                            # Only early-flush when genuine NUL/control-byte binary stream is arriving (never chop normal text lines mid-UTF-8!)
                            if any(x == 0 or (x < 0x20 and x not in (0x09, 0x0A, 0x0D, 0x1B)) for x in line_buf):
                                if is_mostly_binary(bytes(line_buf)):
                                    self._emit_rx_packet(bytes(line_buf), line_start_dt)
                                    line_buf.clear()
                                    line_start_dt = None
                        elif len(line_buf) >= 4096:
                            self._emit_rx_packet(bytes(line_buf), line_start_dt)
                            line_buf.clear()
                            line_start_dt = None
                else:
                    if pkt_buf and (now_mono - last_rx_monotonic) >= 0.025:
                        self._emit_rx_packet(bytes(pkt_buf), pkt_start_dt or now_dt)
                        pkt_buf.clear()
                        pkt_start_dt = None
                    if line_buf and (now_mono - last_rx_monotonic) >= 0.04:
                        self._emit_rx_packet(bytes(line_buf), line_start_dt or now_dt)
                        line_buf.clear()
                        line_start_dt = None
        finally:
            if pkt_buf:
                self._emit_rx_packet(bytes(pkt_buf), pkt_start_dt or datetime.now())
            if line_buf:
                self._emit_rx_packet(bytes(line_buf), line_start_dt or datetime.now())
            if not self._stop_event.is_set():
                try:
                    if ser.is_open:
                        ser.close()
                except Exception:
                    pass
                self._ser = None
                self.state_changed.emit(False, "串口已断开")
