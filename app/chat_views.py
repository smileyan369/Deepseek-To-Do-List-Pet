from __future__ import annotations

import base64
import ctypes
import sys
import threading
import time
from datetime import datetime

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QRectF, Qt, QTimer, Signal, QObject
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QImage, QImageReader, QKeyEvent, QPainter, QPainterPath, QPen, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from core.chat import ChatApiError, ChatConfig, OpenAICompatibleClient, WebSearchClient, add_search_failure_context, add_web_search_context, is_current_time_query, is_deepseek_endpoint, needs_web_search
from core.diagnostics import log_line
from core.native_chat import DeepSeekNativeClient, UrlRedactor, is_transient_error, strip_urls
from core.official_tools import OfficialFetchClient, OfficialSearchClient, fetched_pages_context, find_urls
from core.positioning import Rect, fit_overlay_position


# Image attachments: DeepSeek's vision reads PNG fine; keep one request small.
MAX_ATTACHED_IMAGES = 4
IMAGE_MAX_EDGE = 1600
IMAGE_MAX_BYTES = 3_500_000


def _encode_image(image: QImage) -> bytes | None:
    """PNG bytes for one attachment, downscaled so a request stays reasonable.

    Screenshots arrive as lossless PNG (text stays readable); if even the
    downscaled PNG is too large the image is scaled further rather than
    switching formats, so alpha and sharpness survive.
    """
    if image is None or image.isNull():
        return None
    scaled = QImage(image)
    data = b""
    for _ in range(4):
        if max(scaled.width(), scaled.height()) > IMAGE_MAX_EDGE:
            scaled = scaled.scaled(IMAGE_MAX_EDGE, IMAGE_MAX_EDGE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        scaled.save(buffer, "PNG")
        data = bytes(buffer.data())
        buffer.close()
        if len(data) <= IMAGE_MAX_BYTES:
            return data
        scaled = scaled.scaled(max(1, int(scaled.width() * 0.72)), max(1, int(scaled.height() * 0.72)),
                               Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return data if len(data) <= IMAGE_MAX_BYTES else None


def _attach_images(messages: list[dict], images: list[bytes], anchor: str) -> list[dict]:
    """Give the last user turn its image blocks ahead of the text.

    Images ride along with this request only — they are never written into the
    persisted chat history (that stores a text placeholder instead).
    """
    if not images or not messages:
        return messages
    last = dict(messages[-1])
    text = str(last.get("content") or "")
    if anchor == "anthropic":
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                               "data": base64.b64encode(data).decode("ascii")}}
                  for data in images]
    else:
        blocks = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                                                              + base64.b64encode(data).decode("ascii")}}
                  for data in images]
    if text:
        blocks.append({"type": "text", "text": text})
    last["content"] = blocks
    return messages[:-1] + [last]


def _read_image_file(path: str) -> QImage:
    """Read an image file with EXIF auto-rotation so phone photos arrive upright."""
    try:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        return reader.read()
    except Exception:
        return QImage(path)


def _model_can_see_images(model: str) -> bool:
    """deepseek-v4-pro silently ignores image blocks; only flash is vision-capable."""
    return "v4-pro" not in (model or "").lower()


PANEL_STYLE = """
QWidget#panel { background:#f7fbff; border:1px solid #7bcce7; border-radius:7px; }
QLabel { color:#143364; background:transparent; }
QLineEdit { background:white; border:1px solid #b8d8e8; border-radius:4px; padding:5px; color:#143364; }
QPushButton { background:#e7f7fb; border:1px solid #79c9df; border-radius:5px; padding:6px 12px; color:#132a56; }
QPushButton:hover { background:#cceef5; }
QPushButton#primary { background:#35c9d0; border-color:#1f8fa5; font-weight:600; }
QPushButton#primary:hover { background:#62d9dc; }
QPushButton#primary:pressed { background:#25b4bd; }
QPushButton#primary:disabled { background:#d8e6eb; border-color:#bdcdd5; color:#738390; }
QPushButton#closeChat { background:rgba(231,247,251,190); border:1px solid #79c9df; border-radius:5px; padding:0; color:#3857a5; font-size:18px; font-weight:300; }
QPushButton#closeChat:hover { background:#d9f2f7; color:#b42318; }
"""


