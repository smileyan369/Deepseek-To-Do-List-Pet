import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core.assignments import (Assignment, AssignmentConfig, AssignmentState, AssignmentStore,
                              datetime_near, merge_into_tasks)
from core.assignments.chaoxing import parse_work_window
from core.assignments.yuketang import YuketangClient, _ok
from core.models import Task


def assignment(key="x", title="作业一", due=None, course="课程", source="chaoxing", kind="作业"):
    return Assignment(source=source, source_id=key, course=course, title=title, due_at=due, kind=kind)


class AssignmentCoreTests(unittest.TestCase):
    def test_datetime_near_prefers_upcoming_and_treats_far_dates_as_backlog(self):
        now = datetime(2026, 11, 17, 10, 0)
        self.assertEqual(datetime_near(now, 11, 28, 23, 59), datetime(2026, 11, 28, 23, 59))
        self.assertEqual(datetime_near(now, 4, 7, 9, 5), datetime(2026, 4, 7, 9, 5))  # last semester
        self.assertEqual(datetime_near(datetime(2026, 12, 20, 8, 0), 1, 5, 22, 0), datetime(2027, 1, 5, 22, 0))

    def test_chaoxing_window_uses_the_end_as_deadline(self):
        plain = "状态 未交 作答时间: 11-09 16:00 至 11-16 14:20 得分 --"
        self.assertEqual(parse_work_window(plain, datetime(2026, 11, 17, 10, 0)), datetime(2026, 11, 16, 14, 20))
        self.assertIsNone(parse_work_window("没有时间信息", datetime(2026, 11, 17, 10, 0)))

    def test_task_round_trip_keeps_sync_identity(self):
        task = Task.create("【学习通·作业】高数 第三章", datetime(2026, 12, 1, 23, 59))
        task.source, task.source_id, task.kind = "chaoxing", "267:581", "作业"
        restored = Task.from_dict(json.loads(json.dumps(task.to_dict(), ensure_ascii=False)))
        self.assertTrue(restored.synced)
        self.assertEqual((restored.source, restored.source_id, restored.kind), ("chaoxing", "267:581", "作业"))

    def test_merge_adds_updates_and_never_resurrects(self):
        tasks, state = [], AssignmentState()
        due = datetime.now() + timedelta(days=2)
        report = merge_into_tasks(tasks, [assignment("1", due=due)], state)
        self.assertEqual((report.added, len(tasks)), (1, 1))
        self.assertEqual(tasks[0].source, "chaoxing")
        self.assertEqual(tasks[0].priority, 1)  # synced homework is most important
        self.assertEqual(tasks[0].due_at, due.isoformat())

        report = merge_into_tasks(tasks, [assignment("1", due=due)], state)
        self.assertEqual((report.added, report.updated), (0, 0))

        later = due + timedelta(days=2)
        report = merge_into_tasks(tasks, [assignment("1", due=later)], state)
        self.assertEqual((report.added, report.updated), (0, 1))
        self.assertEqual(tasks[0].due_at, later.isoformat())

        tasks.clear()  # the user completed or deleted it
        report = merge_into_tasks(tasks, [assignment("1", due=later)], state)
        self.assertEqual((report.added, report.skipped, len(tasks)), (0, 1, 0))

    def test_yuketang_status_normalises_three_shapes(self):
        self.assertTrue(_ok({"code": 0})[0])
        self.assertTrue(_ok({"errcode": 0})[0])
        self.assertTrue(_ok({"success": True})[0])
        self.assertFalse(_ok({"code": 50000, "msg": "请登录"})[0])

    def test_yuketang_collects_unfinished_current_term_work(self):
        client = YuketangClient("x" * 24)
        client.verify = lambda: {}
        client.courses = lambda: [
            {"classroom_id": "c1", "course_id": "k1", "name": "高等数学", "term": 202601},
            {"classroom_id": "c0", "course_id": "k0", "name": "旧学期课", "term": 202502},
        ]
        future = (datetime.now() + timedelta(days=5)).timestamp() * 1000
        past = (datetime.now() - timedelta(days=5)).timestamp() * 1000

        def fake_call(path, query=None, method="GET", body=None, timeout=30.0):
            if query["classroom_id"] == "c0":
                return {"course_progress": [{"section_leaf_list": [
                    {"id": "old", "name": "旧作业", "leaf_type": 6, "score_deadline": future,
                     "progress": {"status": "未开始"}}]}]}
            return {"course_progress": [{"section_leaf_list": [
                {"id": "l1", "name": "第三章作业", "leaf_type": 6, "score_deadline": future,
                 "progress": {"status": "未开始"}},
                {"id": "l2", "name": "过期未交", "leaf_type": 6, "score_deadline": past,
                 "progress": {"status": "未开始"}},
                {"id": "l3", "name": "视频", "leaf_type": 0, "score_deadline": future,
                 "progress": {"status": "未开始"}},
                {"id": "l4", "name": "已完成", "leaf_type": 6, "score_deadline": future,
                 "progress": {"status": "已完成", "done": 1}},
                {"id": "l5", "name": "补交", "leaf_type": 19, "score_deadline": 0,
                 "progress": {"status": "未开始"}},
            ]}]}

        client._call = fake_call
        found = client.assignments()
        self.assertEqual([item.title for item in found], ["第三章作业", "补交"])
        self.assertEqual(found[0].source, "yuketang")
        self.assertTrue(found[0].source_id.startswith("c1:"))

    def test_merge_drops_expired_synced_tasks_but_keeps_manual_ones(self):
        now = datetime(2026, 11, 17, 10, 0)
        expired = Task("a", "旧作业", (now - timedelta(days=1)).isoformat(), now.isoformat(), 1,
                       5, "chaoxing", "1", "作业")
        manual = Task("b", "自己的事", (now - timedelta(days=1)).isoformat(), now.isoformat(), 2)
        state = AssignmentState(known=["chaoxing:1"])
        tasks = [expired, manual]
        merge_into_tasks(tasks, [], state, now=now)
        self.assertEqual([task.name for task in tasks], ["自己的事"])
        self.assertNotIn("chaoxing:1", state.known)

        extended = assignment("1", due=now + timedelta(days=2))
        report = merge_into_tasks(tasks, [extended], state, now=now)
        self.assertEqual(report.added, 1)  # an extended deadline may come back

    def test_store_encrypts_secrets_and_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            store = AssignmentStore(Path(folder))
            config = AssignmentConfig(chaoxing_user="19800000000", chaoxing_password="秘密密码",
                                      yuketang_sessionid="abcdefgh12345678")
            state = AssignmentState(known=["chaoxing:1"], last_sync="2026-11-17 10:00")
            store.save(config, state)
            raw = (Path(folder) / "assignment_sync.json").read_text(encoding="utf-8")
            self.assertNotIn("秘密密码", raw)
            self.assertNotIn("abcdefgh12345678", raw)
            loaded, restored = store.load()
            self.assertEqual(loaded.chaoxing_password, "秘密密码")
            self.assertEqual(loaded.yuketang_sessionid, "abcdefgh12345678")
            self.assertEqual(restored.known, ["chaoxing:1"])
            self.assertEqual(restored.last_sync, "2026-11-17 10:00")


if __name__ == "__main__":
    unittest.main()
