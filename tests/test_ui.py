import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import base64
import json
import unittest
import tempfile
import time
from decimal import Decimal
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage, QInputMethodEvent, QTextCursor
from app.task_views import TaskEditor, TaskRow, TickCheckBox
from app.balance_views import BalanceBubble
from app.chat_views import (MAX_ATTACHED_IMAGES, ApiConfigDialog, ChatInputPanel, ChatRunner,
                            SpeechBubble, _attach_images, _encode_image, _model_can_see_images)
from app.global_hotkey import GlobalVisibilityHotkey
from app.main_window import PetWindow
from app.character import CharacterWidget
from core.models import Task
from core.store import DataStore
from core.character_pack import CharacterPack
from core.balance import Balance
from core.chat import ChatConfig

app = QApplication.instance() or QApplication([])

class UiTests(unittest.TestCase):
    def test_global_visibility_hotkey_registers_dispatches_and_unregisters(self):
        import ctypes
        from ctypes import wintypes
        from PySide6.QtCore import QByteArray

        class NativeApi:
            def __init__(self): self.register_args = None; self.unregistered = False
            def RegisterHotKey(self, *args): self.register_args = args; return 1
            def UnregisterHotKey(self, *args): self.unregistered = True; return 1

        class FakeApp:
            def installNativeEventFilter(self, value): self.installed = value
            def removeNativeEventFilter(self, value): self.removed = value

        native = NativeApi(); fake_app = FakeApp(); triggered = []
        hotkey = GlobalVisibilityHotkey(fake_app, lambda: triggered.append(True), native)
        self.assertTrue(hotkey.register())
        self.assertEqual(native.register_args[1], hotkey.HOTKEY_ID)
        self.assertEqual(native.register_args[2], hotkey.MOD_CONTROL | hotkey.MOD_SHIFT | hotkey.MOD_NOREPEAT)
        self.assertEqual(native.register_args[3], hotkey.VK_Z)
        message = wintypes.MSG(); message.message = hotkey.WM_HOTKEY; message.wParam = hotkey.HOTKEY_ID
        handled, _ = hotkey.nativeEventFilter(QByteArray(b"windows_generic_MSG"), ctypes.addressof(message))
        self.assertTrue(handled); self.assertEqual(triggered, [True])
        hotkey.unregister(); self.assertTrue(native.unregistered); self.assertFalse(hotkey.registered)

    def test_global_visibility_hotkey_reports_registration_conflict(self):
        class NativeApi:
            def RegisterHotKey(self, *args): return 0
        class FakeApp: pass
        hotkey = GlobalVisibilityHotkey(FakeApp(), lambda: None, NativeApi())
        self.assertFalse(hotkey.register()); self.assertFalse(hotkey.registered)

    def _make_strip_pack(self, folder):
        pack_root = Path(folder) / "deepseek"
        (pack_root / "frames").mkdir(parents=True)
        image = QImage(64, 80, QImage.Format_RGBA8888); image.fill(0)
        image.save(str(pack_root / "frames" / "idle.png")); image.save(str(pack_root / "frames" / "run.png"))
        config = {
            "id": "deepseek", "name": "DeepSeek 娘化版", "size": [32, 40], "cell_size": [16, 20],
            "states": {
                "idle": {"frames": ["frames/idle.png"], "frames_per_strip": 4, "durations_ms": [40, 40, 40, 40]},
                "running_left": {"frames": ["frames/run.png"], "frames_per_strip": 4, "durations_ms": [40, 40, 40, 40]},
                "running_right": {"frames": ["frames/run.png"], "frames_per_strip": 4, "durations_ms": [40, 40, 40, 40]},
            },
        }
        (pack_root / "character.json").write_text(json.dumps(config), encoding="utf-8")
        return CharacterPack.from_file(pack_root / "character.json")

    def test_checked_box_renders_different_pixels(self):
        box = TickCheckBox("无截止时间"); box.resize(120, 28); box.show(); app.processEvents()
        before = box.grab().toImage(); box.setChecked(True); app.processEvents(); after = box.grab().toImage()
        changed = sum(before.pixel(x, y) != after.pixel(x, y) for y in range(20) for x in range(20))
        self.assertTrue(box.isChecked()); self.assertGreater(changed, 8)

    def test_editor_defaults_ranges_and_no_due(self):
        editor = TaskEditor(); editor.open_task()
        self.assertEqual(editor.hour.count(), 24); self.assertEqual(editor.minute.count(), 60)
        self.assertEqual(editor.hour.itemText(0), "00"); self.assertEqual(editor.minute.itemText(59), "59")
        editor.no_due.setChecked(True); self.assertFalse(editor.date.isEnabled()); self.assertFalse(editor.hour.isEnabled())

    def test_editor_accepts_real_keyboard_input(self):
        from PySide6.QtTest import QTest
        editor = TaskEditor(); editor.open_task(); QTest.qWait(30)
        editor.name.clear(); QTest.keyClicks(editor.name, "write todo")
        self.assertEqual(editor.name.text(), "write todo")

    def test_editor_enter_saves_task(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        editor = TaskEditor(); saved = []
        editor.saved.connect(lambda name, due, no_due, priority: saved.append((name, due, no_due, priority)))
        editor.open_task(); QTest.qWait(30); editor.name.setText("回车保存")
        QTest.keyClick(editor.name, Qt.Key_Return)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][0], "回车保存")

    def test_editor_offers_priority_one_to_five_and_saves_the_choice(self):
        from PySide6.QtTest import QTest
        editor = TaskEditor(); saved = []
        editor.saved.connect(lambda name, due, no_due, priority: saved.append(priority))
        editor.open_task(); QTest.qWait(20)
        self.assertEqual(editor.priority.count(), 5)
        self.assertEqual([editor.priority.itemData(i) for i in range(5)], [1, 2, 3, 4, 5])
        self.assertEqual(editor.priority.currentData(), 3)  # 普通 is the neutral default
        self.assertIn("1", editor.priority.itemText(0))
        editor.priority.setCurrentIndex(editor.priority.findData(1))
        editor.name.setText("最要紧的事")
        editor._save()
        self.assertEqual(saved, [1])
        editor.close()

    def test_editing_a_task_loads_its_priority(self):
        editor = TaskEditor()
        editor.open_task(Task("t1", "旧任务", None, "2026-01-01T00:00:00", 1, 2))
        self.assertEqual(editor.priority.currentData(), 2)
        editor.close()

    def test_task_due_colors_cover_upcoming_overdue_and_no_due(self):
        now = datetime(2026, 8, 8, 12, 0)
        cases = (
            (now + timedelta(minutes=31), "normal"),
            (now + timedelta(minutes=30), "upcoming"),
            (now - timedelta(seconds=1), "overdue"),
            (None, "normal"),
        )
        for index, (due, expected) in enumerate(cases):
            task = Task(str(index), "时间颜色", due.isoformat() if due else None, now.isoformat(), index)
            row = TaskRow(task); row.update_due_style(now)
            self.assertEqual(row.due_status, expected)
            row.close()

    def test_long_input_keeps_caret_visible_and_supports_navigation(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        editor = TaskEditor(); editor.open_task(); QTest.qWait(30)
        value = "编写一个和C++相关的有用知识点并整理成文档"
        editor.name.setText(value); editor.name.setCursorPosition(len(value)); app.processEvents()
        end_rect = editor.name.inputMethodQuery(Qt.ImCursorRectangle)
        self.assertLessEqual(end_rect.right(), editor.name.contentsRect().right())
        QTest.keyClick(editor.name, Qt.Key_Left); QTest.keyClick(editor.name, Qt.Key_Left)
        self.assertEqual(editor.name.cursorPosition(), len(value) - 2)
        QTest.keyClick(editor.name, Qt.Key_Home); app.processEvents()
        self.assertEqual(editor.name.cursorPosition(), 0)
        self.assertGreaterEqual(editor.name.inputMethodQuery(Qt.ImCursorRectangle).left(), editor.name.contentsRect().left())
        QTest.keyClick(editor.name, Qt.Key_End); app.processEvents()
        self.assertEqual(editor.name.cursorPosition(), len(value))
        self.assertLessEqual(editor.name.inputMethodQuery(Qt.ImCursorRectangle).right(), editor.name.contentsRect().right())
        controls = (editor.name, editor.date, editor.hour, editor.minute, editor.no_due, editor.ok)
        for left, right in zip(controls, controls[1:]):
            self.assertLess(left.geometry().right(), right.geometry().left())

    def test_editor_accepts_chinese_ime_commit(self):
        editor = TaskEditor(); editor.open_task(); app.processEvents()
        editor.name.clear(); event = QInputMethodEvent(); event.setCommitString("中文待办")
        QApplication.sendEvent(editor.name, event)
        self.assertEqual(editor.name.text(), "中文待办")

    def test_empty_name_emits_validation_failure_and_stays_open(self):
        editor = TaskEditor(); failures = []
        editor.validation_failed.connect(lambda: failures.append(True))
        editor.open_task(); app.processEvents(); editor.name.clear(); editor._save()
        self.assertEqual(failures, [True])
        self.assertTrue(editor.isVisible())
        self.assertEqual(editor.name.placeholderText(), "任务名称不能为空")

    def test_edit_and_complete_signal(self):
        task = Task("one", "任务", datetime(2026, 2, 3, 4, 5).isoformat(), "2026-01-01T00:00:00", 4)
        editor = TaskEditor(); editor.open_task(task); self.assertEqual(editor.editing_id, "one"); self.assertEqual(editor.name.text(), "任务")
        edits = []
        row = TaskRow(task); received = []; row.complete_requested.connect(received.append); row.box.setChecked(True)
        from PySide6.QtTest import QTest
        QTest.qWait(450); self.assertEqual(received, ["one"])
        self.assertLessEqual(row.height(), 2)
        row.update_due_style(datetime(2026, 2, 3, 4, 4, 59))
        self.assertIn("#8490a2", row.name.styleSheet())

        editable = TaskRow(task); editable.edit_requested.connect(edits.append); editable.edit_button.click()
        self.assertEqual(edits, ["one"])
    def test_long_task_name_is_elided_with_full_tooltip(self):
        task = Task("long", "这是一个非常非常长的待办事项名称，用于验证稳定的省略显示", None, "2026-01-01T00:00:00", 1)
        row = TaskRow(task)
        self.assertTrue(row.name.text().endswith("...")); self.assertTrue(row.name.is_elided)
        with patch("app.task_views.QToolTip.showText") as show_text:
            row.name.show_full_name()
            show_text.assert_called_once()
            self.assertEqual(show_text.call_args.args[1], task.name)

    def test_row_display_is_the_same_for_every_priority(self):
        top = TaskRow(Task("p", "任务", None, "2026-01-01T00:00:00", 1, 1))
        low = TaskRow(Task("q", "任务", None, "2026-01-01T00:00:00", 2, 5))
        self.assertEqual(top.styleSheet(), low.styleSheet())
        self.assertEqual(top.name.width(), low.name.width())
        self.assertEqual(top.toolTip(), "")
        self.assertEqual(low.toolTip(), "")
        top.close(); low.close()

    def test_pet_cannot_leave_a_screen(self):
        from PySide6.QtCore import QPoint
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder))
            area = QApplication.primaryScreen().availableGeometry()
            far = QPoint(area.right() + 4000, area.bottom() + 4000)
            clamped = pet._clamp_pet(far)
            self.assertGreaterEqual(clamped.x(), area.x())
            self.assertGreaterEqual(clamped.y(), area.y())
            self.assertLessEqual(clamped.x() + pet.width(), area.right() + 1)
            self.assertLessEqual(clamped.y() + pet.height(), area.bottom() + 1)
            pet.lan_server.stop()
            pet.hide()

    def test_main_window_add_hide_and_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all()
            tray_labels = [action.text() for action in pet.tray.contextMenu().actions() if not action.isSeparator()]
            for expected in ("隐藏桌宠", "配置聊天 API", "作业同步", "显示任务栏条",
                             "手机同步…", "开机自启", "创意工坊", "退出", "把桌宠拉回来"):
                self.assertIn(expected, tray_labels)
            pet_labels = [a.text() for a in pet.pet_menu.actions() if not a.isSeparator()]
            for expected in ("隐藏桌宠", "配置聊天 API", "作业同步", "把桌宠拉回来", "退出"):
                self.assertIn(expected, pet_labels)
            pet.open_new(); app.processEvents(); pet.editor.name.setFocus(); app.processEvents()
            composing = QInputMethodEvent("zhongwen", [])
            QApplication.sendEvent(pet.editor.name, composing)
            pet._hide_overlays_if_outside()
            self.assertTrue(pet.editor.isVisible(), "中文输入法候选阶段不应触发自动收起")
            pet.editor.name.setText("保存的任务")
            pet.save_editor("保存的任务", datetime(2026, 8, 8, 9, 10), False, 2)
            self.assertEqual(pet.tasks[0].name, "保存的任务")
            self.assertEqual(pet.tasks[0].priority, 2)
            pet.tasks[0].priority = 5; pet.refresh()
            pet.edit_task(pet.tasks[0].id); app.processEvents()
            self.assertEqual(pet.editor.priority.currentData(), 5)
            pet.editor.hide()
            pet.hide_all(); self.assertTrue(pet.settings["hidden"]); self.assertFalse(pet.isVisible())
            pet.show_all(); self.assertFalse(pet.settings["hidden"]); pet.tray.hide(); pet.close()

    def test_autostart_launch_always_resets_hidden_state(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DataStore(folder)
            store.save([], {"hidden": True, "autostart": False, "pet_position": None})
            pet = PetWindow(store, startup_launch=True); app.processEvents()
            self.assertTrue(pet.isVisible())
            self.assertFalse(pet.settings["hidden"])
            _, restored_settings = store.load()
            self.assertFalse(restored_settings["hidden"])
            pet.tray.hide(); pet.close()

    def test_assignment_sync_menu_timer_and_toggle(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all()
            self.assertEqual(pet.sync_timer.interval(), 2 * 60 * 60 * 1000)
            self.assertTrue(pet.auto_sync_action.isChecked())
            self.assertEqual(pet.last_sync_action.text(), "尚未同步")
            pet.sync_timer.stop(); pet.toggle_auto_sync(False)
            self.assertFalse(pet.sync_timer.isActive())
            pet.toggle_auto_sync(True)
            self.assertTrue(pet.sync_timer.isActive())
            self.assertTrue((Path(folder) / "assignment_sync.json").exists())
            pet.assignment_state.known = ["chaoxing:1"]
            with patch.object(pet, "sync_assignments") as sync:
                pet.resync_all()
            self.assertEqual(pet.assignment_state.known, [])
            sync.assert_called_once_with(manual=True)
            pet.tray.hide(); pet.close()

    def test_qr_login_renders_a_pixmap(self):
        from app.sync_views import qr_pixmap
        pixmap = qr_pixmap("https://example.test/login?token=abc", 200)
        self.assertFalse(pixmap.isNull())
        self.assertEqual((pixmap.width(), pixmap.height()), (200, 200))

    def test_sync_settings_require_a_rain_classroom_login(self):
        from app.sync_views import SyncSettingsDialog
        from core.assignments import AssignmentConfig
        dialog = SyncSettingsDialog(AssignmentConfig(chaoxing_enabled=False, yuketang_enabled=True))
        self.assertIn("未登录", dialog.login_state.text())
        dialog._save()
        self.assertIn("扫码", dialog.error.text())
        dialog.close()

    def test_workshop_strip_pack_can_replace_character(self):
        with tempfile.TemporaryDirectory() as folder:
            pack = self._make_strip_pack(folder)
            character = CharacterWidget(pack=pack); character.show(); app.processEvents()
            self.assertEqual(character.SIZE, (32, 40)); self.assertEqual(character.CELL_SIZE, (16, 20))
            character.set_state("running_right"); character.frame = 3; app.processEvents()
            self.assertEqual(character.state, "running_right")
            character.close()

    def test_workshop_selection_is_discovered_and_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DataStore(folder); self._make_strip_pack(Path(folder) / "characters")
            pet = PetWindow(store); self.assertIn("deepseek", pet.character_packs)
            pet.switch_character("deepseek")
            self.assertEqual(pet.character.pack.id, "deepseek"); self.assertEqual(pet.size().toTuple(), (32, 40))
            pet.tray.hide(); pet.close(); app.processEvents()
            restored = PetWindow(store)
            self.assertEqual(restored.character.pack.id, "deepseek")
            restored.tray.hide(); restored.close()

    def test_click_animation_plays_once_while_editor_stays_open(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all(); pet.open_new(); app.processEvents()
            self.assertEqual(pet.character.state, "waiting")
            self.assertFalse(pet.character.transient)
            pet.character.frame = len(pet.character.STATES["waiting"][1]) - 1
            pet.character.next_frame_at = 0
            pet.character._advance()
            self.assertEqual(pet.character.state, "waiting")
            self.assertFalse(pet.character.transient)
            pet._tick()
            self.assertTrue(pet.editor.isVisible())
            self.assertEqual(pet.character.state, "waiting")
            self.assertFalse(pet.character.transient)
            pet.hide_overlays(); self.assertEqual(pet.character.state, "idle")
            pet.tray.hide(); pet.close()

    def test_hover_animation_plays_once_while_task_list_stays_open(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all()
            pet.tasks = [Task.create("悬停测试", datetime(2026, 8, 8, 9, 10))]
            pet.refresh(); pet.show_list(); app.processEvents()
            self.assertTrue(pet.list.isVisible())
            self.assertEqual(pet.character.state, "review")
            self.assertFalse(pet.character.transient)
            pet.character.frame = len(pet.character.STATES["review"][1]) - 1
            pet.character.next_frame_at = 0
            pet.character._advance(); pet._tick()
            self.assertTrue(pet.list.isVisible())
            self.assertEqual(pet.character.state, "review")
            self.assertFalse(pet.character.transient)
            pet.hide_overlays(); self.assertEqual(pet.character.state, "idle")
            pet.tray.hide(); pet.close()

    def test_character_renders_transparent_standing_and_sleeping(self):
        character = CharacterWidget(); character.show(); app.processEvents()
        self.assertEqual(character.pack.id, "deepsea-maid")
        self.assertEqual(character.SIZE, (112, 154))
        self.assertEqual(character.CELL_SIZE, (256, 352))
        self.assertEqual((character.sheet.width(), character.sheet.height()), (1024, 352))
        expected_states = {
            "idle", "running_right", "running_left", "waving", "jumping",
            "failed", "waiting", "working", "review", "sleeping", "waking",
        }
        self.assertTrue(expected_states.issubset(character.STATES))
        self.assertTrue(all(character.STATES[name][0] == 0 for name in expected_states))
        self.assertTrue(character.idle_resting); self.assertEqual(character.frame, 0)
        character.idle_rest_until = 0
        with patch("app.character.random.SystemRandom.choice", return_value="idle"):
            character._advance()
        self.assertFalse(character.idle_resting)
        character.frame = len(character.STATES["idle"][1]) - 1; character.next_frame_at = 0
        character._advance(); self.assertTrue(character.idle_resting); self.assertEqual(character.frame, 0)
        standing = character.grab().toImage(); self.assertEqual(standing.pixelColor(0, 0).alpha(), 0)
        character.set_state("sleeping"); app.processEvents()
        sleeping = character.grab().toImage(); self.assertEqual(sleeping.pixelColor(0, 0).alpha(), 0)
        character.frame = len(character.STATES["sleeping"][1]) - 1
        character.next_frame_at = 0; character._advance()
        self.assertEqual(character.state, "sleeping")
        self.assertEqual(character.frame, 3)
        character.play_once("waking"); self.assertTrue(character.transient)
        character.force_state("running_right")
        self.assertEqual(character.state, "running_right"); self.assertFalse(character.transient)
        character.close()

    def test_random_idle_action_starts_after_short_rest(self):
        character = CharacterWidget(); character.idle_rest_until = 0
        with patch("app.character.random.SystemRandom.choice", return_value="waving"):
            character._advance()
        self.assertEqual(character.state, "waving"); self.assertTrue(character.transient)
        character.close()

    def test_default_character_strips_are_clean_and_fixed_size(self):
        character = CharacterWidget()
        self.assertEqual(character.pack.random_action_seconds, (6, 10))
        self.assertEqual(character.pack.random_actions, ("idle", "waving", "waiting"))
        self.assertFalse(character.pack.states["sleeping"].loop)
        self.assertFalse(character.pack.states["waking"].loop)
        for state_name, spec in character.pack.states.items():
            self.assertEqual(spec.frame_count, 4, state_name)
            self.assertEqual(len(spec.frames), 1, state_name)
            image = QImage(str(spec.frames[0]))
            self.assertFalse(image.isNull(), state_name)
            self.assertEqual((image.width(), image.height()), (1024, 352), state_name)
            for x, y in ((0, 0), (255, 0), (256, 0), (1023, 351)):
                self.assertEqual(image.pixelColor(x, y).alpha(), 0, state_name)

            sampled_green = 0
            for y in range(0, image.height(), 4):
                for x in range(0, image.width(), 4):
                    color = image.pixelColor(x, y)
                    if color.alpha() > 32 and color.green() > max(color.red(), color.blue()) + 20:
                        sampled_green += 1
            self.assertLess(sampled_green, 100, state_name)
        character.close()

    def test_click_chooser_and_missing_api_reminder(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all(); pet.open_mode_chooser(); app.processEvents()
            self.assertTrue(pet.chooser.isVisible())
            with patch("app.main_window.QMessageBox.information") as message, patch.object(pet, "configure_chat_api", return_value=False) as configure:
                pet.open_chat()
                message.assert_called_once()
                configure.assert_called_once()
            self.assertFalse(pet.chat_active)
            def save_config():
                pet.chat_config_store.save(ChatConfig("https://example.test/v1", "model", "key"))
                return True
            with patch("app.main_window.QMessageBox.information"), patch.object(pet, "configure_chat_api", side_effect=save_config):
                pet.open_chat()
            self.assertTrue(pet.chat_active)
            pet.end_chat()
            pet.open_mode_chooser(); pet.open_new(); app.processEvents()
            self.assertTrue(pet.editor.isVisible())
            pet.tray.hide(); pet.close()

    def test_chat_config_input_and_bottom_anchored_bubble(self):
        config = ChatConfig("https://example.test/v1", "model", "key", True, "tavily-key")
        dialog = ApiConfigDialog(config)
        self.assertEqual(dialog.value(), config)
        panel = ChatInputPanel(); panel.show(); app.processEvents()
        event = QInputMethodEvent(); event.setCommitString("中文聊天")
        QApplication.sendEvent(panel.input, event)
        self.assertEqual(panel.input.toPlainText(), "中文聊天")

        bubble = SpeechBubble(); anchor = bubble.pos() + bubble.rect().bottomLeft(); anchor.setX(500); anchor.setY(400)
        bubble.begin(anchor); initial_height = bubble.height(); initial_bottom = bubble.geometry().bottom()
        bubble.enqueue("这是一段会自动换行并让气泡向上增长的较长聊天回复。" * 4)
        from PySide6.QtTest import QTest
        QTest.qWait(1800); app.processEvents()
        self.assertGreater(bubble.height(), initial_height)
        self.assertEqual(bubble.geometry().bottom(), initial_bottom)
        panel.close(); bubble.close(); dialog.close()

    def test_chat_enter_sends_and_close_button_or_escape_ends_session(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        class PendingRunner:
            cancelled = False
            def cancel(self):
                self.cancelled = True

        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); pet.show_all()
            pet.chat_config_store.save(ChatConfig("https://example.test/v1", "model", "key"))
            pet.open_chat(); QTest.qWait(50)
            received = []
            pet.chat_input.send_requested.disconnect(pet.send_chat)
            pet.chat_input.send_requested.connect(lambda text, images: received.append((text, images)))
            pet.chat_input.input.setPlainText("第一段")
            pet.chat_input.input.moveCursor(QTextCursor.End)
            QTest.keyClick(pet.chat_input.input, Qt.Key_Return, Qt.ShiftModifier)
            QTest.keyClicks(pet.chat_input.input, "second")
            self.assertEqual(received, [])
            QTest.keyClick(pet.chat_input.input, Qt.Key_Return)
            self.assertEqual(received, [("第一段\nsecond", [])])
            self.assertIn("Enter 发送", pet.chat_input.input.placeholderText())
            self.assertIn("Shift+Enter 换行", pet.chat_input.input.placeholderText())
            self.assertIn("Esc 退出", pet.chat_input.input.placeholderText())
            self.assertEqual(pet.chat_input.send.width(), pet.chat_input.input.height())
            self.assertEqual(pet.chat_input.send.height(), pet.chat_input.input.height())

            runner = PendingRunner(); pet.chat_runner = runner; pet.chat_input.set_busy(True)
            pet.end_chat()
            self.assertTrue(runner.cancelled)
            self.assertIsNone(pet.chat_runner)
            self.assertTrue(pet.chat_input.send.isEnabled())
            pet.open_chat(); QTest.qWait(30); QTest.mouseClick(pet.chat_input.send, Qt.LeftButton)
            self.assertFalse(pet.chat_active)
            pet.open_chat(); QTest.qWait(30); QTest.keyClick(pet.chat_input.input, Qt.Key_Escape)
            self.assertFalse(pet.chat_active)
            pet.open_chat(); QTest.qWait(30); pet.chat_input.clearFocus(); pet._schedule_hide(); QTest.qWait(350)
            self.assertTrue(pet.chat_active)
            pet.end_chat()
            pet.tray.hide(); pet.close()

    def test_search_failure_falls_back_to_offline_chat(self):
        from core.chat import ChatApiError

        class Search:
            def search(self, query): raise ChatApiError("搜索服务不可用")

        class Client:
            def stream(self, config, messages):
                self.messages = messages
                yield "离线回答"

        client = Client(); completed = []; failures = []
        runner = ChatRunner(
            ChatConfig("https://example.test/v1", "model", "key", True),
            [{"role": "system", "content": "规则"}, {"role": "user", "content": "搜索今天的新闻"}],
            client=client,
            search_client=Search(),
        )
        runner.finished.connect(completed.append); runner.failed.connect(failures.append)
        runner._run()
        self.assertEqual(completed, ["离线回答"]); self.assertEqual(failures, [])
        fallback = client.messages[-1]["content"]
        self.assertIn("联网搜索失败", fallback)
        self.assertIn("不要编造搜索结果", fallback)

    def test_long_chat_bubble_uses_vertical_scrollbar(self):
        from PySide6.QtCore import QPoint
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400))
        bubble.show_error("这是一段很长的回复，用来验证气泡会显示垂直滚动条。" * 30); app.processEvents()
        scrollbar = bubble.text.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        scrollbar.setValue(scrollbar.maximum())
        self.assertEqual(scrollbar.value(), scrollbar.maximum())
        bubble.close()

    def test_markdown_answers_are_rendered_not_shown_as_source(self):
        from PySide6.QtCore import QPoint
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400))
        bubble.enqueue("**重点**：下面是清单\n\n- 第一条\n- 第二条")
        for _ in range(60):
            if not bubble.pending:
                break
            bubble._drain()
        rendered = bubble.text.toPlainText()
        self.assertIn("重点", rendered)
        self.assertNotIn("**", rendered)
        self.assertIn("第一条", rendered)
        bubble.close()

    def test_thinking_panel_is_fixed_grey_and_clears_for_the_answer(self):
        from PySide6.QtCore import QPoint
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400)); bubble.start_thinking()
        self.assertTrue(bubble.thinking_mode)
        self.assertTrue(bubble.thinking_header.isVisible())
        fixed = bubble.size()
        bubble.thinking_chunk("思考内容" * 200)
        bubble._flush_thinking(); app.processEvents()
        self.assertEqual(bubble.size(), fixed)  # the box must not grow while thinking
        self.assertIn("思考内容", bubble.thinking_text.toPlainText())
        bubble._tick_thinking()
        self.assertIn("s）", bubble.thinking_header.text())
        bubble.enqueue("正式回答")
        for _ in range(60):
            if not bubble.pending:
                break
            bubble._drain()
        self.assertFalse(bubble.thinking_mode)
        self.assertIn("正式回答", bubble.text.toPlainText())
        self.assertNotIn("思考内容", bubble.text.toPlainText())
        bubble.close()

    def test_runner_forwards_native_thinking_without_mixing_it_into_the_answer(self):
        class FakeNative:
            def stream(self, messages, on_thinking=None):
                if on_thinking:
                    on_thinking("内部推理")
                yield "回答正文"

        runner = ChatRunner(ChatConfig("https://api.deepseek.com/v1", "deepseek-flash", "key"),
                            [{"role": "user", "content": "hi"}], native_client=FakeNative())
        thoughts = []; answers = []
        runner.thinking.connect(thoughts.append); runner.finished.connect(answers.append)
        runner._run()
        self.assertEqual(thoughts, ["内部推理"])
        self.assertEqual(answers, ["回答正文"])

    def test_per_turn_text_rides_in_the_tail_so_the_system_prompt_stays_cached(self):
        from app.chat_views import _fold_dynamic_system, _with_current_time_note
        messages = [
            {"role": "system", "content": "固定的系统提示"},
            {"role": "system", "content": "较早聊天片段（每轮都变）"},
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "新问题"},
        ]
        folded = _fold_dynamic_system(messages)
        self.assertEqual(folded[0], {"role": "system", "content": "固定的系统提示"})
        self.assertEqual([item["role"] for item in folded[1:]], ["user", "assistant", "user"])
        self.assertIn("较早聊天片段", folded[-1]["content"])
        self.assertTrue(folded[-1]["content"].startswith("新问题"))

        noted = _with_current_time_note(messages)
        self.assertEqual(noted[0]["content"], "固定的系统提示")  # never touches the prefix
        self.assertIn("【当前时间】", noted[-1]["content"])
        self.assertEqual(messages[0]["content"], "固定的系统提示")  # caller's list untouched

    def test_answer_can_be_selected_and_copied_with_ctrl_c(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400))
        self.assertFalse(bubble.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        bubble.show_error("可以复制的回答"); app.processEvents()
        bubble.text.selectAll()
        QTest.keyClick(bubble.text, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(QGuiApplication.clipboard().text(), "可以复制的回答")
        bubble.close()

    def test_clicking_the_answer_finishes_the_reveal_before_selecting(self):
        from PySide6.QtCore import QPoint
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400))
        bubble.enqueue("还没有显示完的回答" * 40); app.processEvents()
        self.assertTrue(bubble.pending)
        bubble._take_focus()
        self.assertEqual(bubble.pending, "")
        self.assertIn("还没有显示完的回答", bubble.text.toPlainText())
        bubble.close()

    def test_panel_attaches_a_pasted_image_and_sends_it(self):
        from PySide6.QtCore import QMimeData
        panel = ChatInputPanel(); panel.show(); app.processEvents()
        image = QImage(64, 48, QImage.Format_RGB32); image.fill(0xFF3366FF)
        mime = QMimeData(); mime.setImageData(image)
        panel.input.insertFromMimeData(mime); app.processEvents()
        self.assertEqual(len(panel.images()), 1)
        self.assertTrue(panel.thumb_row.isVisible())
        self.assertEqual(panel.height(), 78 + 56)
        sent = []
        panel.send_requested.connect(lambda text, images: sent.append((text, images)))
        panel.input.setPlainText("这是什么颜色？")
        panel._send()
        self.assertEqual(len(sent), 1)
        text, images = sent[0]
        self.assertEqual(text, "这是什么颜色？")
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].startswith(b"\x89PNG"))
        self.assertEqual(panel.images(), [])
        self.assertEqual(panel.height(), 78)
        panel.close()

    def test_image_only_message_and_the_attachment_cap(self):
        panel = ChatInputPanel()
        image = QImage(40, 40, QImage.Format_RGB32); image.fill(0xFF00FF00)
        for _ in range(5):
            panel._add_image(image)
        self.assertEqual(len(panel.images()), MAX_ATTACHED_IMAGES)
        sent = []
        panel.send_requested.connect(lambda text, images: sent.append((text, images)))
        panel._send()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "")
        self.assertEqual(len(sent[0][1]), MAX_ATTACHED_IMAGES)
        panel.close()

    def test_large_screenshot_is_downscaled_before_sending(self):
        big = QImage(4000, 3000, QImage.Format_RGB32); big.fill(0xFF123456)
        data = _encode_image(big)
        self.assertIsNotNone(data)
        decoded = QImage.fromData(data)
        self.assertLessEqual(max(decoded.width(), decoded.height()), 1600)
        self.assertLessEqual(len(data), 3_500_000)

    def test_attach_images_builds_anthropic_and_openai_blocks(self):
        image = b"\x89PNG\r\n\x1a\nfake-bytes"
        messages = [{"role": "user", "content": "看看这个"}]
        anthropic = _attach_images(messages, [image], "anthropic")
        block = anthropic[-1]["content"][0]
        self.assertEqual(block["type"], "image")
        self.assertEqual(block["source"]["media_type"], "image/png")
        self.assertEqual(base64.b64decode(block["source"]["data"]), image)
        self.assertEqual(anthropic[-1]["content"][-1], {"type": "text", "text": "看看这个"})
        openai = _attach_images(messages, [image], "openai")
        url = openai[-1]["content"][0]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(url.split(",", 1)[1]), image)
        self.assertEqual(messages[-1]["content"], "看看这个")
        image_only = _attach_images([{"role": "user", "content": ""}], [image], "anthropic")
        self.assertEqual([b["type"] for b in image_only[-1]["content"]], ["image"])

    def test_only_flash_is_known_to_see_images(self):
        self.assertTrue(_model_can_see_images("deepseek-flash"))
        self.assertFalse(_model_can_see_images("deepseek-v4-pro"))

    def test_runner_passes_image_blocks_to_the_native_client(self):
        captured = {}

        class FakeNative:
            def stream(self, messages, on_thinking=None):
                captured["messages"] = messages
                yield "蓝色"

        runner = ChatRunner(
            ChatConfig("https://api.deepseek.com/v1", "deepseek-flash", "key"),
            [{"role": "system", "content": "规则"}, {"role": "user", "content": "这是什么颜色"}],
            native_client=FakeNative(), images=[b"\x89PNGfake"])
        answers = []; failures = []
        runner.finished.connect(answers.append); runner.failed.connect(failures.append)
        runner._run()
        self.assertEqual(answers, ["蓝色"])
        self.assertEqual(failures, [])
        last = captured["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertEqual(last["content"][0]["type"], "image")
        self.assertTrue(last["content"][-1]["text"].startswith("这是什么颜色"))

    def test_deepseek_fallback_uses_official_search_not_free_sources(self):
        from core.chat import ChatApiError as Err

        class FailingNative:
            def stream(self, messages, on_thinking=None):
                raise Err("API 请求失败（HTTP 500）")
                yield  # pragma: no cover

        class Client:
            def stream(self, config, messages):
                self.messages = messages
                yield "官方搜索后的回答"

        class FreeSearch:
            def __init__(self):
                self.called = False

            def search(self, query):
                self.called = True
                return [{"title": "免费", "url": "https://free", "summary": "x"}]

        class Official:
            def __init__(self, config):
                pass

            def search(self, query, count=6, need_content=False, limit=None):
                return [{"title": "官方结果", "url": "https://o", "summary": "官方摘要"}]

        client = Client(); free = FreeSearch()
        runner = ChatRunner(
            ChatConfig("https://api.deepseek.com/v1", "deepseek-flash", "key"),
            [{"role": "system", "content": "规则"}, {"role": "user", "content": "搜索今天的新闻"}],
            client=client, search_client=free, native_client=FailingNative())
        answers = []; failures = []
        runner.finished.connect(answers.append); runner.failed.connect(failures.append)
        with patch("app.chat_views.OfficialSearchClient", Official):
            runner._run()
        self.assertEqual(answers, ["官方搜索后的回答"])
        self.assertEqual(failures, [])
        self.assertFalse(free.called)
        self.assertIn("官方摘要", client.messages[-1]["content"])

    def test_urls_in_the_message_are_fetched_with_the_official_tool(self):
        captured = {}

        class Native:
            def stream(self, messages, on_thinking=None):
                captured["messages"] = messages
                yield "页面讲的是示例域名"

        class Fetcher:
            def __init__(self, config):
                pass

            def fetch(self, url):
                return {"title": "示例页", "content": "这是示例页面的正文"}

        runner = ChatRunner(
            ChatConfig("https://api.deepseek.com/v1", "deepseek-flash", "key"),
            [{"role": "system", "content": "规则"},
             {"role": "user", "content": "帮我看看 https://example.com 讲了什么"}],
            native_client=Native())
        answers = []
        runner.finished.connect(answers.append)
        with patch("app.chat_views.OfficialFetchClient", Fetcher):
            runner._run()
        self.assertEqual(answers, ["页面讲的是示例域名"])
        joined = json.dumps(captured["messages"], ensure_ascii=False)
        self.assertIn("这是示例页面的正文", joined)

    def test_answer_reveals_by_catching_up_not_one_char_a_tick(self):
        """The old 38ms-per-character tick made a 300-char answer crawl for 11s."""
        from PySide6.QtCore import QPoint
        bubble = SpeechBubble(); bubble.begin(QPoint(500, 400))
        bubble.enqueue("字" * 300)
        bubble._drain()
        self.assertGreaterEqual(len(bubble.full_text), 100)
        for _ in range(60):
            if not bubble.pending:
                break
            bubble._drain()
        self.assertEqual(len(bubble.full_text), 300)
        self.assertEqual(bubble.pending, "")
        bubble.close()

    def test_overlays_are_kept_inside_current_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            pet = PetWindow(DataStore(folder)); available = app.primaryScreen().availableGeometry()
            pet.move(available.right() - pet.width() + 1, available.bottom() - pet.height() + 1)

            def assert_visible(widget):
                geometry = widget.geometry()
                self.assertGreaterEqual(geometry.left(), available.left() + 8)
                self.assertGreaterEqual(geometry.top(), available.top() + 8)
                self.assertLessEqual(geometry.right(), available.right() - 8)
                self.assertLessEqual(geometry.bottom(), available.bottom() - 8)

            pet.open_mode_chooser(); app.processEvents(); assert_visible(pet.chooser)
            pet.open_new(); app.processEvents(); assert_visible(pet.editor)
            pet.tasks = [Task.create("屏幕边界", datetime(2026, 8, 8, 9, 10))]
            pet.refresh(); pet.editor.hide(); pet.show_list(); app.processEvents(); assert_visible(pet.list)
            pet.chat_config_store.save(ChatConfig("https://example.test/v1", "model", "key"))
            pet.open_chat(); app.processEvents(); assert_visible(pet.chat_input)
            pet.bubble.begin(pet._bubble_anchor()); app.processEvents(); assert_visible(pet.bubble)
            pet.tray.hide(); pet.close()

    def test_balloon_sizes_the_amount_and_reports_failures(self):
        bubble = BalanceBubble()
        rich = Balance("CNY", Decimal("100000"), Decimal("0"), Decimal("100000"), True)
        bubble.set_balance(rich)
        rich_size = bubble.amount.font().pixelSize()
        self.assertEqual(bubble.value_text, "¥100,000.00")
        self.assertEqual(bubble.amount.text(), "¥100,000.00")
        bubble.set_balance(Balance("CNY", Decimal("12.00"), Decimal("0"), Decimal("12.00"), True))
        self.assertLess(bubble.amount.font().pixelSize(), rich_size)
        self.assertEqual(bubble.value_text, "¥12.00")
        bubble.set_balance(None, "API Key 无效或已失效，请在“配置聊天 API”中更新。")
        self.assertEqual(bubble.value_text, "余额不可用")
        self.assertIn("API Key", bubble.amount.toolTip())
        bubble.close()

    def test_balloon_keeps_a_pet_sized_ceiling(self):
        bubble = BalanceBubble()
        for value in ("0.00", "9.99", "150.00", "999999999.99"):
            bubble.set_balance(Balance("CNY", Decimal(value), Decimal("0"), Decimal(value), True))
            self.assertLessEqual(bubble.amount.font().pixelSize(), 40)
            self.assertGreaterEqual(bubble.amount.font().pixelSize(), 15)
            self.assertLessEqual(bubble.width(), 420)
        bubble.close()

    def test_balloon_shows_a_loading_state_before_the_first_answer(self):
        bubble = BalanceBubble()
        bubble.show_loading()
        self.assertEqual(bubble.value_text, "查询中…")
        bubble.close()

    def test_hover_shows_the_balance_balloon_next_to_the_pet(self):
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = PetWindow(DataStore(folder)); pet.show_all()
            pet.balance = Balance("CNY", Decimal("144.38"), Decimal("0"), Decimal("144.38"), True)
            pet._hovered(True); app.processEvents()
            self.assertTrue(pet.balance_bubble.isVisible())
            self.assertEqual(pet.balance_bubble.value_text, "¥144.38")
            screen = pet._screen_rect()
            self.assertGreaterEqual(pet.balance_bubble.x(), screen.x)
            self.assertLessEqual(pet.balance_bubble.x() + pet.balance_bubble.width(), screen.x + screen.width)
            pet.hide_overlays(); self.assertFalse(pet.balance_bubble.isVisible())
            pet.tray.hide(); pet.close()

    def test_balance_refresh_respects_the_cache_ttl(self):
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner") as runner:
            pet = PetWindow(DataStore(folder))
            pet.balance = Balance("CNY", Decimal("5"), Decimal("0"), Decimal("5"), True)
            pet.balance_fetched_at = time.monotonic()
            pet.refresh_balance_if_stale()
            runner.assert_not_called()
            pet.balance_fetched_at = time.monotonic() - 10_000
            pet.balance_runner = None
            pet.refresh_balance_if_stale()
            runner.assert_called_once()
            pet.tray.hide(); pet.close()

    def test_balance_failure_is_retried_rather_than_cached_forever(self):
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner") as runner:
            pet = PetWindow(DataStore(folder))
            pet.balance = None; pet.balance_error = "API Key 无效"
            pet.balance_fetched_at = time.monotonic()
            pet.refresh_balance_if_stale()
            runner.assert_not_called()
            pet.balance_fetched_at = time.monotonic() - 10_000
            pet.balance_runner = None
            pet.refresh_balance_if_stale()
            runner.assert_called_once()
            pet.tray.hide(); pet.close()

    def test_leaving_the_pet_hides_the_balloon_with_the_other_overlays(self):
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = PetWindow(DataStore(folder)); pet.show_all()
            pet._hovered(True); app.processEvents()
            self.assertTrue(pet.balance_bubble.isVisible())
            pet._hovered(False); pet._hide_overlays_if_outside()
            self.assertFalse(pet.balance_bubble.isVisible())
            pet.tray.hide(); pet.close()

    def test_a_visible_balloon_keeps_refreshing_on_the_tick(self):
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner") as runner:
            pet = PetWindow(DataStore(folder)); pet.show_all()
            pet.balance = Balance("CNY", Decimal("5"), Decimal("0"), Decimal("5"), True)
            pet.balance_fetched_at = time.monotonic() - 10_000
            pet._hovered(True); app.processEvents()
            runner.reset_mock(); pet.balance_runner = None
            pet._tick()
            runner.assert_called_once()          # a resting pointer still sees fresh numbers
            pet.hide_overlays(); pet.balance_runner = None
            pet._tick()
            runner.assert_called_once()          # hidden balloon stops querying
            pet.tray.hide(); pet.close()

    def test_the_oval_holds_the_number_inside_its_curve(self):
        """A manga oval cuts its corners: the digits must stay within the curve."""
        bubble = BalanceBubble(); bubble.show(); app.processEvents()
        for value in ("0.83", "126.47", "99999999.99"):
            bubble.set_balance(Balance("CNY", Decimal(value), Decimal("0"), Decimal(value), True))
            app.processEvents()
            width, height = bubble.width(), bubble.height()
            cx, cy, rx, ry = 2 + (width - 4) / 2, 2 + (height - 18) / 2, (width - 4) / 2, (height - 18) / 2
            rect = bubble.amount.geometry(); mid = rect.center().y()
            for x in (rect.left(), rect.right()):
                self.assertLessEqual(((x - cx) / rx) ** 2 + ((mid - cy) / ry) ** 2, 1.0,
                                     f"¥{value} at {width}x{height} pokes out of the oval")
        bubble.close()


def _send_mouse(widget, kind, global_pos, button, buttons):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    event = QMouseEvent(kind, QPointF(0, 0), QPointF(global_pos.x(), global_pos.y()), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(widget, event)


def _press(widget, global_pos):
    from PySide6.QtCore import QEvent, Qt
    _send_mouse(widget, QEvent.MouseButtonPress, global_pos, Qt.LeftButton, Qt.LeftButton)


def _move(widget, global_pos):
    from PySide6.QtCore import QEvent, Qt
    _send_mouse(widget, QEvent.MouseMove, global_pos, Qt.NoButton, Qt.LeftButton)


def _release(widget, global_pos):
    from PySide6.QtCore import QEvent, Qt
    _send_mouse(widget, QEvent.MouseButtonRelease, global_pos, Qt.LeftButton, Qt.NoButton)


class ChatDragTests(unittest.TestCase):
    """The pet stays draggable mid-conversation, and the chat travels with it."""

    def _chatting(self, folder):
        pet = PetWindow(DataStore(folder)); pet.show_all()
        pet.chat_active = True; pet.chat_input.open_panel(); pet._move_near_pet(pet.chat_input)
        pet.character.set_state("waiting"); app.processEvents()
        return pet

    def test_dragging_while_chatting_moves_pet_and_panels_without_ending_the_chat(self):
        from PySide6.QtCore import QPoint
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = self._chatting(folder)
            panel_offset = (pet.chat_input.x() - pet.x(), pet.chat_input.y() - pet.y())
            _press(pet.character, QPoint(600, 400)); _move(pet.character, QPoint(650, 400))
            first_pet = pet.pos()
            _move(pet.character, QPoint(680, 420))
            self.assertEqual((pet.x(), pet.y()), (first_pet.x() + 30, first_pet.y() + 20))
            self.assertEqual((pet.chat_input.x() - pet.x(), pet.chat_input.y() - pet.y()), panel_offset)
            _release(pet.character, QPoint(680, 420))
            self.assertTrue(pet.chat_active)                                # the chat is untouched
            self.assertEqual(pet.character.state, "waiting")                # no running animation
            self.assertEqual(pet.settings["pet_position"], [pet.x(), pet.y()])
            pet.tray.hide(); pet.close()

    def test_dragging_carries_the_message_balloon(self):
        from PySide6.QtCore import QPoint
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = self._chatting(folder)
            pet.bubble.begin(pet._bubble_anchor()); pet.bubble.enqueue("回复正在流式输出"); app.processEvents()
            _press(pet.character, QPoint(600, 400)); _move(pet.character, QPoint(650, 400))
            first = pet.bubble.pos()
            _move(pet.character, QPoint(690, 400))
            self.assertEqual(pet.bubble.pos(), first + QPoint(40, 0))       # balloon followed the pet
            self.assertEqual(pet.bubble.anchor, pet._bubble_anchor())       # anchor stays truthful
            pet.bubble.reveal_timer.stop(); pet.tray.hide(); pet.close()

    def test_clicking_the_pet_while_chatting_does_not_open_the_chooser(self):
        from PySide6.QtCore import QPoint
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = self._chatting(folder)
            _press(pet.character, QPoint(600, 400)); _release(pet.character, QPoint(600, 400))
            self.assertFalse(pet.chooser.isVisible())
            self.assertTrue(pet.chat_active)
            self.assertTrue(pet.chat_input.isVisible())
            pet.tray.hide(); pet.close()

    def test_a_click_outside_a_chat_still_opens_the_chooser(self):
        from PySide6.QtCore import QPoint
        with tempfile.TemporaryDirectory() as folder, patch("app.main_window.BalanceRunner"):
            pet = PetWindow(DataStore(folder)); pet.show_all(); app.processEvents()
            _press(pet.character, QPoint(600, 400)); _release(pet.character, QPoint(600, 400))
            self.assertTrue(pet.chooser.isVisible())
            pet.tray.hide(); pet.close()