class ActionChooser(QWidget):
    chat_selected = Signal()
    task_selected = Signal()
    activity = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(236, 62)
        outer = QHBoxLayout(self); outer.setContentsMargins(7, 7, 7, 7)
        panel = QWidget(); panel.setObjectName("panel"); panel.setStyleSheet(PANEL_STYLE)
        layout = QHBoxLayout(panel); layout.setContentsMargins(9, 7, 9, 7); layout.setSpacing(8)
        chat = QPushButton("聊天"); chat.setObjectName("primary"); chat.clicked.connect(self.chat_selected)
        task = QPushButton("布置任务"); task.clicked.connect(self.task_selected)
        layout.addWidget(chat); layout.addWidget(task); outer.addWidget(panel)

    def enterEvent(self, event):
        self.activity.emit(); super().enterEvent(event)

    def leaveEvent(self, event):
        self.activity.emit(); super().leaveEvent(event)


class ApiConfigDialog(QDialog):
    def __init__(self, config: ChatConfig, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True); self.setFixedSize(440, 312)
        outer = QVBoxLayout(self); outer.setContentsMargins(8, 8, 8, 8)
        panel = QWidget(); panel.setObjectName("panel"); panel.setStyleSheet(PANEL_STYLE)
        layout = QVBoxLayout(panel); layout.setContentsMargins(16, 13, 16, 13); layout.setSpacing(9)
        title = QLabel("配置聊天 API"); title.setStyleSheet("font-size:15px;font-weight:600;color:#132a56;")
        form = QFormLayout(); form.setHorizontalSpacing(10); form.setVerticalSpacing(8)
        self.base_url = QLineEdit(config.base_url); self.base_url.setPlaceholderText("https://api.deepseek.com/v1")
        self.model = QLineEdit(config.model); self.model.setPlaceholderText("模型名称")
        self.api_key = QLineEdit(config.api_key); self.api_key.setEchoMode(QLineEdit.Password); self.api_key.setPlaceholderText("API Key")
        form.addRow("接口地址", self.base_url); form.addRow("模型", self.model); form.addRow("API Key", self.api_key)
        self.search_api_key = QLineEdit(config.search_api_key); self.search_api_key.setEchoMode(QLineEdit.Password)
        self.search_api_key.setPlaceholderText("仅当接口不是 DeepSeek 时才需要")
        form.addRow("Tavily 搜索 Key（非 DeepSeek 配置用）", self.search_api_key)
        self.web_search = QCheckBox("允许按需联网搜索与抓取网页（DeepSeek 走官方接口）"); self.web_search.setChecked(config.web_search)
        hint = QLabel("没有 Tavily Key 时自动使用免费公共搜索源")
        hint.setStyleSheet("color:#5d7690;font-size:11px;")
        buttons = QHBoxLayout(); buttons.addStretch()
        cancel = QPushButton("取消"); cancel.clicked.connect(self.reject)
        save = QPushButton("保存"); save.setObjectName("primary"); save.clicked.connect(self._accept_if_valid)
        buttons.addWidget(cancel); buttons.addWidget(save)
        self.error = QLabel(""); self.error.setStyleSheet("color:#b42318;")
        layout.addWidget(title); layout.addLayout(form); layout.addWidget(self.web_search); layout.addWidget(hint); layout.addWidget(self.error); layout.addLayout(buttons)
        outer.addWidget(panel)

    def _accept_if_valid(self):
        base = self.base_url.text().strip()
        if not (base.startswith("https://") or base.startswith("http://")):
            self.error.setText("接口地址必须以 http:// 或 https:// 开头")
            return
        if not self.model.text().strip() or not self.api_key.text().strip():
            self.error.setText("模型和 API Key 不能为空")
            return
        self.accept()

    def value(self) -> ChatConfig:
        return ChatConfig(self.base_url.text().strip(), self.model.text().strip(), self.api_key.text().strip(), self.web_search.isChecked(), self.search_api_key.text().strip())


