from __future__ import annotations

import uuid
from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QSplitter,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..adb_worker import AdbManager
from ..config import AppSettings
from .session_pane import SessionWidget

TAB_DRAG_MIME = "application/x-omniterm-tab"
# Ephemeral in-process registry mapping drag UUID -> (source_pane, session_widget)
_ACTIVE_DRAGS: Dict[str, tuple["PaneContainer", SessionWidget]] = {}


class DropZoneOverlay(QWidget):
    """Translucent overlay showing horizontal/vertical split or tab-merge preview during drag."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._zone: str = ""  # 'left' | 'right' | 'top' | 'bottom' | 'center' | ''
        self.hide()

    def set_zone(self, zone: str) -> None:
        if zone == self._zone:
            return
        self._zone = zone
        if zone:
            if self.parentWidget():
                self.setGeometry(self.parentWidget().rect())
            self.raise_()
            self.show()
            self.update()
        else:
            self.hide()

    def paintEvent(self, event) -> None:
        if not self._zone:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        if self._zone == "left":
            rect = QRect(2, 2, max(10, w // 2 - 4), max(10, h - 4))
            label = "横屏分屏 · 左侧"
        elif self._zone == "right":
            rect = QRect(w // 2 + 2, 2, max(10, w - w // 2 - 4), max(10, h - 4))
            label = "横屏分屏 · 右侧"
        elif self._zone == "top":
            rect = QRect(2, 2, max(10, w - 4), max(10, h // 2 - 4))
            label = "竖屏分屏 · 上方"
        elif self._zone == "bottom":
            rect = QRect(2, h // 2 + 2, max(10, w - 4), max(10, h - h // 2 - 4))
            label = "竖屏分屏 · 下方"
        else:  # center
            rect = QRect(8, 8, max(10, w - 16), max(10, h - 16))
            label = "松开后选择：横屏 / 竖屏 / 合并标签"

        painter.fillRect(rect, QColor(45, 140, 255, 65))
        pen = QPen(QColor("#38BDF8"), 2)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 6, 6)

        painter.setPen(QColor("#F8FAFC"))
        font = painter.font()
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)


class DraggableTabBar(QTabBar):
    """TabBar that supports internal reorder AND dragging tabs out to split/merge panes."""

    def __init__(self, pane: "PaneContainer", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._pane = pane
        self._press_pos: Optional[QPoint] = None
        self._press_index: int = -1
        self._dragging_out = False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            self._press_index = self.tabAt(self._press_pos)
            self._dragging_out = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._press_pos is not None
            and self._press_index >= 0
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and not self._dragging_out
        ):
            pos = event.position().toPoint()
            dist = (pos - self._press_pos).manhattanLength()
            outside_bar = not self.rect().adjusted(-12, -8, 12, 10).contains(pos)
            if outside_bar and dist >= QApplication.startDragDistance():
                session = self._pane.tabs.widget(self._press_index)
                if isinstance(session, SessionWidget):
                    self._dragging_out = True
                    # Cleanly release QTabBar internal move state before launching QDrag
                    release_ev = QMouseEvent(
                        QEvent.Type.MouseButtonRelease,
                        event.position(),
                        event.globalPosition(),
                        Qt.MouseButton.LeftButton,
                        Qt.MouseButton.NoButton,
                        event.modifiers(),
                    )
                    super().mouseReleaseEvent(release_ev)
                    self._start_tab_drag(session)
                    self._press_pos = None
                    self._press_index = -1
                    self._dragging_out = False
                    return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._press_pos = None
        self._press_index = -1
        self._dragging_out = False
        super().mouseReleaseEvent(event)

    def _start_tab_drag(self, session: SessionWidget) -> None:
        token = uuid.uuid4().hex
        _ACTIVE_DRAGS[token] = (self._pane, session)
        try:
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(TAB_DRAG_MIME, token.encode("ascii"))
            drag.setMimeData(mime)
            pixmap = session.grab().scaledToWidth(
                min(260, max(160, session.width() // 2)),
                Qt.TransformationMode.SmoothTransformation,
            )
            drag.setPixmap(pixmap)
            drag.setHotSpot(QPoint(pixmap.width() // 2, 16))
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            _ACTIVE_DRAGS.pop(token, None)


class PaneContainer(QWidget):
    """A single Xshell-style tabbed pane hosting SessionWidgets with drag-drop split support."""

    focused = Signal(object)
    split_new_requested = Signal(object, str)  # (self, orientation: 'h' | 'v')
    drop_action_requested = Signal(object, object, object, str)  # (source_pane, session, target_pane, zone)
    pane_empty = Signal(object)

    def __init__(
        self,
        settings: AppSettings,
        adb_manager: AdbManager,
        pane_index: int = 1,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.adb_manager = adb_manager
        self.pane_index = pane_index
        self._is_active = False
        self._session_slots: Dict[int, tuple] = {}

        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        self.tabs = QTabWidget(self)
        self._tab_bar = DraggableTabBar(self, self.tabs)
        self.tabs.setTabBar(self._tab_bar)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(lambda _: self.focused.emit(self))

        # Corner buttons on tab bar: + (new tab), 横屏分屏, 竖屏分屏
        corner = QWidget(self.tabs)
        c_lay = QHBoxLayout(corner)
        c_lay.setContentsMargins(2, 2, 4, 2)
        c_lay.setSpacing(3)

        btn_add = QPushButton("+", corner)
        btn_add.setFixedSize(24, 22)
        btn_add.setStyleSheet("padding: 0px; font-weight: bold; font-size: 14px;")
        btn_add.setToolTip("在此窗格新增标签页 (串口 / 手机日志)")
        btn_add.clicked.connect(self._show_add_menu)

        btn_split_h = QPushButton("左右", corner)
        btn_split_h.setFixedHeight(22)
        btn_split_h.setStyleSheet("padding: 1px 6px; font-size: 11px;")
        btn_split_h.setToolTip("横屏分屏：在右侧新建一个并排窗格")
        btn_split_h.clicked.connect(lambda: self.split_new_requested.emit(self, "h"))

        btn_split_v = QPushButton("上下", corner)
        btn_split_v.setFixedHeight(22)
        btn_split_v.setStyleSheet("padding: 1px 6px; font-size: 11px;")
        btn_split_v.setToolTip("竖屏分屏：在下方新建一个叠放窗格")
        btn_split_v.clicked.connect(lambda: self.split_new_requested.emit(self, "v"))

        c_lay.addWidget(btn_add)
        c_lay.addWidget(btn_split_h)
        c_lay.addWidget(btn_split_v)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        self._btn_add = btn_add

        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._show_tab_context_menu)

        layout.addWidget(self.tabs, 1)

        self._overlay = DropZoneOverlay(self)
        self._apply_active_style(False)

    def set_active(self, active: bool) -> None:
        if self._is_active != active:
            self._is_active = active
            self._apply_active_style(active)

    def _apply_active_style(self, active: bool) -> None:
        border_color = "#2D8CFF" if active else "#262B36"
        self.setStyleSheet(
            f"""
            PaneContainer {{
                border: 1px solid {border_color};
                background-color: #161920;
            }}
            """
        )

    def add_session(self, mode: str = "serial", focus: bool = True) -> SessionWidget:
        session = SessionWidget(self.settings, self.adb_manager, initial_mode=mode, parent=self)
        return self.attach_session(session, focus=focus)

    def attach_session(self, session: SessionWidget, focus: bool = True) -> SessionWidget:
        idx = self.tabs.addTab(session, f"{self.tabs.count() + 1} {session.suggested_title()}")

        def on_title(_t: str, s: SessionWidget = session) -> None:
            self._refresh_tab_title(s)

        def on_status(_c: bool, s: SessionWidget = session) -> None:
            self._refresh_tab_title(s)

        session.title_changed.connect(on_title)
        session.status_changed.connect(on_status)
        self._session_slots[id(session)] = (on_title, on_status)

        if focus:
            self.tabs.setCurrentIndex(idx)
        self._refresh_all_tab_titles()
        self.focused.emit(self)
        return session

    def detach_session(self, session: SessionWidget) -> bool:
        idx = self.tabs.indexOf(session)
        if idx < 0:
            return False
        self.tabs.removeTab(idx)
        self._disconnect_session(session)
        self._refresh_all_tab_titles()
        return True

    def _disconnect_session(self, session: SessionWidget) -> None:
        slots = self._session_slots.pop(id(session), None)
        if slots is not None:
            on_title, on_status = slots
            try:
                session.title_changed.disconnect(on_title)
            except Exception:
                pass
            try:
                session.status_changed.disconnect(on_status)
            except Exception:
                pass

    def detach_all_sessions(self) -> List[SessionWidget]:
        sessions: List[SessionWidget] = []
        while self.tabs.count() > 0:
            w = self.tabs.widget(0)
            self.tabs.removeTab(0)
            if isinstance(w, SessionWidget):
                self._disconnect_session(w)
                sessions.append(w)
        return sessions

    def _refresh_tab_title(self, session: SessionWidget) -> None:
        idx = self.tabs.indexOf(session)
        if idx >= 0:
            self.tabs.setTabText(idx, f"{idx + 1} {session.suggested_title()}")

    def _refresh_all_tab_titles(self) -> None:
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SessionWidget):
                self.tabs.setTabText(i, f"{i + 1} {w.suggested_title()}")

    def current_session(self) -> Optional[SessionWidget]:
        w = self.tabs.currentWidget()
        return w if isinstance(w, SessionWidget) else None

    def all_sessions(self) -> List[SessionWidget]:
        out: List[SessionWidget] = []
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, SessionWidget):
                out.append(w)
        return out

    def close_tab(self, index: int) -> None:
        w = self.tabs.widget(index)
        self.tabs.removeTab(index)
        if isinstance(w, SessionWidget):
            self._disconnect_session(w)
            w.cleanup()
            w.deleteLater()
        self._refresh_all_tab_titles()
        if self.tabs.count() == 0:
            self.pane_empty.emit(self)

    # --- Drag & Drop Split Zones ---

    def _compute_drop_zone(self, pos: QPoint, source_pane: "PaneContainer") -> str:
        # Cannot split a single-tab pane onto itself
        if source_pane is self and self.tabs.count() <= 1:
            return ""
        w = max(1, self.width())
        h = max(1, self.height())
        rx = pos.x() / w
        ry = pos.y() / h
        edge = 0.27
        # Pick the closest edge if inside edge band
        dists = []
        if rx < edge:
            dists.append((rx, "left"))
        if rx > 1.0 - edge:
            dists.append((1.0 - rx, "right"))
        if ry < edge:
            dists.append((ry, "top"))
        if ry > 1.0 - edge:
            dists.append((1.0 - ry, "bottom"))
        if dists:
            dists.sort(key=lambda item: item[0])
            return dists[0][1]
        return "center"

    def _extract_drag(self, event) -> Optional[tuple["PaneContainer", SessionWidget]]:
        mime = event.mimeData()
        if not mime.hasFormat(TAB_DRAG_MIME):
            return None
        token = bytes(mime.data(TAB_DRAG_MIME)).decode("ascii", errors="ignore")
        return _ACTIVE_DRAGS.get(token)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        info = self._extract_drag(event)
        if info is None:
            return
        source_pane, _ = info
        zone = self._compute_drop_zone(event.position().toPoint(), source_pane)
        if zone:
            self._overlay.set_zone(zone)
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        info = self._extract_drag(event)
        if info is None:
            return
        source_pane, _ = info
        zone = self._compute_drop_zone(event.position().toPoint(), source_pane)
        self._overlay.set_zone(zone)
        if zone:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._overlay.set_zone("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._overlay.set_zone("")
        info = self._extract_drag(event)
        if info is None:
            return
        source_pane, session = info
        pos = event.position().toPoint()
        zone = self._compute_drop_zone(pos, source_pane)
        if not zone:
            return
        event.acceptProposedAction()
        if zone == "center":
            global_pos = self.mapToGlobal(pos)
            QTimer.singleShot(
                0,
                lambda sp=source_pane, sess=session, gp=global_pos: self._ask_center_drop_choice(sp, sess, gp),
            )
        else:
            self.drop_action_requested.emit(source_pane, session, self, zone)

    def _ask_center_drop_choice(
        self, source_pane: "PaneContainer", session: SessionWidget, global_pos: QPoint
    ) -> None:
        menu = QMenu(self)
        act_h_right = menu.addAction("横屏分屏 · 左右并排 (放到右侧)")
        act_h_left = menu.addAction("横屏分屏 · 左右并排 (放到左侧)")
        act_v_bottom = menu.addAction("竖屏分屏 · 上下叠放 (放到下方)")
        act_v_top = menu.addAction("竖屏分屏 · 上下叠放 (放到上方)")
        act_merge = None
        if source_pane is not self:
            menu.addSeparator()
            act_merge = menu.addAction("合并到当前窗格标签页")
        chosen = menu.exec(global_pos)
        if chosen == act_h_right:
            self.drop_action_requested.emit(source_pane, session, self, "right")
        elif chosen == act_h_left:
            self.drop_action_requested.emit(source_pane, session, self, "left")
        elif chosen == act_v_bottom:
            self.drop_action_requested.emit(source_pane, session, self, "bottom")
        elif chosen == act_v_top:
            self.drop_action_requested.emit(source_pane, session, self, "top")
        elif act_merge and chosen == act_merge:
            self.drop_action_requested.emit(source_pane, session, self, "merge")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._overlay.isVisible():
            self._overlay.setGeometry(self.rect())

    def _show_add_menu(self) -> None:
        menu = QMenu(self)
        act_serial = menu.addAction("新建 串口终端 (Serial)")
        act_adb = menu.addAction("新建 手机日志 (ADB Logcat)")
        chosen = menu.exec(self._btn_add.mapToGlobal(self._btn_add.rect().bottomLeft()))
        if chosen == act_serial:
            self.add_session("serial")
        elif chosen == act_adb:
            self.add_session("adb")

    def _show_tab_context_menu(self, pos) -> None:
        idx = self.tabs.tabBar().tabAt(pos)
        menu = QMenu(self)
        act_new_serial = menu.addAction("新建 串口终端")
        act_new_adb = menu.addAction("新建 手机日志")
        menu.addSeparator()
        act_split_h = menu.addAction("横屏分屏 (右侧新建窗格)")
        act_split_v = menu.addAction("竖屏分屏 (下方新建窗格)")
        act_move_h = None
        act_move_v = None
        if idx >= 0 and self.tabs.count() > 1:
            sess = self.tabs.widget(idx)
            if isinstance(sess, SessionWidget):
                menu.addSeparator()
                act_move_h = menu.addAction("将此标签拆为横屏窗格 (左右)")
                act_move_v = menu.addAction("将此标签拆为竖屏窗格 (上下)")
        act_close = None
        if idx >= 0:
            menu.addSeparator()
            act_close = menu.addAction("关闭当前标签")
        chosen = menu.exec(self.tabs.tabBar().mapToGlobal(pos))
        if chosen == act_new_serial:
            self.add_session("serial")
        elif chosen == act_new_adb:
            self.add_session("adb")
        elif chosen == act_split_h:
            self.split_new_requested.emit(self, "h")
        elif chosen == act_split_v:
            self.split_new_requested.emit(self, "v")
        elif act_move_h and chosen == act_move_h:
            self.drop_action_requested.emit(self, self.tabs.widget(idx), self, "right")
        elif act_move_v and chosen == act_move_v:
            self.drop_action_requested.emit(self, self.tabs.widget(idx), self, "bottom")
        elif act_close and chosen == act_close:
            self.close_tab(idx)

    def mousePressEvent(self, event) -> None:
        self.focused.emit(self)
        super().mousePressEvent(event)

    def cleanup(self) -> None:
        for s in self.all_sessions():
            self._disconnect_session(s)
            s.cleanup()


class MultiPaneWorkspace(QWidget):
    """
    Dynamic recursive QSplitter workspace:
    - Starts with one window; drag any tab onto a pane edge (or center menu) to choose
      Horizontal (横屏) or Vertical (竖屏) split, or merge tabs.
    - Arbitrary nested splits; closing any pane cleanly removes only that pane and frees its space to neighbors.
    """

    layout_changed = Signal(str)

    def __init__(
        self,
        settings: AppSettings,
        adb_manager: AdbManager,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.adb_manager = adb_manager
        self._panes: List[PaneContainer] = []
        self._active_pane: Optional[PaneContainer] = None
        self._current_layout = "1x1"
        self._next_pane_id = 1

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(4, 4, 4, 4)
        self._root_layout.setSpacing(0)

        first_pane = self._create_pane()
        self._panes.append(first_pane)
        first_pane.add_session("serial", focus=True)
        self._root_widget: Optional[QWidget] = first_pane
        self._root_layout.addWidget(first_pane, 1)
        self._on_pane_focused(first_pane)

    @property
    def current_layout(self) -> str:
        return self._current_layout

    def active_pane(self) -> Optional[PaneContainer]:
        if self._active_pane in self._panes:
            return self._active_pane
        return self._panes[0] if self._panes else None

    def all_sessions(self) -> List[SessionWidget]:
        sessions: List[SessionWidget] = []
        for p in self._panes:
            sessions.extend(p.all_sessions())
        return sessions

    def _create_pane(self) -> PaneContainer:
        pane = PaneContainer(self.settings, self.adb_manager, pane_index=self._next_pane_id, parent=self)
        self._next_pane_id += 1
        pane.focused.connect(self._on_pane_focused)
        pane.split_new_requested.connect(self._on_split_new_requested)
        pane.drop_action_requested.connect(self._on_drop_action)
        pane.pane_empty.connect(self._on_pane_empty)
        return pane

    def _on_pane_focused(self, pane: PaneContainer) -> None:
        self._active_pane = pane
        for p in self._panes:
            p.set_active(p is pane)

    def _infer_layout_label(self) -> str:
        if len(self._panes) == 1:
            return "1x1"
        if len(self._panes) == 2 and isinstance(self._root_widget, QSplitter):
            return "1x2" if self._root_widget.orientation() == Qt.Orientation.Horizontal else "2x1"
        return "custom"

    def _replace_in_parent(self, old_widget: QWidget, new_widget: QWidget) -> None:
        if self._root_widget is old_widget:
            self._root_layout.removeWidget(old_widget)
            self._root_widget = new_widget
            self._root_layout.addWidget(new_widget, 1)
            return
        parent = old_widget.parentWidget()
        if isinstance(parent, QSplitter):
            idx = parent.indexOf(old_widget)
            sizes = parent.sizes()
            old_widget.setParent(None)
            parent.insertWidget(idx, new_widget)
            if len(sizes) == parent.count():
                parent.setSizes(sizes)

    def _split_pane_with_session(
        self, target_pane: PaneContainer, session: SessionWidget, zone: str
    ) -> PaneContainer:
        """Split target_pane in the chosen direction ('left'|'right'|'top'|'bottom') with session."""
        orientation = Qt.Orientation.Horizontal if zone in ("left", "right") else Qt.Orientation.Vertical
        put_before = zone in ("left", "top")

        new_pane = self._create_pane()
        self._panes.append(new_pane)
        new_pane.attach_session(session, focus=True)

        parent = target_pane.parentWidget()
        if isinstance(parent, QSplitter) and parent.orientation() == orientation:
            idx = parent.indexOf(target_pane)
            sizes = parent.sizes()
            old_sz = sizes[idx] if 0 <= idx < len(sizes) else 400
            insert_idx = idx if put_before else idx + 1
            parent.insertWidget(insert_idx, new_pane)
            half = max(120, old_sz // 2)
            new_sizes = list(sizes)
            if 0 <= idx < len(new_sizes):
                new_sizes[idx] = old_sz - half
            new_sizes.insert(insert_idx, half)
            parent.setSizes(new_sizes)
        else:
            sp = QSplitter(orientation, self)
            sp.setChildrenCollapsible(False)
            self._replace_in_parent(target_pane, sp)
            if put_before:
                sp.addWidget(new_pane)
                sp.addWidget(target_pane)
            else:
                sp.addWidget(target_pane)
                sp.addWidget(new_pane)
            total = sp.width() if orientation == Qt.Orientation.Horizontal else sp.height()
            half = max(150, total // 2)
            sp.setSizes([half, half])

        self._on_pane_focused(new_pane)
        self._current_layout = self._infer_layout_label()
        self.layout_changed.emit(self._current_layout)
        return new_pane

    def _remove_empty_pane(self, pane: PaneContainer) -> None:
        if pane not in self._panes:
            return
        if len(self._panes) <= 1:
            pane.add_session("serial")
            return

        self._panes.remove(pane)
        parent = pane.parentWidget()
        pane.hide()
        pane.setParent(None)
        pane.deleteLater()

        # Collapse redundant single-child QSplitter recursively
        while isinstance(parent, QSplitter) and parent.count() <= 1:
            if parent.count() == 1:
                survivor = parent.widget(0)
                grand = parent.parentWidget()
                if self._root_widget is parent:
                    self._root_layout.removeWidget(parent)
                    survivor.setParent(self)
                    self._root_widget = survivor
                    self._root_layout.addWidget(survivor, 1)
                    parent.deleteLater()
                    break
                elif isinstance(grand, QSplitter):
                    idx = grand.indexOf(parent)
                    sizes = grand.sizes()
                    survivor.setParent(None)
                    parent.setParent(None)
                    grand.insertWidget(idx, survivor)
                    if len(sizes) == grand.count():
                        grand.setSizes(sizes)
                    parent.deleteLater()
                    parent = grand
                    continue
            break

        if self._panes:
            self._on_pane_focused(self._panes[0])
        self._current_layout = self._infer_layout_label()
        self.layout_changed.emit(self._current_layout)

    def _on_pane_empty(self, pane: PaneContainer) -> None:
        self._remove_empty_pane(pane)

    def _on_split_new_requested(self, target_pane: PaneContainer, orientation: str) -> None:
        zone = "right" if orientation == "h" else "bottom"
        mode = "adb" if (target_pane.current_session() and target_pane.current_session()._mode == "serial") else "serial"
        new_session = SessionWidget(self.settings, self.adb_manager, initial_mode=mode, parent=self)
        self._split_pane_with_session(target_pane, new_session, zone)

    def _on_drop_action(
        self,
        source_pane: PaneContainer,
        session: SessionWidget,
        target_pane: PaneContainer,
        zone: str,
    ) -> None:
        if source_pane not in self._panes or target_pane not in self._panes:
            return
        if zone == "merge":
            if source_pane is target_pane:
                return
            if source_pane.detach_session(session):
                target_pane.attach_session(session, focus=True)
                if source_pane.tabs.count() == 0:
                    self._remove_empty_pane(source_pane)
            return

        if zone in ("left", "right", "top", "bottom"):
            if source_pane is target_pane and source_pane.tabs.count() <= 1:
                return
            if source_pane.detach_session(session):
                self._split_pane_with_session(target_pane, session, zone)
                if source_pane.tabs.count() == 0:
                    self._remove_empty_pane(source_pane)

    def split_active(self, orientation: str, mode: str = "serial") -> None:
        pane = self.active_pane()
        if pane is None:
            return
        zone = "right" if orientation == "h" else "bottom"
        sess = SessionWidget(self.settings, self.adb_manager, initial_mode=mode, parent=self)
        self._split_pane_with_session(pane, sess, zone)

    def _collect_splitters(self, widget: Optional[QWidget] = None) -> List[QSplitter]:
        root = widget or self._root_widget
        out: List[QSplitter] = []
        if isinstance(root, QSplitter):
            out.append(root)
            for i in range(root.count()):
                out.extend(self._collect_splitters(root.widget(i)))
        return out

    def _equalize_splitters(self) -> None:
        for sp in self._collect_splitters():
            count = sp.count()
            if count > 1:
                total = sp.width() if sp.orientation() == Qt.Orientation.Horizontal else sp.height()
                unit = max(120, total // count)
                sp.setSizes([unit] * count)

    def add_session_to_active(self, mode: str) -> None:
        pane = self.active_pane()
        if pane is not None:
            pane.add_session(mode, focus=True)

    def cleanup(self) -> None:
        for p in self._panes:
            p.cleanup()
