"""Phone-sync UI: the thread bridge and the settings dialog."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout, QWidget)

from app.chat_views import PANEL_STYLE
from core.lan_sync import LanSyncConfig, apk_path, local_ip, new_token


class LanSyncBridge(QObject):
    """Carries a phone request off the HTTP thread and onto the UI thread.

    The HTTP handler blocks on `request()`; the signal is queued to the thread
    that owns this object (the GUI thread), so the merge touches Qt state safely.
    """

    _deliver = Signal(object, object)

    def __init__(self, window):
        super().__init__()
        self.window = window
        self._deliver.connect(self._run)

    def request(self, payload: dict) -> dict:
        box: dict = {}
        event = threading.Event()
        self._deliver.emit(payload, (box, event))
        if not event.wait(8):
            return {"ok": False, "error": "电脑端处理超时"}
        return box.get("result", {"ok": False, "error": "没有结果"})

    @Slot(object, object)
    def _run(self, payload, context):
        box, event = context
        try:
            box["result"] = self.window.handle_phone_sync(payload)
        except Exception as exc:
            box["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            event.set()


class LanSyncSettingsDialog(QDialog):
    def __init__(self, config: LanSyncConfig, window, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setFixedSize(520, 470)
        self.window_ref = window
        self.config = config
        self.token = config.token

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        panel = QWidget()
        panel.setObjectName("panel")
        panel.setStyleSheet(PANEL_STYLE)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(8)
        outer.addWidget(panel)

        title = QLabel("手机同步")
        title.setStyleSheet("font-size:15px;font-weight:600;color:#132a56;")
        layout.addWidget(title)

        self.enabled = QCheckBox("在这台电脑上开启（手机和电脑要同一个 WiFi）")
        self.enabled.setChecked(config.enabled)
        layout.addWidget(self.enabled)

        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(7)
        self.port = QLineEdit(str(config.port))
        self.port.setFixedWidth(90)
        form.addRow("端口", self.port)
        token_row = QHBoxLayout()
        self.token_box = QLineEdit(self.token)
        self.token_box.setReadOnly(True)
        regenerate = QPushButton("重新生成")
        regenerate.clicked.connect(self._regenerate)
        token_row.addWidget(self.token_box, 1)
        token_row.addWidget(regenerate)
        form.addRow("令牌", token_row)
        layout.addLayout(form)

        lan = f"http://{local_ip()}:{config.port}/"
        tailscale = getattr(window.lan_server, "tailscale", "")
        ts_line = (f"<br>不在同一网络时用：<b>http://{tailscale}:{config.port}/</b>"
                   f"（手机也装 Tailscale 并登录同一账号）" if tailscale else "")
        self.address = QLabel(f"手机浏览器打开：<b>{lan}</b>{ts_line}<br>"
                              "页面上有二维码和安装包下载；App 里填地址和下面的令牌。")
        self.address.setWordWrap(True)
        self.address.setStyleSheet("color:#5d7690;font-size:12px;")
        layout.addWidget(self.address)

        self.qr = QLabel("二维码要等服务启动后才能生成")
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setFixedHeight(200)
        self.qr.setStyleSheet("color:#5d7690;font-size:12px;")
        layout.addWidget(self.qr)

        apk = apk_path()
        self.apk_hint = QLabel("安装包：已找到 mobile/build/deskpet-todo.apk" if apk
                               else "安装包：还没打包，先跑 mobile\\build.ps1")
        self.apk_hint.setStyleSheet(
            f"color:{'#1f8fa5' if apk else '#b42318'};font-size:12px;")
        layout.addWidget(self.apk_hint)

        self.error = QLabel("")
        self.error.setStyleSheet("color:#b42318;font-size:12px;")
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("primary")
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

        self._load_qr()

    def _load_qr(self):
        png = self.window_ref.lan_qr_png()
        if not png:
            self.qr.setText("二维码不可用，直接在手机浏览器里输地址")
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(png):
            self.qr.setPixmap(pixmap.scaled(190, 190, Qt.KeepAspectRatio, Qt.FastTransformation))

    def _regenerate(self):
        self.token = new_token()
        self.token_box.setText(self.token)

    def _save(self):
        try:
            port = int(self.port.text().strip())
            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            self.error.setText("端口要填 1024–65535 之间的数字")
            return
        self.accept()

    def value(self) -> LanSyncConfig:
        return LanSyncConfig(
            enabled=self.enabled.isChecked(),
            port=int(self.port.text().strip() or self.config.port),
            token=self.token,
            last_sync=self.config.last_sync,
            last_result=self.config.last_result,
        )
