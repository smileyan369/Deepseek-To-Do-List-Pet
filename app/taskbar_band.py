"""The always-on-top strip that sits just above the taskbar.

It answers one question at a glance - which unfinished task is due soonest -
and one action: click it, type, Enter. It is a normal frameless tool window
pinned to the work area's bottom-right, not a real taskbar band: SHAppBarMessage
would reserve screen space and fight full-screen apps for very little gain.

Layout is deliberately three parts - a coloured accent bar, an eliding title and
one right-aligned line - so nothing can be pushed off the edge when the title or
the countdown gets long.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QMenu, QVBoxLayout, QWidget

from core.models import Task

TEXT = "#143364"
WARN_TEXT = "#b77900"
SOON_TEXT = "#c2410c"
OVERDUE_TEXT = "#d03a47"

NORMAL_FILL = (247, 251, 255, 240)
WARN_FILL = (255, 249, 235, 244)
SOON_FILL = (255, 240, 222, 246)
NORMAL_BORDER = "#7bcce7"
WARN_BORDER = "#e8c98a"
SOON_BORDER = "#f0b45c"

WARN_WINDOW_MIN = 120
SOON_WINDOW_MIN = 30

BAND_W = 366
BAND_H = 30
MARGIN = 6


def humanize(seconds: float) -> str:
    """Short by design: the band has one line to spare."""
    seconds = max(0, int(seconds))
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} 小时 {minutes % 60} 分"
    days = hours // 24
    return f"{days} 天"


class ElidedLabel(QLabel):
    """A label that shrinks its own text instead of forcing the row wider."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._full = text

    def setText(self, text: str):
        self._full = text
        self.setToolTip("")
        super().setText(text)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(QPen(self.palette().windowText().color()))
        painter.setFont(self.font())
        width = max(10, self.width())
        text = self.fontMetrics().elidedText(self._full, Qt.ElideRight, width)
        painter.drawText(self.rect(), int(self.alignment()), text)


class _Shell(QWidget):
    """Paints the rounded pill behind the row."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fill = QColor(*NORMAL_FILL)
        self.stroke = QColor(NORMAL_BORDER)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(self.fill)
        painter.setPen(QPen(self.stroke, 1))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)


class _Accent(QWidget):
    """A 3px urgency bar, the same language the task rows use."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(3)
        self.setFixedHeight(16)
        self.color = QColor("#cfe6f2")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(self.color)
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(self.rect(), 1.5, 1.5)


