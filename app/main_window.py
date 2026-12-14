from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import QEvent, QPoint, QTimer, Qt
from PySide6.QtGui import QAction, QCursor, QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon, QWidget
from app.balance_views import BalanceBubble, BalanceRunner
from app.character import CharacterWidget, asset_path
from app.chat_views import ActionChooser, ApiConfigDialog, ChatInputPanel, ChatRunner, SpeechBubble, _model_can_see_images
from app.global_hotkey import GlobalVisibilityHotkey
from app.lan_sync_views import LanSyncBridge, LanSyncSettingsDialog
from app.sync_views import SyncRunner, SyncSettingsDialog
from app.task_views import TaskEditor, TaskList
from app.taskbar_band import QuickAdd, TaskBarBand
from core.animation import AnimationStateMachine, PetState
from core.assignments import AssignmentStore, merge_into_tasks
from core.chat import ChatConfigStore, ChatMemory
from core.character_pack import CharacterPack, discover_character_packs, write_workshop_template
from core.diagnostics import log_line
from core.interaction import classify_press
from core.lan_sync import (LanSyncServer, LanSyncStore, build_response, local_ip,
                           merge_phone_payload, now_ms)
from core.models import Task, clamp_priority, sorted_tasks
from core.positioning import Rect, fit_overlay_position, restore_position
from core.runtime_guard import cleanup_stale_extractions
from core.single_instance import (SingleInstanceGuard, create_show_request_event,
                                  request_show_existing, take_show_request)
from core.store import DataStore


# A hover shows the last value instantly and re-queries in the background, so this
# only caps how often a burst of hovers can hit the API. The official balance moves
# within seconds, and a long cache made the bubble disagree with the console.
BALANCE_TTL_SECONDS = 20

# The user asked for a check every two hours while the PC is on; the first check
# runs right after login/start so a reboot does not wait two hours for news.
SYNC_INTERVAL_MS = 2 * 60 * 60 * 1000
SYNC_START_DELAY_MS = 3_000
SYNC_RETRY_DELAY_MS = 90_000


