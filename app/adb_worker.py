from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

from .config import resolve_adb_executable
from .utils import format_timestamp

# Prevent console window flash on Windows when calling adb.exe
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class AdbDevice:
    serial: str
    state: str
    model: str = ""
    product: str = ""

    @property
    def display_name(self) -> str:
        label = self.model or self.product or self.serial
        if label != self.serial:
            return f"{label} ({self.serial}) [{self.state}]"
        return f"{self.serial} [{self.state}]"


@dataclass
class ForegroundAppInfo:
    package: str
    activity: str = ""
    pids: List[int] = None

    def __post_init__(self) -> None:
        if self.pids is None:
            self.pids = []


def parse_adb_devices_output(output: str) -> List[AdbDevice]:
    devices: List[AdbDevice] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        model = ""
        product = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1]
            elif token.startswith("product:"):
                product = token.split(":", 1)[1]
        devices.append(AdbDevice(serial=serial, state=state, model=model, product=product))
    return devices


# Matches patterns across Android 8 - 16:
#   topResumedActivity=ActivityRecord{... u0 com.pkg/.MainActivity t12}
#   mResumedActivity: ActivityRecord{... u0 com.pkg/com.pkg.MainActivity t12}
#   ResumedActivity: ActivityRecord{... u0 com.pkg/.MainActivity t12}
#   mCurrentFocus=Window{... u0 com.pkg/com.pkg.MainActivity}
#   mFocusedApp=AppWindowToken{... token=Token{... ActivityRecord{... u0 com.pkg/.MainActivity}}}
_ACTIVITY_RECORD_RE = re.compile(
    r"(?:topResumedActivity|mResumedActivity|ResumedActivity|mCurrentFocus|mFocusedApp)"
    r"[^\n]*?\b([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/([a-zA-Z0-9_.$/]+)"
)


def parse_foreground_component(dumpsys_text: str) -> Optional[Tuple[str, str]]:
    """Extract (package, activity) from dumpsys activity/window output."""
    for line in dumpsys_text.splitlines():
        m = _ACTIVITY_RECORD_RE.search(line)
        if m:
            pkg, act = m.group(1), m.group(2)
            # Skip transient system UI overlays if another match exists later
            if pkg == "com.android.systemui" and "StatusBar" in act:
                continue
            return pkg, act
    return None


def parse_pids_output(output: str) -> List[int]:
    pids: List[int] = []
    for tok in output.strip().split():
        if tok.isdigit():
            pids.append(int(tok))
    return pids