class TaskBarBand(QWidget):
    add_requested = Signal()
    show_pet_requested = Signal()
    sync_requested = Signal()
    settings_requested = Signal()
    hide_requested = Signal()

    def __init__(self, parent=None):
        flags = (Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                 | Qt.WindowDoesNotAcceptFocus)
        super().__init__(parent, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setCursor(Qt.PointingHandCursor)      # it is a button, say so
        self.setFixedSize(BAND_W, BAND_H)
        self._task: Task | None = None
        self._overdue = 0
        self._build()

        self.tick = QTimer(self)
        self.tick.setInterval(20_000)
        self.tick.timeout.connect(self._repaint_state)
        self.tick.start()

    # ------------------------------------------------------------------ ui
    def _build(self):
        self.shell = _Shell(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.shell)

        row = QHBoxLayout(self.shell)
        row.setContentsMargins(10, 0, 11, 0)
        row.setSpacing(8)

        self.accent = _Accent()
        row.addWidget(self.accent, 0, Qt.AlignVCenter)

        self.name = ElidedLabel("没有待办")
        font = self.name.font()
        font.setPixelSize(12)
        self.name.setFont(font)
        self.name.setStyleSheet(f"color:{TEXT};")
        self.name.setMinimumWidth(40)
        row.addWidget(self.name, 1)

        self.due = QLabel("")
        self.due.setTextFormat(Qt.RichText)
        due_font = self.due.font()
        due_font.setPixelSize(12)
        self.due.setFont(due_font)
        self.due.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.due.setStyleSheet("color:#5d7690;")
        row.addWidget(self.due, 0)

        self.setToolTip("左键记一条 · 右键更多")

    # -------------------------------------------------------------- data
    def set_tasks(self, tasks: list[Task], now: datetime | None = None):
        now = now or datetime.now()
        overdue = 0
        soonest: Task | None = None
        soonest_due: datetime | None = None
        for task in tasks:
            try:
                due = task.due_datetime
            except (TypeError, ValueError):
                continue          # a corrupt due_at must not take the band down
            if due is None:
                continue
            if due <= now:
                overdue += 1
                continue
            if soonest_due is None or due < soonest_due:
                soonest, soonest_due = task, due
        self._task = soonest
        self._overdue = overdue
        self._repaint_state(now)

    def _repaint_state(self, now: datetime | None = None):
        now = now or datetime.now()

        if self._task is None:
            self.name.setText("没有待办，点我记一条")
            self.name.setStyleSheet(f"color:{TEXT};")
            overdue_part = (f'<span style="color:{OVERDUE_TEXT};">{self._overdue} 过期</span> · '
                            if self._overdue else "")
            self.due.setText(f'<span style="color:#93a9bb;">{overdue_part}空着</span>'
                             if self._overdue else
                             '<span style="color:#93a9bb;">空着</span>')
            self.accent.color = QColor(NORMAL_BORDER)
            self.shell.fill = QColor(*NORMAL_FILL)
            self.shell.stroke = QColor(NORMAL_BORDER)
            self.accent.update(); self.shell.update()
            return

        task = self._task
        due = task.due_datetime
        remaining = (due - now).total_seconds() if due else None
        minutes = remaining / 60 if remaining is not None else None

        if minutes is not None and minutes <= SOON_WINDOW_MIN:
            text, fill, border = SOON_TEXT, SOON_FILL, SOON_BORDER
            accent = SOON_TEXT
        elif minutes is not None and minutes <= WARN_WINDOW_MIN:
            text, fill, border = WARN_TEXT, WARN_FILL, WARN_BORDER
            accent = WARN_TEXT
        else:
            text, fill, border = TEXT, NORMAL_FILL, NORMAL_BORDER
            accent = "#8fc7e8"          # soft blue reads better than the border

        self.name.setText(task.name)
        self.name.setStyleSheet(f"color:{text};")

        parts = []
        if self._overdue:
            parts.append(f'<span style="color:{OVERDUE_TEXT};">{self._overdue} 过期</span>')
        parts.append(f'<span style="color:{text};">还有 {humanize(remaining or 0)}</span>')
        self.due.setText('<span style="color:#c3d3df;"> · </span>'.join(parts))

        self.setToolTip(f"{task.name}\n截止 {due:%m-%d %H:%M}"
                        f"（还有 {humanize(remaining or 0)}）\n左键记一条 · 右键更多")
        self.accent.color = QColor(accent)
        self.accent.update()
        self.shell.fill = QColor(*fill)
        self.shell.stroke = QColor(border)
        self.shell.update()

    # ------------------------------------------------------------- placement
    def place(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(area.right() - BAND_W - 18, area.bottom() - BAND_H - MARGIN)

    # ---------------------------------------------------------------- events
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.add_requested.emit()
        elif event.button() == Qt.RightButton:
            self._menu(event.globalPosition().toPoint())
        super().mousePressEvent(event)

    def _menu(self, position: QPoint):
        menu = QMenu(self)
        add = menu.addAction("记一条…")
        sync = menu.addAction("查看同步地址")
        settings = menu.addAction("手机同步设置…")
        menu.addSeparator()
        pet = menu.addAction("显示桌宠")
        hide = menu.addAction("隐藏任务条")
        add.triggered.connect(self.add_requested)
        sync.triggered.connect(self.sync_requested)
        settings.triggered.connect(self.settings_requested)
        pet.triggered.connect(self.show_pet_requested)
        hide.triggered.connect(self.hide_requested)
        menu.exec(position)


class QuickAdd(QWidget):
    """One-line capture box shown above the band; Enter saves, Esc closes."""

    submitted = Signal(str)

    def __init__(self, parent=None):
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(BAND_W, 42)

        self.shell = _Shell(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.shell)

        layout = QHBoxLayout(self.shell)
        layout.setContentsMargins(12, 6, 12, 6)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("记一件要做的事，回车保存")
        self.edit.setStyleSheet(
            "QLineEdit{background:transparent;border:none;color:#143364;font-size:13px;"
            "selection-background-color:#bce8ef;}")
        self.edit.returnPressed.connect(self._submit)
        layout.addWidget(self.edit)

    def open_above(self, anchor: QWidget):
        screen = QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else None
        x = anchor.x()
        y = anchor.y() - self.height() - 6
        if area is not None:
            x = max(area.left() + 6, min(x, area.right() - self.width() - 6))
            y = max(area.top() + 6, y)
        self.move(x, y)
        self.edit.clear()
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus(Qt.OtherFocusReason)

    def _submit(self):
        text = self.edit.text().strip()
        if not text:
            self.hide()
            return
        self.submitted.emit(text)
        self.hide()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
