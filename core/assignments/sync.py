"""Turn platform assignments into todo tasks, without duplicates or resurrections."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from core.models import Task

from .base import Assignment
from .chaoxing import ChaoxingClient
from .config import AssignmentConfig, AssignmentState
from .yuketang import YuketangClient


# Synced homework is urgent by default: it should sit at the top of the list.
# Tasks the user types keep the neutral default (5).
ASSIGNMENT_PRIORITY = 1


@dataclass
class SyncReport:
    assignments: int = 0
    added: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = []
        if self.added:
            parts.append(f"新增 {self.added} 条")
        if self.updated:
            parts.append(f"更新 {self.updated} 条")
        head = "，".join(parts) if parts else "没有新作业"
        return head + ("；" + "；".join(self.errors) if self.errors else "")


def fetch_assignments(config: AssignmentConfig, now: datetime | None = None) -> tuple[list[Assignment], list[str]]:
    """Query every enabled platform; one broken platform must not stop the other.

    The two platforms run in parallel: a slow 学习通 scan must not delay the
    雨课堂 results (and vice versa), which keeps a startup sync short.
    """
    now = now or datetime.now()
    jobs: list[tuple[str, Callable[[], list[Assignment]]]] = []
    if config.chaoxing_enabled and config.chaoxing_user and config.chaoxing_password:
        jobs.append(("学习通", lambda: ChaoxingClient(config.chaoxing_user, config.chaoxing_password).fetch(now)))
    if config.yuketang_enabled and config.yuketang_sessionid:
        jobs.append(("雨课堂", lambda: YuketangClient(config.yuketang_sessionid, config.yuketang_region).assignments(now)))

    assignments: list[Assignment] = []
    errors: list[str] = []
    if not jobs:
        return assignments, errors
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = [(name, pool.submit(job)) for name, job in jobs]
        for name, future in futures:
            try:
                assignments += future.result()
            except Exception as exc:  # network, captcha, page change
                errors.append(f"{name}：{str(exc)[:160]}")
    return assignments, errors


def merge_into_tasks(tasks: list[Task], assignments: list[Assignment],
                     state: AssignmentState, now: datetime | None = None) -> SyncReport:
    """Create or refresh tasks, and remember what has already been placed.

    A key in `state.known` whose task no longer exists means the user completed
    or deleted it; it is skipped instead of being added again on the next sync.
    Synced tasks whose deadline has passed are dropped from the list (a manual
    task with a past deadline stays: the user owns that one).
    """
    now = now or datetime.now()
    report = SyncReport(assignments=len(assignments))
    known = set(state.known)
    kept = []
    for task in tasks:
        due = task.due_datetime
        if task.synced and due is not None and due < now:
            known.discard(f"{task.source}:{task.source_id}")  # an extended deadline may bring it back
            continue
        kept.append(task)
    tasks[:] = kept
    by_key = {(task.source, task.source_id): task for task in tasks if task.synced}
    for assignment in assignments:
        if not assignment.title and not assignment.course:
            continue
        name = assignment.task_name()
        due_text = assignment.due_at.isoformat() if assignment.due_at else None
        task = by_key.get((assignment.source, assignment.source_id))
        if task is not None:
            if task.name != name or task.due_at != due_text:
                task.name = name
                task.due_at = due_text
                task.touch()          # an extended deadline must reach the phone too
                report.updated += 1
            continue
        if assignment.key in known:
            report.skipped += 1
            continue
        task = Task.create(name, assignment.due_at, ASSIGNMENT_PRIORITY)
        task.source, task.source_id, task.kind = assignment.source, assignment.source_id, assignment.kind
        tasks.append(task)
        known.add(assignment.key)
        report.added += 1
    state.known = sorted(known)
    return report
