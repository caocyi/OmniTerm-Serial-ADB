from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Optional

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences for clean terminal display and log saving."""
    return ANSI_ESCAPE_RE.sub("", text)


def sanitize_for_qt(text: str) -> str:
    """Ensure NUL and disruptive control chars never truncate or corrupt Qt text rendering."""
    if not text:
        return ""
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0:
            out.append("\\x00")
        elif code < 0x20 and ch not in ("\t", "\n", "\r"):
            out.append(f"\\x{code:02X}")
        elif code == 0x7F:
            out.append("\\x7F")
        else:
            out.append(ch)
    return "".join(out)


def _count_utf8_cjk(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def _looks_like_utf8(data: bytes) -> bool:
    """Return True if data contains valid multi-byte UTF-8 sequences and very few decode errors."""
    utf8_text = data.decode("utf-8", errors="replace")
    bad = utf8_text.count("\ufffd")
    if bad == 0:
        return True
    # Count valid 3-byte UTF-8 sequences (e.g. CJK E4..E9 80..BF 80..BF)
    cjk_hits = _count_utf8_cjk(utf8_text)
    if cjk_hits >= 2 and bad <= max(2, len(utf8_text) // 10):
        return True
    return False


def is_mostly_binary(data: bytes) -> bool:
    """
    Determine whether raw bytes represent binary/non-text data rather than readable text.
    Tolerates minor UART glitch bytes inside valid UTF-8/GB18030 text lines so text logs
    are not falsely dumped as HEX.
    """
    if not data:
        return False

    cleaned = data
    if b"\x1b" in data:
        try:
            cleaned = ANSI_ESCAPE_RE.sub("", data.decode("latin-1")).encode("latin-1")
        except Exception:
            cleaned = data

    n = max(1, len(cleaned))
    null_count = cleaned.count(0)
    if null_count >= 2 or (null_count / n) > 0.05:
        return True

    bad_ctrl = 0
    for b in cleaned:
        if b == 0:
            bad_ctrl += 1
        elif b < 0x20 and b not in (0x09, 0x0A, 0x0D):
            bad_ctrl += 1
        elif b == 0x7F:
            bad_ctrl += 1

    if bad_ctrl >= 3 or (bad_ctrl / n) > 0.10:
        return True

    # Try strict UTF-8 or GB18030 first
    for enc in ("utf-8", "gb18030"):
        try:
            cleaned.decode(enc, errors="strict")
            return False
        except UnicodeDecodeError:
            continue

    # Tolerate minor glitch/incomplete bytes in mostly-printable UTF-8 or GB18030 text
    utf8_text = cleaned.decode("utf-8", errors="replace")
    utf8_bad = utf8_text.count("\ufffd")
    if (utf8_bad / max(1, len(utf8_text))) <= 0.15 and (_count_utf8_cjk(utf8_text) >= 1 or utf8_bad <= 1):
        return False

    gb_text = cleaned.decode("gb18030", errors="replace")
    gb_bad = gb_text.count("\ufffd")
    if (gb_bad / max(1, len(gb_text))) <= 0.15 and _count_utf8_cjk(gb_text) >= 1:
        return False

    return True


def smart_decode_bytes(data: bytes, encoding: str = "auto") -> str:
    """
    Decode bytes into safe, displayable text.
    In 'auto' mode: prefers UTF-8 when valid or clearly UTF-8 CJK (even with minor glitch bytes),
    otherwise uses GB18030 (superset of GBK/GB2312), avoiding GBK mojibake on UTF-8 logs.
    """
    if not data:
        return ""
    if encoding == "auto":
        decoded = None
        try:
            decoded = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            if _looks_like_utf8(data):
                decoded = data.decode("utf-8", errors="replace")
            else:
                try:
                    decoded = data.decode("gb18030", errors="strict")
                except UnicodeDecodeError:
                    utf8_try = data.decode("utf-8", errors="replace")
                    gb_try = data.decode("gb18030", errors="replace")
                    decoded = utf8_try if utf8_try.count("\ufffd") <= gb_try.count("\ufffd") else gb_try
    else:
        target = "gb18030" if encoding.lower() in ("gbk", "gb2312") else encoding
        decoded = data.decode(target, errors="replace")

    return sanitize_for_qt(strip_ansi(decoded))


def format_hexdump_lines(data: bytes, bytes_per_line: int = 8) -> List[str]:
    """Format arbitrary bytes into compact aligned HEX + ASCII side-by-side lines."""
    lines: List[str] = []
    pad_width = bytes_per_line * 3 - 1
    for offset in range(0, len(data), bytes_per_line):
        chunk = data[offset : offset + bytes_per_line]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
        lines.append(f"{hex_part:<{pad_width}}  | {ascii_part}")
    return lines


def format_hex_lines(data: bytes, bytes_per_line: int = 16) -> List[str]:
    """Format bytes as uppercase space-separated hex, wrapped cleanly per line."""
    lines: List[str] = []
    for offset in range(0, len(data), bytes_per_line):
        chunk = data[offset : offset + bytes_per_line]
        lines.append(" ".join(f"{b:02X}" for b in chunk))
    return lines


def score_baud_sample(data: bytes) -> float:
    """
    Score a sample of serial bytes to rank candidate baud rates.
    Higher score indicates cleaner text framing / valid multi-byte characters.
    """
    if not data:
        return -1000.0
    n = len(data)
    printable = sum(1 for b in data if 0x20 <= b <= 0x7E or b in (0x09, 0x0A, 0x0D))
    nulls = data.count(0)
    ffs = data.count(0xFF)
    newlines = data.count(0x0A)

    score = (printable / n) * 100.0
    score += min(newlines, 10) * 3.0
    score -= (nulls / n) * 120.0
    score -= (ffs / n) * 80.0

    for enc in ("utf-8", "gb18030"):
        try:
            data.decode(enc, errors="strict")
            score += 25.0
            break
        except UnicodeDecodeError:
            pass
    return score


def format_timestamp(mode: str, dt: Optional[datetime] = None) -> str:
    """
    Format a local timestamp string.
    mode: 'off' | 'ms' | 'us'
    """
    if mode == "off" or not mode:
        return ""
    now = dt or datetime.now()
    if mode == "ms":
        return f"[{now.strftime('%Y-%m-%d %H:%M:%S')}.{now.microsecond // 1000:03d}] "
    if mode == "us":
        return f"[{now.strftime('%Y-%m-%d %H:%M:%S')}.{now.microsecond:06d}] "
    return ""


def parse_hex_string(hex_text: str) -> bytes:
    """
    Parse a user-supplied hex string (e.g., 'AA 55 01', '0xAA,0x55', 'AA5501') into bytes.
    Raises ValueError on invalid characters or odd nibble count.
    """
    cleaned = hex_text.strip()
    if not cleaned:
        raise ValueError("HEX 内容为空")
    tokens = re.split(r"[\s,;]+", cleaned)
    normalized_parts = []
    for tok in tokens:
        if not tok:
            continue
        if tok.lower().startswith("0x"):
            tok = tok[2:]
        if not tok:
            raise ValueError("无效的 0x 前缀")
        if not re.fullmatch(r"[0-9a-fA-F]+", tok):
            raise ValueError(f"包含非法的十六进制字符: {tok}")
        if len(tok) % 2 != 0:
            raise ValueError(f"十六进制字节长度必须为偶数: {tok}")
        normalized_parts.append(tok)
    joined = "".join(normalized_parts)
    if not joined:
        raise ValueError("HEX 内容为空")
    return bytes.fromhex(joined)


def format_bytes_as_hex(data: bytes) -> str:
    """Format bytes as uppercase space-separated hex string."""
    return " ".join(f"{b:02X}" for b in data)


def sanitize_filename(name: str) -> str:
    """Make a string safe as part of a Windows filename."""
    return re.sub(r'[<>:"/\\|?*\s]+', "_", name).strip("_") or "session"


class LogRecorder:
    """Thread-safe real-time log file recorder with automatic flushing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._file = None
        self._path: Optional[Path] = None
        self._bytes_written: int = 0
        self._lines_written: int = 0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._file is not None

    @property
    def file_path(self) -> Optional[Path]:
        with self._lock:
            return self._path

    @property
    def stats(self) -> tuple[int, int]:
        with self._lock:
            return self._lines_written, self._bytes_written

    def start(self, log_dir: str | Path, prefix: str) -> Path:
        with self._lock:
            self._close_locked()
            directory = Path(log_dir)
            directory.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            safe_prefix = sanitize_filename(prefix)
            target = directory / f"{safe_prefix}_{ts}.log"
            self._file = open(target, "a", encoding="utf-8", buffering=1)
            self._path = target
            self._bytes_written = 0
            self._lines_written = 0
            return target

    def write_line(self, line: str) -> None:
        with self._lock:
            if self._file is None:
                return
            text = line if line.endswith("\n") else line + "\n"
            self._file.write(text)
            self._file.flush()
            self._bytes_written += len(text.encode("utf-8", errors="replace"))
            self._lines_written += 1

    def stop(self) -> Optional[Path]:
        with self._lock:
            path = self._path
            self._close_locked()
            return path

    def _close_locked(self) -> None:
        if self._file is not None:
            try:
                self._file.flush()
                os.fsync(self._file.fileno())
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None