class AdbManager:
    """Stateless wrapper around adb.exe CLI operations."""

    def __init__(self, adb_path: str | None = None) -> None:
        self.adb_path = resolve_adb_executable(adb_path)

    def set_adb_path(self, adb_path: str | None) -> None:
        self.adb_path = resolve_adb_executable(adb_path)

    def _run(self, args: List[str], timeout: float = 12.0) -> Tuple[int, str, str]:
        cmd = [self.adb_path, *args]
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            return proc.returncode, proc.stdout, proc.stderr
        except FileNotFoundError:
            return 127, "", f"未找到 adb.exe: {self.adb_path}"
        except subprocess.TimeoutExpired:
            return 124, "", f"ADB 命令超时: {' '.join(cmd)}"
        except Exception as exc:
            return 1, "", str(exc)

    def list_devices(self) -> Tuple[List[AdbDevice], str]:
        code, out, err = self._run(["devices", "-l"], timeout=15.0)
        if code != 0 and not out:
            return [], err.strip() or f"adb 返回错误 ({code})"
        if not out.strip():
            return [], err.strip() or f"adb.exe 返回空输出，可能已损坏或被篡改: {self.adb_path}"
        return parse_adb_devices_output(out), ""

    def get_foreground_app(self, serial: str) -> Optional[ForegroundAppInfo]:
        # Try dumpsys activity activities first (reliable on Android 8-16)
        for subcmd in (
            ["-s", serial, "shell", "dumpsys", "activity", "activities"],
            ["-s", serial, "shell", "dumpsys", "window", "windows"],
        ):
            code, out, _ = self._run(subcmd, timeout=5.0)
            if code == 0 and out:
                # Filter relevant lines to parse fast
                interesting = "\n".join(
                    ln
                    for ln in out.splitlines()
                    if any(
                        k in ln
                        for k in (
                            "topResumedActivity",
                            "mResumedActivity",
                            "ResumedActivity",
                            "mCurrentFocus",
                            "mFocusedApp",
                        )
                    )
                )
                parsed = parse_foreground_component(interesting)
                if parsed:
                    pkg, act = parsed
                    pids = self.get_pids_for_package(serial, pkg)
                    return ForegroundAppInfo(package=pkg, activity=act, pids=pids)
        return None

    def get_pids_for_package(self, serial: str, package: str) -> List[int]:
        if not package:
            return []
        code, out, _ = self._run(["-s", serial, "shell", "pidof", package], timeout=4.0)
        if code == 0 and out.strip():
            pids = parse_pids_output(out)
            if pids:
                return pids

        # Fallback for older Android or multi-process matching via ps -A / ps
        for ps_cmd in (["-s", serial, "shell", "ps", "-A"], ["-s", serial, "shell", "ps"]):
            code, out, _ = self._run(ps_cmd, timeout=5.0)
            if code == 0 and out:
                pids: List[int] = []
                for ln in out.splitlines():
                    parts = ln.split()
                    if len(parts) >= 2 and parts[-1].split(":")[0] == package:
                        if parts[1].isdigit():
                            pids.append(int(parts[1]))
                if pids:
                    return pids
        return []

    def list_packages(self, serial: str, third_party_only: bool = True) -> List[str]:
        args = ["-s", serial, "shell", "pm", "list", "packages"]
        if third_party_only:
            args.append("-3")
        code, out, _ = self._run(args, timeout=8.0)
        if code != 0:
            return []
        pkgs = []
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.startswith("package:"):
                pkgs.append(ln[len("package:"):].strip())
        pkgs.sort()
        return pkgs

    def clear_logcat(self, serial: str) -> Tuple[bool, str]:
        code, _, err = self._run(["-s", serial, "logcat", "-c"], timeout=5.0)
        if code == 0:
            return True, "已清空手机历史 Logcat 缓存"
        return False, err.strip() or f"清空失败 ({code})"

    def run_shell(self, serial: str, shell_cmd: str) -> Tuple[int, str, str]:
        return self._run(["-s", serial, "shell", shell_cmd], timeout=10.0)


@dataclass
class AdbLogConfig:
    serial: str
    mode: str = "full"  # 'full' | 'foreground' | 'package'
    package_name: str = ""
    follow_foreground: bool = True
    buffers: str = "main,system,crash"
    min_level: str = "V"
    tag_filter: str = ""
    clear_before_start: bool = False


