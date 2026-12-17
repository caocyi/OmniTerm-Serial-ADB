# OmniTerm — 串口调试 & Android 手机日志多窗口工具

一个基于 Python + PySide6 + pyserial 开发的开源桌面调试工具，结合了 **Xshell 风格多窗格自由分屏**、**全数据类型串口收发（ASCII / UTF-8 / GBK / HEX / 二进制对照）** 与 **Android ADB 手机日志抓取（整机 / 当前前台 APP / 指定包名）**。

## 核心功能

### 1. 串口调试
- **串口与波特率**：自动枚举并刷新可用 `COM` 口（支持手动输入），波特率支持 `1200`–`3000000`（包含常用 `9600`–`921600` 及自定义输入）。
- **自动测速 & 引脚控制**：
  - 支持 `测速` 一键采样识别未知设备波特率。
  - 支持 `DTR` / `RTS` 电平独立开关（默认关闭，防止打开串口时误触发 CH340/MCU 复位或下载模式）。
  - 高级参数配置：数据位（5–8）、校验位（N/E/O/M/S）、停止位（1/1.5/2）、流控（None/RTS-CTS/XON-XOFF）、编码及发送回显。
- **兼容所有数据类型**：
  - **智能混合 (文本+HEX)**：自动识别文本与二进制帧，UTF-8/GBK 中文正常解码（容忍个别串口毛刺字节），纯二进制帧以紧凑 `[HEX]` 行输出。
  - **纯文本 (Text)** / **HEX 十六进制** / **HEX + ASCII 对照**，并支持切换模式/编码/时间戳时对当前缓存实时重绘。
- **发送与定时**：支持 ASCII / HEX 发送、换行符选择（`无`、`\r\n`、`\n`、`\r`）、历史命令（`↑`/`↓`）、快捷命令管理与毫秒级定时循环发送。

### 2. Android 手机日志抓取（集成 ADB）
- **设备管理**：自动刷新已连接 Android 设备（`adb devices -l`），支持冷启动守护进程超时保护与异常检测。
- **三种日志抓取模式**：
  - **整机日志**：支持缓冲区选择（`main,system,crash` / `all` / `main` / `system` / `crash` / `events` / `radio`）与最低级别过滤（`V/D/I/W/E/F`）。
  - **当前页面 APP（自动识别前台）**：自动识别手机当前屏幕前台应用包名与 PID 并只抓取该应用日志，开启「自动跟随切换」后切页或重启应用自动重连跟踪。
  - **指定包名 APP**：支持一键读取已安装第三方 APP 列表或手动输入包名抓取。
- **辅助功能**：关键字/Tag 实时过滤、一键清手机缓存（`adb logcat -c`）、终端内直接执行 `adb shell` 命令。

### 3. 高精度时间戳、日志录制与自由多窗口分屏
- **高精度本地时间戳**：支持 `关闭`、`毫秒 (ms)`、`微秒 (μs)`，可单窗格或全局一键切换。
- **多窗口自由分屏**：
  - 拖动任意标签页到窗口左/右/上/下边缘或中央，自由选择 **横屏分屏（左右）**、**竖屏分屏（上下）** 或 **合并标签页**。
  - 支持任意多层嵌套拆分；关闭空窗格时自动回收并适配窗口，不中断其他窗口连接。
- **日志记录与导出**：支持一键 `● 开始录制` 实时落盘保存 `.log` 文件、`导出日志` 另存缓冲区、`Ctrl+F` 终端内容查找与日志级别着色。

---

## 目录结构

```text
OmniTerm/
├── app/
│   ├── __init__.py
│   ├── config.py           # 全局配置、波特率、ADB 路径自动解析
│   ├── utils.py            # 时间戳、HEX/HexDump、UTF-8/GBK 解码、LogRecorder
│   ├── serial_worker.py    # 串口收发线程、自动测速、DTR/RTS 控制
│   ├── adb_worker.py       # ADB 设备管理、前台 APP 识别、logcat 抓取线程
│   └── widgets/
│       ├── flow_layout.py  # 自适应换行工具栏布局
│       ├── terminal_view.py# 高性能暗色终端视图与 Ctrl+F 查找
│       ├── session_pane.py # 单会话面板（支持串口 / ADB 双模式）
│       ├── workspace.py    # 递归动态分屏与标签拖拽工作区
│       └── main_window.py  # 主窗口、快捷命令管理、路径设置
├── tests/
│   └── test_core.py        # 单元测试与 GUI 回归测试
├── main.py                 # 程序入口
├── run.bat                 # Windows 一键启动脚本
├── build_release.ps1       # 一键打包脚本（生成独立 exe 包与开源源码包）
├── requirements.txt
└── LICENSE
```

---

## 快速开始

### 方式一：直接运行免安装版（Windows）
1. 解压 `OmniTerm-v1.0.0-win64-full.zip`（已内置 `adb.exe` 与运行库）。
2. 双击 `OmniTerm.exe` 即可同时使用串口调试与 Android 手机日志抓取。

### 方式二：从源码运行
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```
> 若使用源码运行手机日志功能，请确保系统 `PATH` 中有 `adb`，或将 Android SDK `platform-tools` 目录放到项目根目录 `platform-tools/` 下，或在界面右上角 `ADB/路径设置` 中指定 `adb.exe` 路径。

---

## 自行打包发布包（Windows）
```powershell
pip install pyinstaller
powershell -ExecutionPolicy Bypass -File .\build_release.ps1
```
打包完成后会在 `release/` 目录生成：
- `OmniTerm-v1.0.0-win64-full.zip`：包含 `OmniTerm.exe` 及 `platform-tools/` 的完整可执行包。
- `OmniTerm-v1.0.0-source.zip`：干净的开源源码压缩包（不含本地日志、个人配置与 `.venv`）。

## 运行测试
```powershell
pytest tests/test_core.py -v
```

## 开源协议
本项目基于 [MIT License](LICENSE) 开源。
