"""Assignment-sync UI: the settings dialog, the QR login window, and the worker."""

from __future__ import annotations

import threading

import qrcode
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)

from app.chat_views import PANEL_STYLE
from core.assignments import AssignmentConfig, fetch_assignments
from core.assignments.yuketang import REGION_NAMES, REGIONS, request_qr, wait_for_login


def qr_pixmap(content: str, size: int = 260) -> QPixmap:
    """Render QR content without extra image dependencies."""
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=2)
    code.add_data(content)
    code.make(fit=True)
    matrix = code.get_matrix()
    side = len(matrix)
    image = QImage(side, side, QImage.Format_RGB32)
    image.fill(QColor("white"))
    dark = QColor("#132a56")
    for y, row in enumerate(matrix):
        for x, filled in enumerate(row):
            if filled:
                image.setPixelColor(x, y, dark)
    return QPixmap.fromImage(image.scaled(size, size, Qt.KeepAspectRatio, Qt.FastTransformation))


class SyncRunner(QObject):
    """One fetch on a worker thread; merging happens on the UI thread."""

    finished = Signal(object, list)   # [Assignment], [error text]

    def __init__(self, config: AssignmentConfig):
        super().__init__()
        self.config = config

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="desktop-pet-assignments").start()

    def _run(self):
        try:
            assignments, errors = fetch_assignments(self.config)
        except Exception as exc:
            assignments, errors = [], [str(exc)]
        self.finished.emit(assignments, errors)


