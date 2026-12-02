"""Assignment sync: 学习通 and 雨课堂 read-only readers plus the task merger."""

from .base import SOURCE_LABELS, Assignment, AssignmentError, datetime_near
from .config import AssignmentConfig, AssignmentState, AssignmentStore
from .sync import SyncReport, fetch_assignments, merge_into_tasks

__all__ = [
    "SOURCE_LABELS", "Assignment", "AssignmentError", "datetime_near",
    "AssignmentConfig", "AssignmentState", "AssignmentStore",
    "SyncReport", "fetch_assignments", "merge_into_tasks",
]