class ChatInputPanel(QWidget):
    send_requested = Signal(str, list)
    close_requested = Signal()
    activity = Signal()
    deactivated = Signal()
    height_changed = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground); self.setFixedSize(420, 78)
        self._images: list[bytes] = []
        outer = QVBoxLayout(self); outer.setContentsMargins(7, 2, 7, 7); outer.setSpacing(3)
        self.thumb_row = QWidget(); self.thumb_layout = QHBoxLayout(self.thumb_row)
        self.thumb_layout.setContentsMargins(4, 0, 4, 0); self.thumb_layout.setSpacing(6)
        self.thumb_layout.addStretch(1); self.thumb_row.setVisible(False)
        outer.addWidget(self.thumb_row)
        panel = QWidget(); panel.setObjectName("panel"); panel.setStyleSheet(PANEL_STYLE)
        layout = QHBoxLayout(panel); layout.setContentsMargins(9, 6, 9, 6); layout.setSpacing(7)
        self.attach = QPushButton("＋图"); self.attach.setToolTip("添加图片：可点这里选、Ctrl+V 粘贴、或把图片拖进输入框\n图片会上传给 DeepSeek 用于识别")
        self.attach.setFixedSize(36, 54)
        self.attach.setStyleSheet("QPushButton{background:white;border:1px solid #b8d8e8;border-radius:4px;color:#2f6d8c;font-size:12px;padding:0;} QPushButton:hover{background:#eaf6fc;} QPushButton:disabled{color:#9db8c8;}")
        self.attach.clicked.connect(self._pick_images)
        self.input = ChatTextInput(); self.input.setPlaceholderText("和她聊点什么...  Enter 发送 · Shift+Enter 换行 · Esc 退出")
        self.input.setAttribute(Qt.WA_InputMethodEnabled, True); self.input.setInputMethodHints(Qt.ImhNone)
        self.input.setFixedHeight(54)
        self.input.setStyleSheet("QTextEdit{background:white;border:1px solid #b8d8e8;border-radius:4px;padding:5px;color:#143364;} QScrollBar:vertical{width:6px;background:transparent;} QScrollBar::handle:vertical{background:#9dd7e6;border-radius:3px;min-height:18px;} QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}")
        self.send = QPushButton("×"); self.send.setObjectName("closeChat"); self.send.setToolTip("退出聊天")
        self.send.setAccessibleName("退出聊天"); self.send.setFixedSize(54, 54); self.send.clicked.connect(self.close_requested)
        self.input.submit_requested.connect(self._send); self.input.escape_requested.connect(self.close_requested)
        self.input.image_pasted.connect(self._add_image)
        layout.addWidget(self.attach); layout.addWidget(self.input, 1); layout.addWidget(self.send)
        outer.addWidget(panel)

    # ---- 图片附件 ----

    def images(self) -> list[bytes]:
        return list(self._images)

    def _pick_images(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择图片", "",
                                                "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        for path in paths:
            self._add_image(_read_image_file(path))

    def restore(self, text: str, images: list[bytes]):
        """Put a rejected send back into the input so nothing the user typed is lost."""
        self.input.setPlainText(text)
        self._images = list(images)
        self._refresh_thumbs()

    def _add_image(self, image: QImage):
        if len(self._images) >= MAX_ATTACHED_IMAGES:
            self._flash_placeholder(f"一次最多带 {MAX_ATTACHED_IMAGES} 张图片")
            return
        data = _encode_image(image)
        if data is None:
            self._flash_placeholder("这张图片无法读取")
            return
        self._images.append(data)
        self._refresh_thumbs()
        self.activity.emit()

    def _remove_image(self, index: int):
        if 0 <= index < len(self._images):
            del self._images[index]
            self._refresh_thumbs()

    def _refresh_thumbs(self):
        while self.thumb_layout.count():
            item = self.thumb_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for index, data in enumerate(self._images):
            self.thumb_layout.addWidget(self._make_thumb(index, data))
        self.thumb_layout.addStretch(1)
        has_images = bool(self._images)
        self.thumb_row.setVisible(has_images)
        self.setFixedSize(420, 78 + (56 if has_images else 0))
        self.height_changed.emit()

    def _make_thumb(self, index: int, data: bytes) -> QWidget:
        frame = QFrame(); frame.setFixedSize(50, 50)
        frame.setStyleSheet("QFrame{background:#eaf6fc;border:1px solid #b8d8e8;border-radius:5px;}")
        label = QLabel(frame)
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            label.setPixmap(pixmap.scaled(44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        label.setAlignment(Qt.AlignCenter); label.setGeometry(3, 3, 44, 44)
        remove = QPushButton("×", frame); remove.setFixedSize(16, 16)
        remove.setStyleSheet("QPushButton{border:none;background:transparent;color:#3f7893;font-size:12px;padding:0;} QPushButton:hover{color:#e05c5c;}")
        remove.move(34, -2); remove.raise_()
        remove.clicked.connect(lambda _checked=False, i=index: self._remove_image(i))
        return frame

    def _flash_placeholder(self, message: str):
        self.input.setPlaceholderText(message)
        QTimer.singleShot(2200, lambda: self.input.setPlaceholderText("和她聊点什么...  Enter 发送 · Shift+Enter 换行 · Esc 退出"))

    def open_panel(self):
        self.show(); self.raise_(); QTimer.singleShot(0, self._focus_input)

    def focus_input(self):
        """Give typing back to the chat box (used after selecting an answer)."""
        self._focus_input()

    def _focus_input(self):
        self.activateWindow()
        if sys.platform == "win32":
            ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
            ctypes.windll.imm32.ImmAssociateContextEx(int(self.winId()), 0, 0x0010)
        self.input.setFocus(Qt.MouseFocusReason)
        QGuiApplication.inputMethod().update(Qt.ImQueryAll)

    def _send(self):
        value = self.input.toPlainText().strip()
        if not self.input.isEnabled() or (not value and not self._images):
            return
        images = list(self._images)
        self.input.clear(); self._images = []; self._refresh_thumbs()
        self.send_requested.emit(value, images)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close_requested.emit(); event.accept(); return
        super().keyPressEvent(event)

    def set_busy(self, busy: bool, refocus: bool = True):
        self.input.setDisabled(busy)
        self.attach.setDisabled(busy)
        self.send.setDisabled(False)
        # Do not pull focus back while the reader is selecting the answer.
        if not busy and self.isVisible() and refocus:
            QTimer.singleShot(0, self._focus_input)

    def enterEvent(self, event):
        self.activity.emit(); super().enterEvent(event)

    def leaveEvent(self, event):
        self.activity.emit(); super().leaveEvent(event)


class ChatTextInput(QTextEdit):
    submit_requested = Signal()
    escape_requested = Signal()
    image_pasted = Signal(QImage)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key_Escape:
            self.escape_requested.emit(); event.accept(); return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
            self.submit_requested.emit(); event.accept(); return
        super().keyPressEvent(event)

    def _image_from_mime(self, source) -> QImage | None:
        """An image carried by a paste/drop: a bitmap, or copied image files."""
        try:
            if source.hasImage():
                image = QImage(source.imageData())
                if not image.isNull():
                    return image
            if source.hasUrls():
                for url in source.urls():
                    if url.isLocalFile():
                        image = _read_image_file(url.toLocalFile())
                        if not image.isNull():
                            return image
        except Exception:
            pass
        return None

    def insertFromMimeData(self, source):
        """Ctrl+V of an image (bitmap or a copied file) becomes an attachment."""
        image = self._image_from_mime(source)
        if image is not None:
            self.image_pasted.emit(image)
            return
        super().insertFromMimeData(source)

    def dragEnterEvent(self, event):
        if self._image_from_mime(event.mimeData()) is not None:
            event.acceptProposedAction(); return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._image_from_mime(event.mimeData()) is not None:
            event.acceptProposedAction(); return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        image = self._image_from_mime(event.mimeData())
        if image is not None:
            self.image_pasted.emit(image)
            event.acceptProposedAction(); return
        super().dropEvent(event)


class BubbleTextEdit(QTextEdit):
    """Read-only answer body that behaves like ordinary text: click, select, copy."""

    clicked = Signal()
    escape_pressed = Signal()

    def mousePressEvent(self, event):
        self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.escape_pressed.emit(); event.accept(); return
        super().keyPressEvent(event)


class SpeechBubble(QWidget):
    """Bottom-anchored bubble that reveals streamed text one character at a time.

    The reveal chases the backlog instead of one char per tick: the old 38ms/char
    (about 26 chars per second) made a 300-char answer take 11 extra seconds after
    the API had already finished sending it.

    The window deliberately does not steal focus when it appears, but a click on
    the answer hands it keyboard focus so Ctrl+A / Ctrl+C work on the reply.
    """

    REVEAL_INTERVAL_MS = 24
    FRACTION_PER_TICK = 0.34
    MAX_CHARS_PER_TICK = 240
    THINK_WIDTH = 336
    THINK_HEIGHT = 210
    THINKING_LIMIT = 30_000

    escape_pressed = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground); self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.anchor = QPoint(); self.pending = ""; self.full_text = ""
        self.text = BubbleTextEdit(self); self.text.setReadOnly(True); self.text.setFrameStyle(0)
        self.text.setFocusPolicy(Qt.StrongFocus)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.text.setContextMenuPolicy(Qt.CustomContextMenu)
        self.text.setToolTip("可以选中文字后按 Ctrl+C 复制")
        self.text.clicked.connect(self._take_focus)
        self.text.customContextMenuRequested.connect(self._show_text_menu)
        self.text.escape_pressed.connect(self.escape_pressed)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded); self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setStyleSheet("QTextEdit{background:transparent;color:#132a56;border:none;font-size:13px;} QScrollBar:vertical{width:7px;background:transparent;margin:5px 1px 5px 0;} QScrollBar::handle:vertical{background:#7bcce7;border-radius:3px;min-height:22px;} QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0px;}")
        # Answers arrive as Markdown; render it, with modest heading sizes so a
        # "## 标题" does not dominate the little bubble.
        self.text.document().setDefaultStyleSheet("h1{font-size:16px;}h2,h3,h4{font-size:14px;}")
        # Thinking view: the header stays put while only the grey text scrolls.
        self.thinking_header = QLabel("正在思考…", self)
        self.thinking_header.setStyleSheet(
            "QLabel{color:#5d7690;background:transparent;font-size:12px;font-weight:600;"
            "padding-bottom:4px;border-bottom:1px solid #e2eef5;}")
        self.thinking_header.hide()
        self.thinking_text = BubbleTextEdit(self)
        self.thinking_text.setReadOnly(True); self.thinking_text.setFrameStyle(0)
        self.thinking_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.thinking_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.thinking_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thinking_text.setStyleSheet(
            "QTextEdit{background:transparent;color:#7b8794;border:none;font-size:12px;}"
            "QScrollBar:vertical{width:6px;background:transparent;margin:3px 1px 3px 0;}"
            "QScrollBar::handle:vertical{background:#c9d6e0;border-radius:3px;min-height:18px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0px;}")
        self.thinking_text.hide()
        self.thinking_text.document().setDocumentMargin(2)
        self.thinking_mode = False
        self._thinking_pending = ""
        self._thinking_started = 0.0
        self.thinking_timer = QTimer(self); self.thinking_timer.setInterval(1000)
        self.thinking_timer.timeout.connect(self._tick_thinking)
        self.thinking_flush = QTimer(self); self.thinking_flush.setInterval(60)
        self.thinking_flush.timeout.connect(self._flush_thinking)
        self.reveal_timer = QTimer(self); self.reveal_timer.setInterval(self.REVEAL_INTERVAL_MS); self.reveal_timer.timeout.connect(self._drain)
        self.setFixedSize(148, 70)

    def begin(self, anchor: QPoint):
        self._end_thinking()
        self.anchor = QPoint(anchor); self.pending = ""; self.full_text = ""; self.text.clear()
        self.text.show()
        self._resize_and_anchor(); self.show(); self.raise_()

    def enqueue(self, chunk: str):
        if self.thinking_mode:
            self._end_thinking()
        self.pending += chunk
        if not self.reveal_timer.isActive():
            self.reveal_timer.start()

    def start_thinking(self):
        """Replace the placeholder with a live thinking panel."""
        self._end_thinking()
        self.thinking_mode = True
        self._thinking_pending = ""
        self._thinking_started = time.monotonic()
        self.thinking_text.clear()
        self.thinking_header.setText("正在思考（0s）")
        self.text.hide(); self.thinking_header.show(); self.thinking_text.show()
        self._layout_thinking(); self.show(); self.raise_()
        self.thinking_timer.start()

    def thinking_chunk(self, text: str):
        if not self.thinking_mode or not text:
            return
        self._thinking_pending += text
        if not self.thinking_flush.isActive():
            self.thinking_flush.start()

    def stop_thinking(self):
        self._end_thinking()

    def _tick_thinking(self):
        if not self.thinking_mode:
            return
        seconds = max(1, int(time.monotonic() - self._thinking_started))
        self.thinking_header.setText(f"正在思考（{seconds}s）")

    def _flush_thinking(self):
        if not self._thinking_pending:
            self.thinking_flush.stop()
            return
        chunk = self._thinking_pending; self._thinking_pending = ""
        cursor = self.thinking_text.textCursor(); cursor.movePosition(QTextCursor.End)
        cursor.insertText(chunk)
        # A very long reasoning stream must not grow the widget/undo stack forever.
        document = self.thinking_text.document()
        if document.characterCount() > self.THINKING_LIMIT:
            trim = QTextCursor(document); trim.setPosition(0)
            trim.setPosition(document.characterCount() - self.THINKING_LIMIT, QTextCursor.KeepAnchor)
            trim.removeSelectedText()
        cursor = self.thinking_text.textCursor(); cursor.movePosition(QTextCursor.End)
        self.thinking_text.setTextCursor(cursor)
        self.thinking_text.ensureCursorVisible()
        bar = self.thinking_text.verticalScrollBar(); bar.setValue(bar.maximum())

    def _end_thinking(self):
        if not self.thinking_mode:
            return
        self.thinking_mode = False
        self.thinking_timer.stop(); self.thinking_flush.stop()
        self._thinking_pending = ""
        self.thinking_text.clear(); self.thinking_text.hide()
        self.thinking_header.hide(); self.text.show()

    def show_error(self, message: str):
        self._end_thinking()
        self.pending = ""; self.full_text = message; self.text.setPlainText(message)
        self.text.show(); self._resize_and_anchor(); self.show()

    def finalize(self):
        """Keep the completed reply in the scrollable text area."""
        self.text.ensureCursorVisible()

    def _take_focus(self):
        """A click on the answer means the reader wants to select or copy it."""
        self._flush()
        self.activateWindow()
        handle = self.windowHandle()
        if handle is not None:
            handle.requestActivate()
        self.text.setFocus(Qt.MouseFocusReason)

    def _flush(self):
        """Finish the reveal at once so the text under the pointer stops changing."""
        if not self.pending:
            return
        self.reveal_timer.stop()
        self.full_text += self.pending; self.pending = ""
        self.text.setMarkdown(self.full_text)
        self.text.moveCursor(QTextCursor.End)
        self._resize_and_anchor()

    def _show_text_menu(self, position):
        menu = QMenu(self.text)
        has_selection = self.text.textCursor().hasSelection()
        copy = menu.addAction("复制")
        copy.setShortcut("Ctrl+C"); copy.setEnabled(has_selection)
        copy_all = menu.addAction("复制全部")
        menu.addSeparator()
        select_all = menu.addAction("全选")
        chosen = menu.exec(self.text.mapToGlobal(position))
        if chosen is copy:
            self.text.copy()
        elif chosen is copy_all:
            QGuiApplication.clipboard().setText(self.text.toPlainText())
        elif chosen is select_all:
            self.text.selectAll(); self.text.setFocus(Qt.OtherFocusReason)

    def _drain(self):
        if not self.pending:
            self.reveal_timer.stop()
            return
        count = max(1, int(len(self.pending) * self.FRACTION_PER_TICK))
        count = min(count, len(self.pending), self.MAX_CHARS_PER_TICK)
        self.full_text += self.pending[:count]; self.pending = self.pending[count:]
        # Render Markdown as it arrives; Qt re-parses the partial text each tick
        # and an unfinished "**" simply stays literal until it is closed.
        self.text.setMarkdown(self.full_text)
        cursor = self.text.textCursor(); cursor.movePosition(QTextCursor.End); self.text.setTextCursor(cursor)
        self._resize_and_anchor(); self.text.ensureCursorVisible()

    def set_anchor(self, anchor: QPoint):
        self.anchor = QPoint(anchor)
        if self.isVisible(): self._resize_and_anchor()

    def nudge(self, dx: int, dy: int):
        """Follow a moving pet without re-measuring the revealed text."""
        if not self.isVisible(): return
        self.anchor += QPoint(dx, dy)
        self.move(self.x() + dx, self.y() + dy)

    def _resize_and_anchor(self):
        if self.thinking_mode:
            self._layout_thinking()
            return
        metrics = QFontMetrics(self.text.font())
        single_width = metrics.horizontalAdvance(self.full_text.replace("\n", " ")) + 42
        width = max(148, min(336, single_width))
        self.text.document().setTextWidth(width - 30)
        text_bounds = metrics.boundingRect(0, 0, width - 30, 10_000, Qt.TextWordWrap, self.full_text or " ")
        # Keep a compact single-line bubble, but make the second wrapped line
        # visibly expand the bubble while preserving the bottom anchor.
        height = max(70, min(190, text_bounds.height() + 48))
        self.setFixedSize(width, height)
        self.text.setGeometry(13, 9, width - 26, height - 25)
        self._place(width, height)

    def _layout_thinking(self):
        """Fixed-size thinking panel: header on top, scrolling grey text below."""
        width, height = self.THINK_WIDTH, self.THINK_HEIGHT
        self.setFixedSize(width, height)
        self.thinking_header.setGeometry(13, 7, width - 26, 25)
        self.thinking_text.setGeometry(13, 36, width - 26, height - 53)
        self._place(width, height)

    def _place(self, width: int, height: int):
        screen = QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()
        geometry = screen.availableGeometry()
        available = Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())
        self.move(*fit_overlay_position((self.anchor.x(), self.anchor.y() - height), (width, height), available))

    def paintEvent(self, event):
        painter = QPainter(self); painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#6cbdd7"), 1.4)); painter.setBrush(QColor(247, 251, 255, 245))
        body = QRectF(2, 2, self.width() - 4, self.height() - 18)
        path = QPainterPath(); path.addRoundedRect(body, 16, 16); painter.drawPath(path)
        painter.drawEllipse(QRectF(18, self.height() - 21, 15, 12))
        painter.drawEllipse(QRectF(9, self.height() - 13, 9, 7))


