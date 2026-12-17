from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List

APP_TITLE = "OmniTerm - 串口 & 手机日志多窗口调试工具"

if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_ROOT = PROJECT_ROOT

DEFAULT_LOG_DIR = PROJECT_ROOT / "logs"
SETTINGS_FILE = PROJECT_ROOT / "settings.json"

BAUD_RATES: List[int] = [
    1200,
    2400,
    4800,
    9600,
    19200,
    38400,
    57600,
    74880,
    115200,
    230400,
    460800,
    500000,
    576000,
    921600,
    1000000,
    1152000,
    1500000,
    2000000,
    3000000,
]

AUTO_BAUD_CANDIDATES: List[int] = [
    115200,
    921600,
    460800,
    230400,
    57600,
    38400,
    19200,
    9600,
    74880,
    1500000,
    2000000,
]

DATA_BITS = [8, 7, 6, 5]
PARITIES = [("None (N)", "N"), ("Even (E)", "E"), ("Odd (O)", "O"), ("Mark (M)", "M"), ("Space (S)", "S")]
STOP_BITS = [("1", 1.0), ("1.5", 1.5), ("2", 2.0)]
FLOW_CONTROLS = [("None", "none"), ("RTS/CTS", "rtscts"), ("XON/XOFF", "xonxoff")]

DISPLAY_MODES = [
    ("智能混合 (文本+HEX)", "auto"),
    ("纯文本 (Text)", "text"),
    ("HEX 十六进制", "hex"),
    ("HEX + ASCII 对照", "hexdump"),
]

ENCODINGS = [
    ("自动 (UTF-8/GBK)", "auto"),
    ("UTF-8", "utf-8"),
    ("GBK / GB2312", "gbk"),
    ("ASCII", "ascii"),
    ("Latin-1", "latin-1"),
]

TIMESTAMP_MODES = [
    ("关闭时间戳", "off"),
    ("毫秒 (ms)", "ms"),
    ("微秒 (μs)", "us"),
]

LINE_ENDINGS = [
    ("无", ""),
    ("\\r\\n", "\r\n"),
    ("\\n", "\n"),
    ("\\r", "\r"),
]

ADB_LOG_TYPES = [
    ("整机日志", "full"),
    ("当前页面 APP(前台)", "foreground"),
    ("指定包名 APP", "package"),
]

ADB_BUFFERS = [
    ("默认 (main+system+crash)", "main,system,crash"),
    ("全部 (all)", "all"),
    ("main", "main"),
    ("system", "system"),
    ("crash", "crash"),
    ("events", "events"),
    ("radio", "radio"),
]

ADB_LEVELS = ["V", "D", "I", "W", "E", "F"]


@dataclass
class QuickCommand:
    name: str
    payload: str
    is_hex: bool = False
    line_ending: str = "\r\n"


@dataclass
class AppSettings:
    adb_path: str = ""
    log_dir: str = str(DEFAULT_LOG_DIR)
    max_terminal_lines: int = 20000
    font_family: str = "Consolas"
    font_size: int = 10
    quick_commands: List[dict] = field(default_factory=lambda: [
        {"name": "AT测试", "payload": "AT", "is_hex": False, "line_ending": "\r\n"},
        {"name": "帮助/Help", "payload": "help", "is_hex": False, "line_ending": "\r\n"},
        {"name": "重启", "payload": "reboot", "is_hex": False, "line_ending": "\r\n"},
        {"name": "HEX心跳", "payload": "AA 55 01 00 0D 0A", "is_hex": True, "line_ending": ""},
    ])

    @classmethod
    def load(cls) -> "AppSettings":
        if SETTINGS_FILE.exists():
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
                filtered = {k: v for k, v in data.items() if k in valid_keys}
                return cls(**filtered)
            except Exception:
                pass
        return cls()

    def save(self) -> None:
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            SETTINGS_FILE.write_text(
                json.dumps(asdict(self), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


def resolve_adb_executable(configured_path: str | None = None) -> str:
    """
    Resolve adb.exe path in priority order:
    1. Explicitly configured path
    2. Bundled platform-tools next to app/executable
    3. System PATH (shutil.which('adb'))
    4. Common Windows Android SDK / Downloads locations
    """
    candidates: List[Path] = []
    if configured_path:
        candidates.append(Path(configured_path))

    # Bundled / local platform-tools (works in both source and PyInstaller builds)
    candidates.extend([
        PROJECT_ROOT / "platform-tools" / "adb.exe",
        BUNDLE_ROOT / "platform-tools" / "adb.exe",
        PROJECT_ROOT / "adb.exe",
        BUNDLE_ROOT / "adb.exe",
    ])

    for p in candidates:
        if p.is_file():
            return str(p)

    in_path = shutil.which("adb")
    if in_path:
        return in_path

    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    fallback_candidates = [
        local_app / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        home / "Downloads" / "platform-tools-latest-windows" / "platform-tools" / "adb.exe",
        home / "Downloads" / "platform-tools" / "adb.exe",
    ]
    for p in fallback_candidates:
        if p.is_file():
            return str(p)

    return "adb"
