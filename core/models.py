from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import uuid4
import random


# 1 is the most important, 5 the least. 3 (普通) is the neutral default so a
# task grabbed in a hurry lands in the middle instead of at the very bottom.
PRIORITY_MIN = 1
PRIORITY_MAX = 5
DEFAULT_PRIORITY = 3
PRIORITY_LABELS = {1: "最重要", 2: "重要", 3: "普通", 4: "次要", 5: "最低"}


def clamp_priority(value: object) -> int:
    """Coerce stored or user input into 1..5; malformed values become the default."""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_PRIORITY
    return max(PRIORITY_MIN, min(PRIORITY_MAX, number))


@dataclass
class Task:
    id: str
    name: str
    due_at: str | None
    created_at: str
    sort_key: int
    priority: int = DEFAULT_PRIORITY
    # Where a synced assignment came from. Empty means a task the user typed.
    source: str = ""
    source_id: str = ""
    kind: str = ""
    # Bumped on every edit so the phone and the PC can agree on who changed last.
    updated_at: str = ""

    def __post_init__(self):
        self.priority = clamp_priority(self.priority)

    @property
    def due_datetime(self) -> datetime | None:
        return datetime.fromisoformat(self.due_at) if self.due_at else None

    @property
    def synced(self) -> bool:
        return bool(self.source and self.source_id)

    def touch(self) -> None:
        self.updated_at = datetime.now().isoformat(timespec="milliseconds")

    @classmethod
    def create(cls, name: str, due_at: datetime | None, priority: int = DEFAULT_PRIORITY) -> "Task":
        now = datetime.now().replace(second=0, microsecond=0)
        return cls(str(uuid4()), name.strip(), due_at.isoformat() if due_at else None,
                   now.isoformat(), random.SystemRandom().randint(0, 2**63 - 1),
                   clamp_priority(priority), updated_at=now.isoformat())

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Task":
        return cls(str(raw["id"]), str(raw["name"]), raw.get("due_at"),
                   str(raw["created_at"]), int(raw["sort_key"]),
                   raw.get("priority", DEFAULT_PRIORITY),
                   str(raw.get("source") or ""), str(raw.get("source_id") or ""),
                   str(raw.get("kind") or ""),
                   str(raw.get("updated_at") or raw.get("created_at") or ""))



def task_sort_key(task: Task) -> tuple:
    """Most important first; inside a level, due tasks by time, then name length.

    Priority outranks the deadline on purpose: a 重要 task with no deadline still
    sits above a 最低 task that is due soon. The deadline order only breaks ties
    within the same priority.
    """
    return (task.priority, task.due_at is None, task.due_at or "", len(task.name), task.sort_key)


def sorted_tasks(tasks: list[Task]) -> list[Task]:
    return sorted(tasks, key=task_sort_key)


def current_minute(now: datetime | None = None) -> datetime:
    return (now or datetime.now()).replace(second=0, microsecond=0)