def _append_to_last_user(messages: list[dict], text: str) -> list[dict]:
    """Attach per-turn text to the last user turn instead of the system prompt.

    Anything dynamic in the system prompt invalidates the server-side prompt
    cache for the whole conversation prefix: every earlier turn is re-billed as
    a cache miss (2 元/1M) instead of a cache hit (0.04 元/1M). Keeping the
    system prompt byte-identical between turns is what makes the discount apply,
    so new material rides at the tail where only it is new.
    """
    if not text:
        return messages
    copied = [dict(item) for item in messages]
    for item in reversed(copied):
        if item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, list):
            item["content"] = list(content) + [{"type": "text", "text": text}]
        else:
            item["content"] = str(content or "") + text
        return copied
    copied.append({"role": "user", "content": text})
    return copied


def _fold_dynamic_system(messages: list[dict]) -> list[dict]:
    """Move every system message after the first one into the last user turn.

    The first system message is the constant house prompt; the rest (related
    earlier excerpts, search results, fetched pages) change every turn and would
    otherwise sit in the cached prefix and break it.
    """
    tail: list[str] = []
    kept: list[dict] = []
    seen_first_system = False
    for item in messages:
        if item.get("role") == "system":
            if not seen_first_system:
                seen_first_system = True
                kept.append(item)
                continue
            content = str(item.get("content") or "")
            if content:
                tail.append(content)
            continue
        kept.append(item)
    if not tail:
        return messages
    return _append_to_last_user(kept, "\n\n".join(tail))