class AdbLogWorker(QObject):
    """Streams Android logcat (full device or foreground/selected APP) with local ms/us timestamps."""

    line_received = Signal(str, str)  # (formatted_line, level_hint)
    state_changed = Signal(bool, str)  # (running, status_message)
    foreground_changed = Signal(str, list)  # (package, pids)
    error_occurred = Signal(str)
    stats_updated = Signal(int, int)  # (line_count, byte_count)

    def __init__(self, adb_manager: AdbManager, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.adb = adb_manager
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._line_count = 0
        self._byte_count = 0

        # Live-updatable settings
        self.timestamp_mode: str = "ms"
        self.keyword_filter: str = ""
        self.follow_foreground: bool = True

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start_capture(self, cfg: AdbLogConfig) -> None:
        self.stop_capture()
        if not cfg.serial:
            self.error_occurred.emit("请先选择一台已连接的 Android 设备")
            self.state_changed.emit(False, "未选择设备")
            return

        self.follow_foreground = cfg.follow_foreground
        self._line_count = 0
        self._byte_count = 0
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(cfg,),
            name=f"AdbLog-{cfg.serial}",
            daemon=True,
        )
        self._thread.start()

    def stop_capture(self) -> None:
        self._stop_event.set()
        self._terminate_proc()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.state_changed.emit(False, "已停止")

    def _terminate_proc(self) -> None:
        with self._proc_lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _build_logcat_cmd(self, cfg: AdbLogConfig, pids: List[int]) -> List[str]:
        cmd = [self.adb.adb_path, "-s", cfg.serial, "logcat", "-v", "threadtime"]
        if cfg.buffers:
            cmd.extend(["-b", cfg.buffers])
        for pid in pids:
            cmd.append(f"--pid={pid}")
        if cfg.tag_filter.strip():
            # e.g., user enters "MyTag AudioMgr" -> MyTag:V AudioMgr:V *:S
            tags = [t.strip() for t in re.split(r"[\s,;]+", cfg.tag_filter.strip()) if t.strip()]
            for tag in tags:
                if ":" in tag:
                    cmd.append(tag)
                else:
                    cmd.append(f"{tag}:{cfg.min_level}")
            cmd.append("*:S")
        else:
            cmd.append(f"*:{cfg.min_level}")
        return cmd

    def _detect_level_hint(self, line: str) -> str:
        # threadtime format: "12-15 12:00:35.123  1234  5678 E Tag     : message"
        m = re.match(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+([VDIWEFA])\s", line)
        if m:
            return m.group(1)
        return ""

    def _run_loop(self, cfg: AdbLogConfig) -> None:
        if cfg.clear_before_start:
            ok, msg = self.adb.clear_logcat(cfg.serial)
            if ok:
                self.line_received.emit(f"{format_timestamp(self.timestamp_mode)}[ADB] {msg}", "I")
            else:
                self.line_received.emit(f"{format_timestamp(self.timestamp_mode)}[ADB] {msg}", "W")

        active_pkg = cfg.package_name.strip()
        active_pids: List[int] = []

        if cfg.mode == "foreground":
            fg = self.adb.get_foreground_app(cfg.serial)
            if fg:
                active_pkg = fg.package
                active_pids = fg.pids
                self.foreground_changed.emit(active_pkg, active_pids)
                self.line_received.emit(
                    f"{format_timestamp(self.timestamp_mode)}[ADB] 识别到当前前台页面 APP: {active_pkg} "
                    f"({fg.activity}) | PID={active_pids or '等待启动'}",
                    "I",
                )
            else:
                self.line_received.emit(
                    f"{format_timestamp(self.timestamp_mode)}[ADB] 暂未识别到前台 APP，正在等待...",
                    "W",
                )
        elif cfg.mode == "package":
            if not active_pkg:
                self.error_occurred.emit("指定包名模式下请先输入或选择 APP 包名")
                self.state_changed.emit(False, "未指定包名")
                return
            active_pids = self.adb.get_pids_for_package(cfg.serial, active_pkg)
            self.foreground_changed.emit(active_pkg, active_pids)
            self.line_received.emit(
                f"{format_timestamp(self.timestamp_mode)}[ADB] 目标 APP: {active_pkg} | PID={active_pids or '未运行，等待启动'}",
                "I",
            )

        while not self._stop_event.is_set():
            # In app-specific modes, wait until at least one PID is found
            if cfg.mode in ("foreground", "package") and not active_pids:
                self.state_changed.emit(True, f"等待 APP 启动: {active_pkg or '前台应用'}...")
                time.sleep(1.0)
                if cfg.mode == "foreground":
                    fg = self.adb.get_foreground_app(cfg.serial)
                    if fg:
                        active_pkg = fg.package
                        active_pids = fg.pids
                        self.foreground_changed.emit(active_pkg, active_pids)
                else:
                    active_pids = self.adb.get_pids_for_package(cfg.serial, active_pkg)
                    if active_pids:
                        self.foreground_changed.emit(active_pkg, active_pids)
                continue

            cmd = self._build_logcat_cmd(cfg, active_pids if cfg.mode in ("foreground", "package") else [])
            if cfg.mode == "full":
                self.state_changed.emit(True, f"整机日志抓取中 ({cfg.serial})")
            else:
                self.state_changed.emit(True, f"抓取 {active_pkg} (PID:{','.join(map(str, active_pids))})")

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except Exception as exc:
                self.error_occurred.emit(f"启动 adb logcat 失败: {exc}")
                self.state_changed.emit(False, "启动失败")
                return

            with self._proc_lock:
                self._proc = proc

            restart_requested = threading.Event()
            monitor_thread: Optional[threading.Thread] = None

            if cfg.mode in ("foreground", "package"):
                def _watch_app() -> None:
                    nonlocal active_pkg, active_pids
                    while not self._stop_event.is_set() and not restart_requested.is_set() and proc.poll() is None:
                        time.sleep(1.5)
                        if self._stop_event.is_set() or proc.poll() is not None:
                            break
                        if cfg.mode == "foreground" and self.follow_foreground:
                            fg_now = self.adb.get_foreground_app(cfg.serial)
                            if fg_now and fg_now.pids and (
                                fg_now.package != active_pkg or set(fg_now.pids) != set(active_pids)
                            ):
                                active_pkg = fg_now.package
                                active_pids = fg_now.pids
                                self.foreground_changed.emit(active_pkg, active_pids)
                                self.line_received.emit(
                                    f"{format_timestamp(self.timestamp_mode)}[ADB] 切换跟踪前台 APP: {active_pkg} | PID={active_pids}",
                                    "I",
                                )
                                restart_requested.set()
                                self._terminate_proc()
                                break
                        else:
                            new_pids = self.adb.get_pids_for_package(cfg.serial, active_pkg)
                            if new_pids and set(new_pids) != set(active_pids):
                                active_pids = new_pids
                                self.foreground_changed.emit(active_pkg, active_pids)
                                self.line_received.emit(
                                    f"{format_timestamp(self.timestamp_mode)}[ADB] {active_pkg} PID 变更: {active_pids}",
                                    "I",
                                )
                                restart_requested.set()
                                self._terminate_proc()
                                break

                monitor_thread = threading.Thread(target=_watch_app, daemon=True)
                monitor_thread.start()

            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._stop_event.is_set():
                        break
                    line = raw_line.rstrip("\r\n")
                    if not line:
                        continue
                    kw = self.keyword_filter.strip().lower()
                    if kw and kw not in line.lower():
                        continue
                    hint = self._detect_level_hint(line)
                    ts = format_timestamp(self.timestamp_mode)
                    formatted = f"{ts}{line}"
                    self._line_count += 1
                    self._byte_count += len(formatted.encode("utf-8", errors="replace")) + 1
                    self.line_received.emit(formatted, hint)
                    if self._line_count % 20 == 0:
                        self.stats_updated.emit(self._line_count, self._byte_count)
            except Exception as exc:
                if not self._stop_event.is_set() and not restart_requested.is_set():
                    self.error_occurred.emit(f"读取 logcat 异常: {exc}")
            finally:
                self.stats_updated.emit(self._line_count, self._byte_count)
                if monitor_thread is not None and monitor_thread.is_alive():
                    restart_requested.set()
                err_out = ""
                if proc.stderr is not None and not restart_requested.is_set() and not self._stop_event.is_set():
                    try:
                        err_out = proc.stderr.read().strip()
                    except Exception:
                        pass
                self._terminate_proc()

            if self._stop_event.is_set():
                break

            if restart_requested.is_set():
                continue

            # If process exited unexpectedly (e.g., device disconnected or app closed)
            if err_out:
                self.error_occurred.emit(f"adb logcat 退出: {err_out}")
                break
            if cfg.mode in ("foreground", "package"):
                # App probably died; wait and re-acquire PID
                active_pids = self.adb.get_pids_for_package(cfg.serial, active_pkg)
                time.sleep(1.0)
                continue
            break

        if not self._stop_event.is_set():
            self.state_changed.emit(False, "已断开")
