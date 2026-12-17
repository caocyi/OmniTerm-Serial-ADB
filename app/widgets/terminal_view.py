from __future__ import annotations

from collections import deque
from typing import Deque, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

# Color palette tuned for a crisp dark terminal (Xshell style)
LEVEL_COLORS = {
    "": QColor("#D8DEE9"),
    "V": QColor("#8F9BA8"),
    "D": QColor("#38BDF8"),
    "I": QColor("#4ADE80"),
    "W": QColor("#FBBF24"),
    "E": QColor("#F87171"),
    "F": QColor("#EF4444"),
    "A": QColor("#EF4444"),
    "TX": QColor("#60A5FA"),
    "HEX": QColor("#C084FC"),
    "SYS": QColor("#94A3B8"),
}


class TerminalView(QWidget):
    """High-throughput dark terminal widget with batched appends, coloring, and inline search."""

    export_requested = Signal()

    def __init__(self, max_lines: int = 20000, font_family: str = "Consolas", font_size: int = 10, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._pending: Deque[Tuple[str, str]] = deque()
        self._auto_scroll: bool = True
        self._paused: bool = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Inline find bar (hidden by default, toggled via Ctrl+F)
        self._find_bar = QWidget(self)
        self._find_bar.setObjectName("FindBar")
        self._find_bar.setVisible(False)
        find_layout = QHBoxLayout(self._find_bar)
        find_layout.setContentsMargins(6, 4, 6, 4)
        find_layout.setSpacing(4)

        self._find_input = QLineEdit(self._find_bar)
        self._find_input.setPlaceholderText("搜索日志内容 (Enter 查找下一个)...")
        self._find_input.returnPressed.connect(self.find_next)

        self._find_status = QLabel("", self._find_bar)
        self._find_status.setStyleSheet("color: #94A3B8; font-size: 11px;")

        btn_prev = QPushButton("上一个", self._find_bar)
        btn_prev.clicked.connect(self.find_prev)
        btn_next = QPushButton("下一个", self._find_bar)
        btn_next.clicked.connect(self.find_next)
        btn_close = QPushButton("×", self._find_bar)
        btn_close.setFixedWidth(24)
        btn_close.clicked.connect(self.hide_find_bar)

        find_layout.addWidget(QLabel("查找:", self._find_bar))
        find_layout.addWidget(self._find_input, 1)
        find_layout.addWidget(self._find_status)
        find_layout.addWidget(btn_prev)
        find_layout.addWidget(btn_next)
        find_layout.addWidget(btn_close)

        # Main terminal editor
        self._editor = QPlainTextEdit(self)
        self._editor.setReadOnly(True)
        self._editor.setMaximumBlockCount(max_lines)
        self._editor.setWordWrapMode(QTextOptionWrapMode())
        self._editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._editor.customContextMenuRequested.connect(self._show_context_menu)

        font = QFont(font_family, font_size)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self._editor.setFont(font)
        self._editor.setStyleSheet(
            """
            QPlainTextEdit {
                background-color: #07090C;
                color: #D8DEE9;
                border: none;
                selection-background-color: #264F78;
                selection-color: #FFFFFF;
                padding: 4px;
            }
            """
        )

        layout.addWidget(self._find_bar)
        layout.addWidget(self._editor, 1)

        # Formats cache
        self._formats = {}
        for key, color in LEVEL_COLORS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            self._formats[key] = fmt

        # 25ms UI batch flush timer keeps UI smooth under heavy serial/logcat burst
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(25)
        self._flush_timer.timeout.connect(self._flush_pending)
        self._flush_timer.start()

        find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find_shortcut.activated.connect(self.show_find_bar)

        esc_shortcut = QShortcut(QKeySequence("Escape"), self._find_bar)
        esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc_shortcut.activated.connect(self.hide_find_bar)

    def set_auto_scroll(self, enabled: bool) -> None:
        self._auto_scroll = enabled
        if enabled:
            self._scroll_to_bottom()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    def set_word_wrap(self, wrap: bool) -> None:
        self._editor.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if wrap else QPlainTextEdit.LineWrapMode.NoWrap
        )

    def append_line(self, text: str, level_hint: str = "") -> None:
        if self._paused:
            return
        if "\x00" in text:
            text = text.replace("\x00", "\\x00")
        if not level_hint:
            level_hint = self._infer_hint(text)
        self._pending.append((text, level_hint))

    def replace_lines(self, lines: list[tuple[str, str]]) -> None:
        """Replace terminal content immediately (used when switching display mode or encoding)."""
        self._pending.clear()
        self._editor.setUpdatesEnabled(False)
        try:
            self._editor.clear()
            cursor = self._editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            has_text = False
            for text, hint in lines:
                if "\x00" in text:
                    text = text.replace("\x00", "\\x00")
                if not hint:
                    hint = self._infer_hint(text)
                fmt = self._formats.get(hint, self._formats[""])
                if has_text:
                    cursor.insertText("\n" + text, fmt)
                else:
                    cursor.insertText(text, fmt)
                    has_text = True
        finally:
            self._editor.setUpdatesEnabled(True)
        if self._auto_scroll:
            self._scroll_to_bottom()

    def _infer_hint(self, text: str) -> str:
        low = text.lower()
        if "error" in low or "fatal" in low or "exception" in low or "[err" in low:
            return "E"
        if "warn" in low or "[wrn" in low:
            return "W"
        return ""

    def _flush_pending(self) -> None:
        if not self._pending:
            return
        batch = []
        # Cap per-tick flush to avoid UI stall on huge bursts
        for _ in range(min(len(self._pending), 400)):
            batch.append(self._pending.popleft())

        scrollbar = self._editor.verticalScrollBar()
        was_at_bottom = scrollbar.value() >= scrollbar.maximum() - 4

        self._editor.setUpdatesEnabled(False)
        try:
            cursor = self._editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            has_text = not self._editor.document().isEmpty()
            for text, hint in batch:
                fmt = self._formats.get(hint, self._formats[""])
                if has_text:
                    cursor.insertText("\n" + text, fmt)
                else:
                    cursor.insertText(text, fmt)
                    has_text = True
        finally:
            self._editor.setUpdatesEnabled(True)

        if self._auto_scroll or was_at_bottom:
            self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        sb = self._editor.verticalScrollBar()
        sb.setValue(sb.maximum())

    def clear_output(self) -> None:
        self._pending.clear()
        self._editor.clear()

    def get_all_text(self) -> str:
        self._flush_pending()
        return self._editor.toPlainText()

    def show_find_bar(self) -> None:
        self._find_bar.setVisible(True)
        self._find_input.setFocus()
        self._find_input.selectAll()

    def hide_find_bar(self) -> None:
        self._find_bar.setVisible(False)
        self._find_status.setText("")
        self._editor.setFocus()

    def find_next(self) -> None:
        query = self._find_input.text()
        if not query:
            return
        found = self._editor.find(query)
        if not found:
            # Wrap around from start
            cursor = self._editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            self._editor.setTextCursor(cursor)
            found = self._editor.find(query)
        self._find_status.setText("" if found else "未找到")

    def find_prev(self) -> None:
        query = self._find_input.text()
        if not query:
            return
        found = self._editor.find(query, QTextDocument.FindFlag.FindBackward)
        if not found:
            cursor = self._editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self._editor.setTextCursor(cursor)
            found = self._editor.find(query, QTextDocument.FindFlag.FindBackward)
        self._find_status.setText("" if found else "未找到")

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        act_copy = QAction("复制 (Ctrl+C)", self)
        act_copy.setEnabled(self._editor.textCursor().hasSelection())
        act_copy.triggered.connect(self._editor.copy)

        act_select_all = QAction("全选 (Ctrl+A)", self)
        act_select_all.triggered.connect(self._editor.selectAll)

        act_find = QAction("查找 (Ctrl+F)", self)
        act_find.triggered.connect(self.show_find_bar)

        act_wrap = QAction("自动换行", self)
        act_wrap.setCheckable(True)
        act_wrap.setChecked(self._editor.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth)
        act_wrap.toggled.connect(self.set_word_wrap)

        act_export = QAction("导出日志...", self)
        act_export.triggered.connect(self.export_requested.emit)

        act_clear = QAction("清空屏幕", self)
        act_clear.triggered.connect(self.clear_output)

        menu.addAction(act_copy)
        menu.addAction(act_select_all)
        menu.addSeparator()
        menu.addAction(act_find)
        menu.addAction(act_wrap)
        menu.addSeparator()
        menu.addAction(act_export)
        menu.addAction(act_clear)
        menu.exec(self._editor.mapToGlobal(pos))


def QTextOptionWrapMode():
    from PySide6.QtGui import QTextOption
    return QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