def _with_current_time_note(messages: list[dict]) -> list[dict]:
    """Every request carries today's date and the house rules for fresh facts."""
    now = datetime.now().astimezone()
    note = (
        f"\n\n【当前时间】现在是 {now:%Y年%m月%d日} {now:%H:%M}（本机本地时间）。"
        "涉及“今天/最新/近期”的问题以这个时间为准，不要把搜索结果里的旧日期当成今天。"
        "回答中不要输出任何网址、域名、Markdown 链接或引用编号，直接给出结论。"
        "可以用简洁的 Markdown（加粗、短列表，会被正常渲染显示），但不要用表格。"
    )
    return _append_to_last_user(messages, note)


class ChatRunner(QObject):
    chunk = Signal(str)
    thinking = Signal(str)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, config: ChatConfig, messages: list[dict], client=None, search_client=None, native_client=None, images=None):
        super().__init__(); self.config = config; self.messages = messages
        self.client = client or OpenAICompatibleClient(); self.search_client = search_client or WebSearchClient(config.search_api_key)
        self.native_client = native_client; self.images = list(images or []); self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="desktop-pet-chat").start()

    def _run(self):
        parts: list[str] = []
        try:
            messages = _with_current_time_note(self.messages)
            query = next((item.get("content", "") for item in reversed(messages) if item.get("role") == "user"), "")
            if is_current_time_query(query):
                now = datetime.now().astimezone().strftime("%Y年%m月%d日 %H:%M（本机本地时间）")
                messages = _append_to_last_user(
                    messages, f"\n\n【本机时间】{now}。请直接用这个时间回答，不要联网搜索。")
            if (self.config.web_search and self.config.api_key.strip()
                    and is_deepseek_endpoint(self.config.base_url)):
                # The user pasted a link: read it with DeepSeek's official fetch
                # tool instead of any local scraper.
                urls = find_urls(query)
                if urls:
                    pages: list[tuple[str, str, str]] = []
                    try:
                        fetcher = OfficialFetchClient(self.config)
                        for url in urls:
                            page = fetcher.fetch(url)
                            if page["content"]:
                                pages.append((page["title"], url, page["content"]))
                    except ChatApiError as exc:
                        log_line(f"官方网页抓取失败：{exc}")
                    context = fetched_pages_context(pages)
                    if context:
                        messages = _append_to_last_user(messages, "\n\n" + context)
            # Everything that changes per turn now rides in the tail, so the
            # system prompt stays byte-identical and the prompt cache can hit.
            messages = _fold_dynamic_system(messages)
            redactor = UrlRedactor()
            native = self.native_client
            if native is None and is_deepseek_endpoint(self.config.base_url) and self.config.model.strip():
                # DeepSeek's own endpoint: the model searches on the server when it
                # decides to, so there is nothing to scrape and no URLs to show.
                native = DeepSeekNativeClient(self.config)
            if native is not None:
                try:
                    for chunk in native.stream(_attach_images(messages, self.images, "anthropic"),
                                               on_thinking=self.thinking.emit):
                        if self.cancelled:
                            return
                        safe = redactor.feed(chunk)
                        if safe:
                            parts.append(safe); self.chunk.emit(safe)
                except ChatApiError as exc:
                    # Half an answer already went out: report the interruption
                    # instead of silently restarting. Config errors (401/403/4xx)
                    # are surfaced too — falling back would mask them.
                    if parts or not is_transient_error(exc):
                        raise
                    log_line(f"原生联网失败，改用备用搜索链路：{exc}")
                    native = None
                    redactor = UrlRedactor()
            if native is None:
                if self.config.web_search and needs_web_search(query):
                    if is_deepseek_endpoint(self.config.base_url) and self.config.api_key.strip():
                        # DeepSeek configurations never fall back to the free
                        # scrapers; the official Search endpoint replaces them.
                        try:
                            messages = add_web_search_context(messages, query, OfficialSearchClient(self.config))
                        except ChatApiError as exc:
                            messages = add_search_failure_context(messages, f"官方接口：{exc}")
                    else:
                        try:
                            messages = add_web_search_context(messages, query, self.search_client)
                        except ChatApiError as exc:
                            messages = add_search_failure_context(messages, str(exc))
                for chunk in self.client.stream(self.config, _attach_images(_fold_dynamic_system(messages), self.images, "openai")):
                    if self.cancelled:
                        return
                    safe = redactor.feed(chunk)
                    if safe:
                        parts.append(safe); self.chunk.emit(safe)
            tail = redactor.flush()
            if tail:
                parts.append(tail); self.chunk.emit(tail)
            if self.cancelled:
                return
            answer = strip_urls("".join(parts)).strip()
            if not answer:
                raise RuntimeError("API 没有返回可显示的内容")
            self.finished.emit(answer)
        except Exception as exc:
            if not self.cancelled:
                self.failed.emit(str(exc))
