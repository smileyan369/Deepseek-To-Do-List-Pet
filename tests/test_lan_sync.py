"""Phone sync: the merge rules, without a socket or a Qt event loop."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from core.lan_sync import (LanSyncStore, build_response, iso_to_ms, merge_phone_payload,
                           ms_to_iso, priority_to_five, priority_to_three, remote_to_task,
                           task_to_remote)
from core.models import Task

# Realistic base so the conversions stay inside the range Windows can convert.
BASE = int(datetime.now().timestamp() * 1000)


def phone_task(task_id: str, title: str, *, due_ms: int = 0, prio: int = 2,
               updated_ms: int = 0, done: bool = False, deleted: bool = False) -> dict:
    return {"id": task_id, "title": title, "dueAt": due_ms, "prio": prio,
            "updatedAt": BASE + updated_ms, "done": done, "deleted": deleted}


def local_task(task_id: str, title: str, *, due: datetime | None = None,
               priority: int = 3, updated_ms: int = 0) -> Task:
    stamp = BASE + updated_ms
    return Task(task_id, title, due.isoformat() if due else None,
                ms_to_iso(stamp), 1, priority, updated_at=ms_to_iso(stamp))


class PriorityTest(unittest.TestCase):
    def test_five_levels_collapse_to_three(self):
        self.assertEqual([priority_to_three(p) for p in range(1, 6)], [1, 1, 2, 3, 3])

    def test_three_levels_expand_back(self):
        self.assertEqual([priority_to_five(p) for p in (1, 2, 3)], [1, 3, 5])


class ConversionTest(unittest.TestCase):
    def test_due_time_survives_a_round_trip(self):
        due = datetime(2026, 11, 25, 21, 5)
        task = local_task("t1", "写报告", due=due, priority=1)
        remote = task_to_remote(task)
        back = remote_to_task(remote)
        self.assertEqual(iso_to_ms(back.due_at), iso_to_ms(due.isoformat()))
        self.assertEqual(back.priority, 1)
        self.assertEqual(back.name, "写报告")

    def test_task_without_due_date_stays_without_one(self):
        back = remote_to_task(task_to_remote(local_task("t2", "随手记")))
        self.assertIsNone(back.due_at)


class MergeTest(unittest.TestCase):
    def test_new_phone_task_is_added(self):
        tasks, tombs, report = merge_phone_payload([], {}, {"tasks": [phone_task("a", "买牛奶")]})
        self.assertEqual([t.name for t in tasks], ["买牛奶"])
        self.assertEqual(report.added, 1)
        self.assertEqual(tombs, {})

    def test_newer_phone_edit_wins(self):
        tasks = [local_task("a", "旧标题", updated_ms=1_000)]
        merged, _, report = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("a", "新标题", updated_ms=2_000)]})
        self.assertEqual(merged[0].name, "新标题")
        self.assertEqual(report.updated, 1)

    def test_older_phone_edit_is_ignored(self):
        tasks = [local_task("a", "电脑上改的", updated_ms=3_000)]
        merged, _, report = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("a", "手机旧标题", updated_ms=2_000)]})
        self.assertEqual(merged[0].name, "电脑上改的")
        self.assertEqual(report.updated, 0)

    def test_phone_delete_removes_and_leaves_a_tombstone(self):
        tasks = [local_task("a", "要删的")]
        merged, tombs, report = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("a", "", updated_ms=5_000, deleted=True)]})
        self.assertEqual(merged, [])
        self.assertEqual(tombs["a"], BASE + 5_000)
        self.assertEqual(report.removed, 1)

    def test_finishing_on_the_phone_also_removes_it(self):
        tasks = [local_task("a", "做完了")]
        merged, tombs, _ = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("a", "做完了", updated_ms=5_000, done=True)]})
        self.assertEqual(merged, [])
        self.assertIn("a", tombs)

    def test_task_only_the_pet_has_is_kept(self):
        tasks = [local_task("a", "电脑上的")]
        merged, _, report = merge_phone_payload(tasks, {}, {"tasks": []})
        self.assertEqual(len(merged), 1)
        self.assertEqual(report.kept, 1)

    def test_deleted_here_is_not_resurrected_by_an_older_phone_copy(self):
        tombs = {"a": BASE + 9_000}
        merged, kept_tombs, _ = merge_phone_payload(
            [], tombs, {"tasks": [phone_task("a", "幽灵", updated_ms=1_000)]})
        self.assertEqual(merged, [])
        self.assertEqual(kept_tombs["a"], BASE + 9_000)

    def test_a_newer_phone_recreation_beats_an_old_tombstone(self):
        tombs = {"a": BASE + 1_000}
        merged, kept_tombs, _ = merge_phone_payload(
            [], tombs, {"tasks": [phone_task("a", "重新建的", updated_ms=5_000)]})
        self.assertEqual([t.name for t in merged], ["重新建的"])
        self.assertNotIn("a", kept_tombs)

    def test_untitled_phone_task_is_skipped(self):
        merged, _, _ = merge_phone_payload([], {}, {"tasks": [phone_task("a", "   ")]})
        self.assertEqual(merged, [])

    def test_malformed_payload_entries_are_ignored(self):
        merged, _, _ = merge_phone_payload(
            [], {}, {"tasks": [None, "x", {"id": ""}, {"title": "没有 id"}]})
        self.assertEqual(merged, [])

    def test_round_trip_through_the_response(self):
        tasks = [local_task("a", "电脑上的", due=datetime.now() + timedelta(hours=2))]
        merged, tombs, _ = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("b", "手机上的", updated_ms=2_000)]})
        response = build_response(merged, tombs)
        ids = {item["id"] for item in response["tasks"]}
        self.assertEqual(ids, {"a", "b"})
        for item in response["tasks"]:
            self.assertIn("updatedAt", item)
            self.assertFalse(item["deleted"])

    def test_response_carries_tombstones_so_the_phone_can_drop_them(self):
        response = build_response([], {"gone": BASE + 7_000})
        self.assertEqual(len(response["tasks"]), 1)
        self.assertTrue(response["tasks"][0]["deleted"])
        self.assertEqual(response["tasks"][0]["updatedAt"], BASE + 7_000)


class FiveLevelPriorityTest(unittest.TestCase):
    def test_phone_that_speaks_five_levels_keeps_1_to_5(self):
        for level in range(1, 6):
            raw = phone_task("x", "任务", prio=level)
            task = remote_to_task(raw, prio_scale=5)
            self.assertEqual(task.priority, level)
            self.assertEqual(task_to_remote(task)["prio"], level)

    def test_legacy_phone_still_collapses(self):
        task = remote_to_task(phone_task("x", "任务", prio=3), prio_scale=3)
        self.assertEqual(task.priority, 5)

    def test_merge_honours_the_declared_scale(self):
        merged, _, _ = merge_phone_payload(
            [], {}, {"prioScale": 5, "tasks": [phone_task("a", "四档", prio=4)]})
        self.assertEqual(merged[0].priority, 4)

    def test_merge_defaults_to_legacy_scale(self):
        merged, _, _ = merge_phone_payload(
            [], {}, {"tasks": [phone_task("a", "三档", prio=2)]})
        self.assertEqual(merged[0].priority, 3)


class LegacyPhoneTest(unittest.TestCase):
    def test_three_level_phone_cannot_lower_priority(self):
        tasks = [local_task("a", "旧任务", priority=2)]
        merged, _, _ = merge_phone_payload(
            tasks, {}, {"tasks": [phone_task("a", "旧任务", prio=2, updated_ms=9_000)]})
        self.assertEqual(merged[0].priority, 2, "三档手机不该把 2 档改掉")
        self.assertEqual(merged[0].name, "旧任务")

    def test_five_level_phone_may_change_it(self):
        tasks = [local_task("a", "旧任务", priority=2)]
        merged, _, _ = merge_phone_payload(
            tasks, {},
            {"prioScale": 5, "tasks": [phone_task("a", "旧任务", prio=4, updated_ms=9_000)]})
        self.assertEqual(merged[0].priority, 4)


class StoreTest(unittest.TestCase):
    def test_token_survives_a_restart(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            first = LanSyncStore(Path(folder)).load()
            self.assertTrue((Path(folder) / "lan_sync.json").exists(),
                            "第一次读取后就应该把配置落盘")
            second = LanSyncStore(Path(folder)).load()
            self.assertEqual(first.token, second.token)
            self.assertGreaterEqual(len(first.token), 10)


if __name__ == "__main__":
    unittest.main()