class PetWindow(QWidget):
    """Non-activating transparent shell; child overlays live in separate Tool windows."""
    def __init__(self, store: DataStore | None = None, startup_launch: bool = False):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground); self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.store = store or DataStore(); self.tasks, self.settings = self.store.load()
        # A Windows logon launch must always make the pet visible. Hidden state
        # is still persisted for ordinary manual restarts.
        if startup_launch:
            self.settings["hidden"] = False
        self.chat_config_store = ChatConfigStore(self.store.data_dir); self.chat_config = self.chat_config_store.load()
        self.assignment_store = AssignmentStore(self.store.data_dir)
        self.assignment_config, self.assignment_state = self.assignment_store.load()
        self.lan_store = LanSyncStore(self.store.data_dir)
        self.lan_config = self.lan_store.load()
        self.tombstones = self.lan_store.load_tombstones()
        self._prune_tombstones()
        self.lan_bridge = LanSyncBridge(self)
        self.lan_server = LanSyncServer(
            self.lan_config, self.lan_bridge.request, self._phone_snapshot,
            lambda: len(self.tasks))
        self.sync_runner = None
        self._sync_manual = False
        self._startup_retry_used = False
        self.sync_timer = QTimer(self); self.sync_timer.setInterval(SYNC_INTERVAL_MS)
        self.sync_timer.timeout.connect(lambda: self.sync_assignments(manual=False))
        self.chat_memory = ChatMemory(self.store.data_dir); self.chat_active = False; self.chat_runner = None; self.chat_received = False; self._previous_turn_had_images = False
        self.character_roots = self._character_roots()
        self.character_packs = self._discover_character_packs()
        selected_pack = self.character_packs.get(self.settings.get("character_id"), self._default_character_pack())
        self.machine = AnimationStateMachine(); self.character = CharacterWidget(self, selected_pack); self.setFixedSize(*self.character.SIZE); self.character.installEventFilter(self)
        self.character.hovered.connect(self._hovered); self.list = TaskList(); self.editor = TaskEditor()
        self.chooser = ActionChooser(); self.chat_input = ChatInputPanel(); self.bubble = SpeechBubble()
        self.balance_bubble = BalanceBubble(); self.balance = None; self.balance_error = ""; self.balance_fetched_at = 0.0; self.balance_runner = None
        self.list.edit_requested.connect(self.edit_task); self.list.delete_requested.connect(self.delete_task); self.list.complete_requested.connect(self.complete_task)
        self.editor.saved.connect(self.save_editor); self.editor.validation_failed.connect(lambda: self.character.play_once("failed")); self.list.activity.connect(self._schedule_hide); self.editor.activity.connect(self._schedule_hide)
        self.chooser.chat_selected.connect(self.open_chat); self.chooser.task_selected.connect(self.open_new); self.chooser.activity.connect(self._schedule_hide)
        self.chat_input.send_requested.connect(self.send_chat); self.chat_input.close_requested.connect(self.end_chat); self.chat_input.activity.connect(self._schedule_hide)
        self.bubble.escape_pressed.connect(self._bubble_escape)
        # Attaching an image grows the input panel; keep it anchored to the pet.
        self.chat_input.height_changed.connect(lambda: self._move_near_pet(self.chat_input) if self.chat_input.isVisible() else None)
        self.press_at = 0; self.press_pos = QPoint(); self.long_started = False; self.drag_offset = QPoint(); self.panel_offsets = []
        self.long_press_timer = QTimer(self); self.long_press_timer.setSingleShot(True); self.long_press_timer.timeout.connect(self._begin_long_press)
        self.hide_timer = QTimer(self); self.hide_timer.setSingleShot(True); self.hide_timer.timeout.connect(self._hide_overlays_if_outside)
        self.tick_timer = QTimer(self); self.tick_timer.timeout.connect(self._tick); self.tick_timer.start(250)
        self.band = TaskBarBand()
        self.quick = QuickAdd()
        self.band.add_requested.connect(self._band_add)
        self.band.show_pet_requested.connect(self.show_all)
        self.band.sync_requested.connect(self.show_sync_address)
        self.band.settings_requested.connect(self.configure_lan_sync)
        self.band.hide_requested.connect(lambda: self.toggle_band(False))
        self.quick.submitted.connect(self._quick_submitted)
        self.band_timer = QTimer(self); self.band_timer.setInterval(30_000)
        self.band_timer.timeout.connect(self._refresh_band); self.band_timer.start()
        self._restore_position(); self._create_tray(); self.refresh()
        # Off by default: the phone pins the next task in its notification shade,
        # and on the desktop the strip only competed with the pet's own panels.
        if self.settings.get("band_visible", False):
            self.band.place(); self.band.show()
        self._start_lan_sync()
        if self.assignment_config.auto_sync:
            self.sync_timer.start()
            QTimer.singleShot(SYNC_START_DELAY_MS, self._initial_sync)
        if startup_launch:
            self._save()
        if self.settings.get("autostart"):
            # Refresh the command after executable moves or product renames.
            self.settings["autostart"] = self._set_autostart(True)
            self.autostart_action.setChecked(self.settings["autostart"])
            self._save()
        QApplication.instance().installEventFilter(self)
        if self.settings.get("hidden"): self.hide_all()
        else: self.show()

    def _create_tray(self):
        self.app_icon = QIcon(str(asset_path("assets/app-icon.png")))
        self.setWindowIcon(self.app_icon)
        self.tray = QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip("待办桌宠\nCtrl+Shift+Z 显示/隐藏")
        menu = QMenu()
        self.sync_now_action = QAction("立即同步", self)
        self.sync_now_action.triggered.connect(lambda: self.sync_assignments(manual=True))
        self.resync_action = QAction("重新同步（恢复已删除的作业）", self)
        self.resync_action.triggered.connect(self.resync_all)
        self.auto_sync_action = QAction("自动同步（每 2 小时）", self)
        self.auto_sync_action.setCheckable(True); self.auto_sync_action.setChecked(self.assignment_config.auto_sync)
        self.auto_sync_action.triggered.connect(self.toggle_auto_sync)
        self.sync_settings_action = QAction("同步设置…", self)
        self.sync_settings_action.triggered.connect(self.configure_assignment_sync)
        self.last_sync_action = QAction("尚未同步", self); self.last_sync_action.setEnabled(False)
        self._update_sync_status()
        self.hide_action = QAction("隐藏桌宠", menu); self.hide_action.setCheckable(True); self.hide_action.triggered.connect(self.toggle_hidden)
        self.autostart_action = QAction("开机自启", menu); self.autostart_action.setCheckable(True); self.autostart_action.triggered.connect(self.toggle_autostart)
        api_action = QAction("配置聊天 API", menu); api_action.triggered.connect(self.configure_chat_api)
        self.lan_action = QAction("手机同步…", menu); self.lan_action.triggered.connect(self.configure_lan_sync)
        self.band_action = QAction("显示任务栏条", menu); self.band_action.setCheckable(True)
        self.band_action.setChecked(bool(self.settings.get("band_visible", False))); self.band_action.triggered.connect(self.toggle_band)
        self.character_menu = QMenu("创意工坊", menu)
        self._populate_character_menu()
        exit_action = QAction("退出", menu); exit_action.triggered.connect(self.quit)
        self.bring_back_action = QAction("把桌宠拉回来", menu)
        self.bring_back_action.triggered.connect(self.bring_pet_back)
        menu.addAction(self.bring_back_action)
        menu.addAction(self.hide_action); menu.addAction(api_action); menu.addMenu(self._make_sync_menu(menu)); menu.addSeparator(); menu.addAction(self.band_action); menu.addAction(self.lan_action); menu.addSeparator(); menu.addAction(self.autostart_action); menu.addSeparator(); menu.addMenu(self.character_menu); menu.addSeparator(); menu.addAction(exit_action)
        self.tray.setContextMenu(menu); self.tray.activated.connect(lambda reason: self.toggle_hidden() if reason == QSystemTrayIcon.DoubleClick else None)
        self.hide_action.setChecked(bool(self.settings.get("hidden"))); self.autostart_action.setChecked(bool(self.settings.get("autostart"))); self.tray.show()

        self.pet_menu = QMenu()
        hide_pet = self.pet_menu.addAction("隐藏桌宠"); hide_pet.triggered.connect(self.hide_all)
        configure = self.pet_menu.addAction("配置聊天 API"); configure.triggered.connect(self.configure_chat_api)
        self.pet_menu.addMenu(self._make_sync_menu(self.pet_menu))
        self.pet_menu.addSeparator()
        bring_back = self.pet_menu.addAction("把桌宠拉回来")
        bring_back.triggered.connect(self.bring_pet_back)
        quit_pet = self.pet_menu.addAction("退出"); quit_pet.triggered.connect(self.quit)

    def _make_sync_menu(self, parent) -> QMenu:
        menu = QMenu("作业同步", parent)
        menu.addAction(self.sync_now_action)
        menu.addAction(self.resync_action)
        menu.addAction(self.auto_sync_action)
        menu.addSeparator()
        menu.addAction(self.sync_settings_action)
        menu.addSeparator()
        menu.addAction(self.last_sync_action)
        return menu

    def _character_roots(self) -> list[Path]:
        app_root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        return [self.store.data_dir / "characters", app_root / "characters"]

    def _default_character_pack(self) -> CharacterPack:
        return CharacterPack.from_file(Path(__file__).resolve().parents[1] / "assets" / "character.json")

    def _discover_character_packs(self) -> dict[str, CharacterPack]:
        packs = {self._default_character_pack().id: self._default_character_pack()}
        for pack in discover_character_packs(self.character_roots):
            packs.setdefault(pack.id, pack)
        return packs

    def _populate_character_menu(self):
        self.character_menu.clear()
        selected = self.character.pack.id if hasattr(self, "character") else self.settings.get("character_id")
        for pack_id, pack in self.character_packs.items():
            action = QAction(pack.name, self.character_menu); action.setCheckable(True); action.setChecked(pack_id == selected)
            action.triggered.connect(lambda checked=False, value=pack_id: self.switch_character(value))
            self.character_menu.addAction(action)
        open_folder = QAction("打开角色目录", self.character_menu); open_folder.triggered.connect(self.open_character_folder)
        self.character_menu.addSeparator(); self.character_menu.addAction(open_folder)

    def open_character_folder(self):
        folder = self.character_roots[0]; write_workshop_template(folder)
        if sys.platform == "win32":
            os.startfile(str(folder))

    def switch_character(self, pack_id: str):
        pack = self.character_packs.get(pack_id)
        if pack is None or pack.id == self.character.pack.id:
            return
        old_pos = self.pos()
        try:
            self.hide_overlays(); self.character.load_pack(pack); self.setFixedSize(*pack.size); self.move(old_pos)
        except (OSError, ValueError, RuntimeError) as exc:
            self.tray.showMessage("角色加载失败", str(exc), QSystemTrayIcon.Warning, 3500)
            return
        self.settings["character_id"] = pack.id; self._save(); self._populate_character_menu()

    def _restore_position(self):
        screens = [Rect(s.availableGeometry().x(), s.availableGeometry().y(), s.availableGeometry().width(), s.availableGeometry().height()) for s in QApplication.screens()]
        x, y = restore_position(self.settings.get("pet_position"), screens, (self.width(), self.height()))
        self.move(self._clamp_pet(QPoint(x, y)))

    def _screen_for(self, point: QPoint):
        """The screen to keep the pet on: the one under the cursor, else its own."""
        screen = QApplication.screenAt(point)
        if screen is None:
            screen = QApplication.screenAt(self.geometry().center())
        return screen or QApplication.primaryScreen()

    def _clamp_pet(self, point: QPoint) -> QPoint:
        """Never let the window leave a display's work area."""
        screen = self._screen_for(point)
        if screen is None:
            return point
        area = screen.availableGeometry()
        x = max(area.x(), min(point.x(), area.x() + area.width() - self.width()))
        y = max(area.y(), min(point.y(), area.y() + area.height() - self.height()))
        return QPoint(x, y)

    def bring_pet_back(self):
        """Rescue hatch when it is already somewhere unusable."""
        screen = QApplication.primaryScreen()
        area = screen.availableGeometry() if screen else None
        x = (area.x() + (area.width() - self.width()) // 2) if area else 100
        y = (area.y() + (area.height() - self.height()) // 2) if area else 100
        self.move(x, y)
        self.show_all()
        self.settings["pet_position"] = [self.x(), self.y()]
        self._save()
        self.tray.showMessage("桌宠已回到主屏幕", "拖到屏幕边缘也不会再跑出去。",
                              QSystemTrayIcon.Information, 3000)

    def _screen_rect(self, point: QPoint | None = None) -> Rect:
        target = point or self.geometry().center()
        screen = QApplication.screenAt(target) or QApplication.primaryScreen()
        geometry = screen.availableGeometry()
        return Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())

    def _move_visible(self, widget: QWidget, x: int, y: int, screen: Rect | None = None):
        widget.move(*fit_overlay_position((x, y), (widget.width(), widget.height()), screen or self._screen_rect()))

    def _move_near_pet(self, widget: QWidget):
        screen = self._screen_rect()
        x = self.x() + self.width() // 2 - widget.width() // 2
        y = self.y() + self.height() - 5
        if y + widget.height() > screen.y + screen.height - 8:
            y = self.y() - widget.height() + 5
        self._move_visible(widget, x, y, screen)

    def _save(self):
        try:
            self.store.save(self.tasks, self.settings)
        except OSError as exc:
            # A failed save must never stop the pet from starting or running.
            log_line(f"保存数据失败（{exc}），本次修改不会被记住。")
    def refresh(self):
        self.list.set_tasks(sorted_tasks(self.tasks))
        self._refresh_band()

    def eventFilter(self, watched, event):
        if watched is self.character:
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.RightButton:
                self.long_press_timer.stop(); self.press_at = 0; return True
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.RightButton:
                # A chat session outlives its context menu: closing it here would end the chat.
                if not self.chat_active: self.hide_overlays()
                self.pet_menu.exec(event.globalPosition().toPoint()); return True
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.press_at = time.monotonic_ns() // 1_000_000; self.press_pos = event.globalPosition().toPoint(); self.long_started = False; self.long_press_timer.start(200)
                if not self.chat_active: self.hide_overlays(); self._interact()
                return True
            if event.type() == QEvent.MouseMove and self.press_at:
                if not (event.buttons() & Qt.LeftButton):
                    # The release never arrived (a tray balloon from the assignment
                    # sync can eat it). Without this the next hover drags the pet
                    # to the cursor - "碰它一下就跳很远".
                    self._abandon_press()
                    return False
                now = time.monotonic_ns() // 1_000_000
                distance = (event.globalPosition().toPoint() - self.press_pos).manhattanLength()
                if not self.long_started and (now - self.press_at >= 200 or distance >= 6): self._begin_long_press()
                if self.long_started:
                    target = self._clamp_pet(event.globalPosition().toPoint() - self.drag_offset)
                    before = self.pos(); self.move(target)
                    # Chatting keeps its pose: the pet slides without the running animation.
                    if not self.chat_active:
                        if target.x() < before.x(): self.character.force_state("running_left")
                        elif target.x() > before.x(): self.character.force_state("running_right")
                    self._follow_panels(self.x() - before.x(), self.y() - before.y()); return True
            if event.type() == QEvent.Leave and self.press_at and not self.long_started:
                # A press that ended outside the character must not linger either.
                self._abandon_press()
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                now = time.monotonic_ns() // 1_000_000; distance = (event.globalPosition().toPoint() - self.press_pos).manhattanLength(); result = classify_press(now - self.press_at, distance, self.long_started)
                self.press_at = 0; self.long_press_timer.stop()
                if result.kind == "click" and not self.chat_active: self.open_mode_chooser()
                if result.kind == "drag":
                    if not self.chat_active:
                        self.machine.drag(False, now); self.character.force_state("idle")
                    self.settings["pet_position"] = [self.x(), self.y()]; self._save()
                return True
        return super().eventFilter(watched, event)

    def _abandon_press(self):
        """Forget a press whose release we never saw."""
        now = time.monotonic_ns() // 1_000_000
        self.press_at = 0
        self.long_press_timer.stop()
        if self.long_started:
            self.long_started = False
            if not self.chat_active:
                self.machine.drag(False, now)
                self.character.force_state("idle")
            self.settings["pet_position"] = [self.x(), self.y()]
            self._save()

    def _begin_long_press(self):
        if not self.press_at or self.long_started: return
        # Anchor the drag to where the press landed, not to the live pointer: the
        # two agree in normal use, and the press point is the honest reference.
        self.long_started = True; self.drag_offset = self.press_pos - self.pos()
        self._begin_panel_follow()
        if self.chat_active: return
        self.machine.drag(True, time.monotonic_ns() // 1_000_000)
        # Directional running starts on the first actual move; the pressed pet
        # remains standing while the pointer has not moved yet.
        self.character.force_state("idle")

    def _begin_panel_follow(self):
        """Freeze where the open panels sit relative to the pet, so the whole ui
        can travel with it instead of being left behind."""
        self.panel_offsets = [(widget, widget.x() - self.x(), widget.y() - self.y())
                              for widget in (self.list, self.editor, self.chooser, self.chat_input)
                              if widget.isVisible()]

    def _follow_panels(self, dx: int, dy: int):
        screen = self._screen_rect()
        for widget, offset_x, offset_y in self.panel_offsets:
            if widget.isVisible(): self._move_visible(widget, self.x() + offset_x, self.y() + offset_y, screen)
        self.bubble.nudge(dx, dy)
        if self.balance_bubble.isVisible(): self._place_balance_bubble()

    def _hovered(self, inside: bool):
        self._interact()
        if inside and not any((self.editor.isVisible(), self.chooser.isVisible(), self.chat_active)):
            self.show_list(); self.show_balance()
        elif not inside: self._schedule_hide()

    def show_balance(self):
        """Show the cached balance at once, then refresh it when it is stale."""
        if self.editor.isVisible() or self.chooser.isVisible() or self.chat_active or self.settings.get("hidden"): return
        if self.balance is None and not self.balance_error: self.balance_bubble.show_loading()
        else: self.balance_bubble.set_balance(self.balance, self.balance_error)
        self._place_balance_bubble(); self.balance_bubble.show(); self.balance_bubble.raise_()
        self.refresh_balance_if_stale()

    def refresh_balance_if_stale(self, force: bool = False):
        if self.balance_runner is not None: return
        fresh = (self.balance is not None or self.balance_error) and (time.monotonic() - self.balance_fetched_at) < BALANCE_TTL_SECONDS
        if fresh and not force: return
        self.balance_runner = BalanceRunner(self.chat_config_store.load())
        self.balance_runner.loaded.connect(self._balance_loaded); self.balance_runner.start()

    def _balance_loaded(self, balance, error):
        self.balance_runner = None; self.balance = balance; self.balance_error = error
        self.balance_fetched_at = time.monotonic()
        if not self.balance_bubble.isVisible(): return
        self.balance_bubble.set_balance(balance, error); self._place_balance_bubble()

    def _place_balance_bubble(self):
        screen = self._screen_rect()
        pet = Rect(self.x(), self.y(), self.width(), self.height())
        blocked = [Rect(self.list.x(), self.list.y(), self.list.width(), self.list.height())] if self.list.isVisible() else []
        self.balance_bubble.place(pet, screen, blocked)

    def _interact(self):
        self.machine.interact(time.monotonic_ns() // 1_000_000)
        if self.machine.state == PetState.WAKING: self.character.play_once("waking")
        else: self.character.set_state("idle")
    def _tick(self):
        # Keep a displayed balance current even while the pointer rests on the pet.
        if self.balance_bubble.isVisible(): self.refresh_balance_if_stale()
        if self.character.transient: return
        now = time.monotonic_ns() // 1_000_000
        if any((self.editor.isVisible(), self.list.isVisible(), self.chooser.isVisible(), self.chat_active)):
            self.machine.interact(now)
            return
        state = self.machine.tick(now)
        self.character.set_state("sleeping" if state == PetState.SLEEPING else "idle")

    def show_list(self):
        if not self.tasks or self.editor.isVisible() or self.chooser.isVisible() or self.chat_active or self.settings.get("hidden"): return
        # First row center (6 + 5 + 17) aligns with the current pet's center.
        screen = self._screen_rect(); x = self.x() - self.list.width() + 8
        if x < screen.x + 8:
            x = self.x() + self.width() - 8
        self._move_visible(self.list, x, self.y() + self.height() // 2 - 28, screen)
        self.list.show(); self.character.set_state("review")

    def open_mode_chooser(self):
        self.hide_overlays(); self._interact()
        self._move_near_pet(self.chooser)
        self.chooser.show(); self.chooser.raise_(); self.character.play_once("waving")

    def open_new(self):
        self.chooser.hide(); self.list.hide(); self._interact(); self.editor.open_task(); self._move_near_pet(self.editor); self.character.set_state("waiting")

    def edit_task(self, task_id: str):
        task = next((t for t in self.tasks if t.id == task_id), None)
        if task: self.list.hide(); self.chooser.hide(); self.editor.open_task(task); self._move_near_pet(self.editor); self.character.set_state("review")

    def open_chat(self):
        self.chooser.hide()
        self.chat_config = self.chat_config_store.load()
        if not self.chat_config.configured:
            QMessageBox.information(self, "聊天 API 未配置", "当前没有保存有效的 API Key，请先完成聊天 API 配置。")
            if not self.configure_chat_api():
                self.character.force_state("idle")
                return
            self.chat_config = self.chat_config_store.load()
        self.list.hide(); self.editor.hide(); self.chat_active = True; self._interact()
        self._move_near_pet(self.chat_input)
        self.chat_input.set_busy(self.chat_runner is not None); self.chat_input.open_panel(); self.character.set_state("waiting")

    def send_chat(self, text: str, images=None):
        if self.chat_runner is not None:
            return
        self.chat_config = self.chat_config_store.load()
        if not self.chat_config.configured:
            self.chat_input.set_busy(False); self.end_chat()
            QMessageBox.information(self, "聊天 API 未配置", "请先右键桌宠，选择“配置聊天 API”。")
            return
        images = list(images or [])
        if images and not _model_can_see_images(self.chat_config.model):
            # deepseek-v4-pro silently drops image blocks; never lose the input.
            self.chat_input.restore(text, images)
            self.bubble.begin(self._bubble_anchor())
            self.bubble.show_error(f"当前模型（{self.chat_config.model}）不支持图片识别："
                                   "请到“配置聊天 API”改用 deepseek-flash。")
            return
        messages = self.chat_memory.messages_for(text or "[图片]")
        if not images and self._previous_turn_had_images:
            # The image only rode along with its own turn; say so instead of
            # letting the model pretend it can still see it.
            messages = messages[:-1] + [{"role": "system", "content": "上一轮用户发送过图片，但本次请求没有附带原图；如果用户追问图片内容，请说明需要重新发送图片。"}, messages[-1]]
        self._previous_turn_had_images = bool(images)
        # Images ride along with this request only; the history keeps a placeholder.
        history_text = text if not images else (text + "（含图片）" if text else "[图片]")
        self.chat_memory.append("user", history_text)
        self.chat_received = False; self.chat_input.set_busy(True)
        self.bubble.begin(self._bubble_anchor()); self.bubble.start_thinking()
        runner = ChatRunner(self.chat_config, messages, images=images); self.chat_runner = runner
        runner.chunk.connect(lambda chunk, current=runner: self._chat_chunk(current, chunk))
        runner.thinking.connect(lambda text, current=runner: self._chat_thinking(current, text))
        runner.finished.connect(lambda answer, current=runner: self._chat_finished(current, answer))
        runner.failed.connect(lambda message, current=runner: self._chat_failed(current, message))
        runner.start()

    def _chat_thinking(self, runner: ChatRunner, text: str):
        if runner is not self.chat_runner or not self.chat_active:
            return
        self.bubble.thinking_chunk(text)

    def _chat_chunk(self, runner: ChatRunner, chunk: str):
        if runner is not self.chat_runner or not self.chat_active:
            return
        # No reset here: send_chat() already cleared the bubble for this turn, and
        # enqueue() is what switches the panel from thinking to the answer. A second
        # begin() would only clear an empty buffer and made the order hard to read.
        self.chat_received = True
        self.bubble.enqueue(chunk)

    def _chat_finished(self, runner: ChatRunner, answer: str):
        if runner is not self.chat_runner:
            return
        self.chat_memory.append("assistant", answer); self.chat_runner = None
        # A reader who clicked the answer keeps its focus; otherwise hand typing back.
        self.chat_input.set_busy(False, refocus=not self.bubble.isActiveWindow())
        if self.chat_active and not self.chat_received:
            self.bubble.begin(self._bubble_anchor()); self.bubble.enqueue(answer)
        if self.chat_active:
            self.bubble.finalize()

    def _chat_failed(self, runner: ChatRunner, message: str):
        if runner is not self.chat_runner:
            return
        self.chat_runner = None; self.chat_input.set_busy(False)
        if self.chat_active:
            self.bubble.begin(self._bubble_anchor()); self.bubble.show_error(message)

    def _bubble_anchor(self) -> QPoint:
        return QPoint(self.x() + self.width() - 8, self.y() + 24)

    def _inside_chat_widget(self, watched) -> bool:
        return isinstance(watched, QWidget) and (
            watched in {self.chat_input, self.bubble}
            or self.chat_input.isAncestorOf(watched)
            or self.bubble.isAncestorOf(watched)
        )

    def end_chat(self):
        self.chat_active = False
        if self.chat_runner is not None:
            self.chat_runner.cancel(); self.chat_runner = None
        self.chat_input.hide(); self.chat_input.set_busy(False); self.bubble.stop_thinking(); self.bubble.hide(); self.bubble.reveal_timer.stop()
        self.character.force_state("idle")

    def _bubble_escape(self):
        """Esc on the answer hands typing back to the chat box instead of ending chat."""
        if self.chat_active:
            self.chat_input.focus_input()

    def configure_chat_api(self):
        dialog = ApiConfigDialog(self.chat_config_store.load(), self)
        cursor = QCursor.pos(); self._move_visible(dialog, cursor.x() - dialog.width() // 2, cursor.y() - 30, self._screen_rect(cursor))
        if dialog.exec() == ApiConfigDialog.Accepted:
            self.chat_config = dialog.value(); self.chat_config_store.save(self.chat_config)
            # A new key must show up on the next hover, not in 5 minutes.
            self.balance = None; self.balance_error = ""; self.balance_fetched_at = 0.0
            self.tray.showMessage("聊天 API", "配置已保存，可以开始聊天。", QSystemTrayIcon.Information, 2500)
            return True
        return False

    def _initial_sync(self):
        if self.assignment_config.auto_sync and self.assignment_config.configured:
            self.sync_assignments(manual=False)

    def sync_assignments(self, manual: bool = True):
        if self.sync_runner is not None:
            return
        if not self.assignment_config.configured:
            if manual and self.configure_assignment_sync():
                self.sync_assignments(manual=True)
            return
        self.sync_runner = SyncRunner(self.assignment_config)
        self.sync_runner.finished.connect(self._sync_finished)
        self._sync_manual = manual
        self.sync_runner.start()
        if manual:
            self.tray.showMessage("作业同步", "正在检查学习通和雨课堂…", QSystemTrayIcon.Information, 1500)

    def resync_all(self):
        """Forget which assignments were already placed, so deleted ones return."""
        self.assignment_state.known = []
        self._save_assignment_config()
        self.sync_assignments(manual=True)

    def _sync_finished(self, assignments, errors):
        self.sync_runner = None
        report = merge_into_tasks(self.tasks, assignments, self.assignment_state)
        report.errors = list(errors)
        self.assignment_state.last_sync = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.assignment_state.last_result = report.summary()
        self.refresh(); self._save(); self._save_assignment_config(); self._update_sync_status()
        if report.added or report.updated or errors:
            icon = QSystemTrayIcon.Warning if errors else QSystemTrayIcon.Information
            self.tray.showMessage("作业同步", report.summary(), icon, 5000)
        self._drop_dead_yuketang_session(errors)
        if errors and not self._sync_manual and not self._startup_retry_used:
            # Login/network can still be waking up right after Windows logon.
            self._startup_retry_used = True
            QTimer.singleShot(SYNC_RETRY_DELAY_MS, lambda: self.sync_assignments(manual=False))
        log_line("作业同步：" + report.summary() + (f"（跳过 {report.skipped}）" if report.skipped else ""))

    def _drop_dead_yuketang_session(self, errors: list[str]) -> None:
        """Stop claiming 雨课堂 is logged in once the server says otherwise."""
        if not self.assignment_config.yuketang_sessionid:
            return
        expired = any("雨课堂" in str(error) and "登录已失效" in str(error) for error in errors)
        if not expired:
            return
        self.assignment_config.yuketang_sessionid = ""
        self.assignment_config.yuketang_enabled = False
        self._save_assignment_config()
        self.tray.showMessage("雨课堂登录已失效",
                              "已标记为未登录。右键「作业同步」→「同步设置」重新扫码。",
                              QSystemTrayIcon.Warning, 8000)
        log_line("雨课堂会话失效，已清除本地 sessionid")

    def toggle_auto_sync(self, enabled: bool):
        self.assignment_config.auto_sync = bool(enabled)
        if enabled:
            self.sync_timer.start()
            self.tray.showMessage("作业同步", "已开启：每 2 小时检查一次，电脑开机后约 1 分钟先查一次。", QSystemTrayIcon.Information, 4000)
        else:
            self.sync_timer.stop()
            self.tray.showMessage("作业同步", "已关闭自动同步，右键仍可手动同步。", QSystemTrayIcon.Information, 3000)
        self._save_assignment_config()
        self.auto_sync_action.setChecked(self.assignment_config.auto_sync)
        self._update_sync_status()

    def configure_assignment_sync(self) -> bool:
        dialog = SyncSettingsDialog(self.assignment_config, self)
        cursor = QCursor.pos()
        self._move_visible(dialog, cursor.x() - dialog.width() // 2, cursor.y() - 40, self._screen_rect(cursor))
        if dialog.exec() != SyncSettingsDialog.Accepted:
            return False
        self.assignment_config = dialog.value()
        self._save_assignment_config()
        self.auto_sync_action.setChecked(self.assignment_config.auto_sync)
        if self.assignment_config.auto_sync:
            self.sync_timer.start()
        else:
            self.sync_timer.stop()
        self._update_sync_status()
        self.tray.showMessage("作业同步", "设置已保存。", QSystemTrayIcon.Information, 2500)
        if self.assignment_config.configured:
            self.sync_assignments(manual=True)
        return True

    def _save_assignment_config(self):
        try:
            self.assignment_store.save(self.assignment_config, self.assignment_state)
        except OSError as exc:
            log_line(f"保存作业同步设置失败（{exc}）")

    def _update_sync_status(self):
        if not hasattr(self, "last_sync_action"):
            return
        self.last_sync_action.setText(
            f"上次同步：{self.assignment_state.last_sync}" if self.assignment_state.last_sync else "尚未同步")

    # ------------------------------------------------------- phone (LAN) sync
    def _prune_tombstones(self):
        cutoff = now_ms() - 30 * 24 * 3600 * 1000
        self.tombstones = {key: value for key, value in self.tombstones.items()
                           if value >= cutoff}

    def _start_lan_sync(self):
        if not self.lan_config.enabled:
            return
        if self.lan_server.start():
            log_line(f"手机同步已启动：http://{local_ip()}:{self.lan_config.port}/")
        else:
            log_line("手机同步启动失败：" + self.lan_server.error)

    def _save_lan_sync(self):
        try:
            self.lan_store.save(self.lan_config, self.tombstones)
        except OSError as exc:
            log_line(f"保存手机同步设置失败（{exc}）")

    def _phone_snapshot(self):
        return build_response(self.tasks, self.tombstones)

    def handle_phone_sync(self, payload: dict) -> dict:
        """Runs on the UI thread (through LanSyncBridge), so Qt state is safe."""
        tasks, tombstones, report = merge_phone_payload(self.tasks, self.tombstones, payload)
        self.tasks[:] = tasks
        self.tombstones = tombstones
        self.lan_config.last_sync = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.lan_config.last_result = report.summary()
        self.refresh(); self._save(); self._save_lan_sync()
        log_line("手机同步：" + report.summary())
        if report.added or report.updated or report.removed:
            self.tray.showMessage("手机同步", report.summary(),
                                  QSystemTrayIcon.Information, 3000)
        return build_response(self.tasks, self.tombstones)

    def show_sync_address(self):
        address = f"http://{local_ip()}:{self.lan_config.port}/"
        self.tray.showMessage("手机同步", f"手机浏览器打开 {address}",
                              QSystemTrayIcon.Information, 6000)

    def lan_qr_png(self) -> bytes | None:
        return self.lan_server.qr_png()

    def configure_lan_sync(self) -> bool:
        dialog = LanSyncSettingsDialog(self.lan_config, self, self)
        cursor = QCursor.pos()
        self._move_visible(dialog, cursor.x() - dialog.width() // 2, cursor.y() - 60,
                           self._screen_rect(cursor))
        if dialog.exec() != LanSyncSettingsDialog.Accepted:
            return False
        self.lan_config = dialog.value()
        self._save_lan_sync()
        if self.lan_config.enabled:
            if not self.lan_server.restart(self.lan_config):
                self.tray.showMessage("手机同步", self.lan_server.error,
                                      QSystemTrayIcon.Warning, 6000)
        else:
            self.lan_server.stop()
        self.show_sync_address()
        return True

    def toggle_band(self, visible: bool | None = None):
        if visible is None:
            visible = not self.band.isVisible()
        if visible:
            self.band.place(); self.band.show()
        else:
            self.band.hide()
        self.settings["band_visible"] = bool(visible)
        if hasattr(self, "band_action"):
            self.band_action.setChecked(bool(visible))
        self._save()

    def _band_add(self):
        self.quick.open_above(self.band)

    def _quick_submitted(self, text: str):
        self.tasks.append(Task.create(text, None))
        self.refresh(); self._save(); self.character.play_once("jumping")
        log_line("任务条新增：" + text)
        self.tray.showMessage("记好了", text, QSystemTrayIcon.Information, 2000)

    def _refresh_band(self):
        if hasattr(self, "band"):
            self.band.set_tasks(self.tasks)

    def _note_removed(self, task_id: str):
        """A finished task leaves the list; the phone needs a tombstone to follow."""
        self.tombstones[task_id] = now_ms()
        self._save_lan_sync()


    def save_editor(self, name, due, no_due, priority):
        if self.editor.editing_id:
            task = next(t for t in self.tasks if t.id == self.editor.editing_id)
            task.name = name; task.due_at = None if no_due else due.isoformat(); task.priority = clamp_priority(priority); task.touch()
        else: self.tasks.append(Task.create(name, None if no_due else due, priority))
        self.editor.hide(); self.refresh(); self._save(); self.character.play_once("jumping")

    def delete_task(self, task_id: str):
        answer = QMessageBox.question(self, "删除任务", "确定删除这个任务吗？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._note_removed(task_id)
            self.tasks = [t for t in self.tasks if t.id != task_id]; self.refresh(); self._save()

    def complete_task(self, task_id: str):
        self._note_removed(task_id)
        self.tasks = [t for t in self.tasks if t.id != task_id]; self.refresh(); self._save(); self.character.play_once("jumping")

    def hide_overlays(self):
        self.list.hide(); self.editor.hide(); self.chooser.hide(); self.balance_bubble.hide()
        if self.chat_active: self.end_chat()
        else: self.character.force_state("idle")
    def _schedule_hide(self): self.hide_timer.start(250)
    def _hide_overlays_if_outside(self):
        if self.chat_active:
            return
        focus = QApplication.focusWidget()
        editor_has_focus = self.editor.isVisible() and (self.editor.isActiveWindow() or focus is self.editor or (focus is not None and self.editor.isAncestorOf(focus)))
        chat_has_focus = self.chat_active and (self.chat_input.isActiveWindow() or focus is self.chat_input or (focus is not None and self.chat_input.isAncestorOf(focus)))
        # Native IME candidate windows temporarily take the pointer outside the
        # editor. Keep the panel alive while any editor control owns input focus.
        if editor_has_focus or chat_has_focus:
            return
        if not any(w.underMouse() for w in (self.character, self.list, self.editor, self.chooser, self.chat_input)): self.hide_overlays()

    def hide_all(self): self.hide_overlays(); self.hide(); self.settings["hidden"] = True; self.hide_action.setChecked(True); self._save()
    def show_all(self): self.settings["hidden"] = False; self.hide_action.setChecked(False); self.show(); self._save()
    def toggle_hidden(self): self.show_all() if self.settings.get("hidden") else self.hide_all()

    def toggle_autostart(self):
        wanted = not self.settings.get("autostart", False); enabled = self._set_autostart(wanted)
        self.settings["autostart"] = enabled; self.autostart_action.setChecked(enabled); self._save()

    def _set_autostart(self, enabled: bool) -> bool:
        if sys.platform != "win32": return False
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\\Microsoft\\Windows\\CurrentVersion\\Run", 0, winreg.KEY_SET_VALUE)
            command = f'"{sys.executable}" --autostart' if getattr(sys, "frozen", False) else f'"{sys.executable}" "{Path(__file__).parent.parent / "main.py"}" --autostart'
            if enabled: winreg.SetValueEx(key, "DeepSeaTodoPet", 0, winreg.REG_SZ, command)
            else:
                try: winreg.DeleteValue(key, "DeepSeaTodoPet")
                except FileNotFoundError: pass
            winreg.CloseKey(key); return enabled
        except OSError: return False

    def quit(self):
        try: self.lan_server.stop()
        except Exception: pass
        try: self.band.hide(); self.quick.hide()
        except Exception: pass
        self._save(); self.tray.hide(); self.list.hide(); self.editor.hide(); self.chooser.hide(); self.chat_input.hide(); self.bubble.hide(); self.balance_bubble.hide()
        QApplication.instance().removeEventFilter(self); QApplication.quit()
    def closeEvent(self, event): self.quit(); event.accept()


def _handle_show_request(window: "PetWindow", handle) -> None:
    if take_show_request(handle):
        log_line("收到二次启动的显示请求，重新显示桌宠。")
        window.show_all()
        window.raise_()
        window.activateWindow()


def run():
    instance = SingleInstanceGuard()
    if not instance.acquire():
        # A second launch used to exit silently, which is indistinguishable from a
        # broken app ("double-clicked and nothing happened"). Ask the running pet to
        # show itself, and only fall back to a dialog when no instance answers.
        log_line("检测到另一个桌宠实例，已请求它显示窗口，本次启动退出。")
        if not request_show_existing():
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    None, "桌宠已经在运行了：看桌面上的角色或右下角系统托盘。", "待办桌宠", 0x40)
            except Exception:
                pass
        return
    # With the mutex held, any other extraction directory belongs to a dead run.
    cleanup_stale_extractions()
    app = QApplication(sys.argv); app.setQuitOnLastWindowClosed(False); app.setApplicationName("待办桌宠")
    app.setWindowIcon(QIcon(str(asset_path("assets/app-icon.png"))))
    window = PetWindow(startup_launch="--autostart" in sys.argv[1:]); app.aboutToQuit.connect(window.tray.hide)
    show_event = create_show_request_event()
    if show_event:
        show_poll = QTimer(window); show_poll.setInterval(500)
        show_poll.timeout.connect(lambda: _handle_show_request(window, show_event))
        show_poll.start()
    visibility_hotkey = GlobalVisibilityHotkey(app, window.toggle_hidden)
    if not visibility_hotkey.register():
        window.tray.showMessage("快捷键不可用", "Ctrl+Shift+Z 已被其他程序占用，桌宠仍可通过托盘显示或隐藏。", QSystemTrayIcon.Warning, 4000)
    app.aboutToQuit.connect(visibility_hotkey.unregister)
    log_line(f"启动成功 pid={os.getpid()} exe={sys.executable} "
             f"解压目录={getattr(sys, '_MEIPASS', '(源码运行)')} "
             f"屏幕={len(QGuiApplication.screens())} 位置=({window.x()},{window.y()})")
    try:
        sys.exit(app.exec())
    finally:
        instance.release()