class QrLoginDialog(QDialog):
    """Shows the 雨课堂 QR and waits for the phone to confirm it."""

    qr_ready = Signal(str)
    login_failed = Signal(str)
    logged_in = Signal(str)

    def __init__(self, region: str = "standard", parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setFixedSize(372, 452)
        self.region = region
        self.sessionid = ""
        self._cancelled = False

        outer = QVBoxLayout(self); outer.setContentsMargins(8, 8, 8, 8)
        panel = QWidget(); panel.setObjectName("panel"); panel.setStyleSheet(PANEL_STYLE)
        layout = QVBoxLayout(panel); layout.setContentsMargins(16, 14, 16, 14); layout.setSpacing(10)
        title = QLabel(f"扫码登录{REGION_NAMES.get(region, '雨课堂')}")
        title.setStyleSheet("font-size:15px;font-weight:600;color:#132a56;")
        self.qr = QLabel("正在获取二维码…")
        self.qr.setAlignment(Qt.AlignCenter); self.qr.setFixedSize(300, 300)
        self.qr.setStyleSheet("background:white;border:1px solid #b8d8e8;border-radius:6px;")
        self.status = QLabel("请用微信或雨课堂 App 扫码确认")
        self.status.setWordWrap(True); self.status.setStyleSheet("color:#5d7690;font-size:12px;")
        self.cancel = QPushButton("取消"); self.cancel.clicked.connect(self.reject)
        layout.addWidget(title); layout.addWidget(self.qr, 0, Qt.AlignCenter)
        layout.addWidget(self.status); layout.addWidget(self.cancel, 0, Qt.AlignRight)
        outer.addWidget(panel)

        self.qr_ready.connect(self._show_qr)
        self.login_failed.connect(self._show_error)
        self.logged_in.connect(self._success)
        threading.Thread(target=self._run, daemon=True, name="desktop-pet-ykt-qr").start()

    def _run(self):
        try:
            content, token = request_qr(self.region)
        except Exception as exc:
            self.login_failed.emit(str(exc))
            return
        self.qr_ready.emit(content)
        try:
            sessionid = wait_for_login(self.region, token, cancelled=lambda: self._cancelled)
        except Exception as exc:
            self.login_failed.emit(str(exc))
            return
        self.logged_in.emit(sessionid)

    def _show_qr(self, content: str):
        self.qr.setPixmap(qr_pixmap(content, 292))
        self.status.setText("请用微信或雨课堂 App 扫码确认")

    def _show_error(self, message: str):
        self.qr.setText("二维码不可用")
        self.status.setText(message)
        self.status.setStyleSheet("color:#b42318;font-size:12px;")

    def _success(self, sessionid: str):
        self.sessionid = sessionid
        self.accept()

    def reject(self):
        self._cancelled = True
        super().reject()

    def closeEvent(self, event):
        self._cancelled = True
        super().closeEvent(event)


class SyncSettingsDialog(QDialog):
    def __init__(self, config: AssignmentConfig, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True); self.setFixedSize(496, 402)
        self.sessionid = config.yuketang_sessionid

        outer = QVBoxLayout(self); outer.setContentsMargins(8, 8, 8, 8)
        panel = QWidget(); panel.setObjectName("panel"); panel.setStyleSheet(PANEL_STYLE)
        layout = QVBoxLayout(panel); layout.setContentsMargins(16, 13, 16, 13); layout.setSpacing(9)
        title = QLabel("作业同步设置")
        title.setStyleSheet("font-size:15px;font-weight:600;color:#132a56;")

        self.chaoxing = QCheckBox("学习通"); self.chaoxing.setChecked(config.chaoxing_enabled)
        self.chaoxing_user = QLineEdit(config.chaoxing_user)
        self.chaoxing_user.setPlaceholderText("手机号（不是学号）")
        self.chaoxing_password = QLineEdit(config.chaoxing_password)
        self.chaoxing_password.setEchoMode(QLineEdit.Password)
        self.chaoxing_password.setPlaceholderText("密码")
        form = QFormLayout(); form.setHorizontalSpacing(10); form.setVerticalSpacing(7)
        form.addRow(self.chaoxing); form.addRow("手机号", self.chaoxing_user)
        form.addRow("密码", self.chaoxing_password)

        self.yuketang = QCheckBox("雨课堂"); self.yuketang.setChecked(config.yuketang_enabled)
        self.region = QComboBox()
        for key, name in REGION_NAMES.items():
            self.region.addItem(name, key)
        self.region.setCurrentIndex(max(0, self.region.findData(config.yuketang_region)))
        self.login_state = QLabel("已登录，会话失效时请重新扫码" if self.sessionid else "未登录")
        self.login_state.setStyleSheet("color:#5d7690;font-size:12px;")
        self.scan = QPushButton("扫码登录")
        self.scan.clicked.connect(self._scan)
        ykt_row = QHBoxLayout(); ykt_row.addWidget(self.login_state, 1); ykt_row.addWidget(self.scan)
        form.addRow(self.yuketang); form.addRow("区域", self.region); form.addRow("登录状态", ykt_row)

        self.auto_sync = QCheckBox("开机后台同步：每 2 小时检查一次")
        self.auto_sync.setChecked(config.auto_sync)
        hint = QLabel("只读查询，不会提交作业或签到；密码和登录状态只保存在本机并加密")
        hint.setWordWrap(True); hint.setStyleSheet("color:#5d7690;font-size:11px;")
        self.error = QLabel(""); self.error.setStyleSheet("color:#b42318;")
        buttons = QHBoxLayout(); buttons.addStretch()
        cancel = QPushButton("取消"); cancel.clicked.connect(self.reject)
        save = QPushButton("保存"); save.setObjectName("primary"); save.clicked.connect(self._save)
        buttons.addWidget(cancel); buttons.addWidget(save)

        layout.addWidget(title); layout.addLayout(form); layout.addWidget(self.auto_sync)
        layout.addWidget(hint); layout.addWidget(self.error); layout.addLayout(buttons)
        outer.addWidget(panel)

    def _scan(self):
        dialog = QrLoginDialog(self.region.currentData(), self)
        if dialog.exec() == QDialog.Accepted and dialog.sessionid:
            self.sessionid = dialog.sessionid
            self.login_state.setText("已登录，会话失效时请重新扫码")
            self.login_state.setStyleSheet("color:#1f8fa5;font-size:12px;")

    def _save(self):
        if self.chaoxing.isChecked() and not (self.chaoxing_user.text().strip() and self.chaoxing_password.text()):
            self.error.setText("学习通需要填写手机号和密码")
            return
        if self.yuketang.isChecked() and not self.sessionid:
            self.error.setText("雨课堂需要先扫码登录")
            return
        self.accept()

    def value(self) -> AssignmentConfig:
        return AssignmentConfig(
            chaoxing_enabled=self.chaoxing.isChecked(),
            chaoxing_user=self.chaoxing_user.text().strip(),
            chaoxing_password=self.chaoxing_password.text(),
            yuketang_enabled=self.yuketang.isChecked(),
            yuketang_region=self.region.currentData(),
            yuketang_sessionid=self.sessionid,
            auto_sync=self.auto_sync.isChecked(),
        )
