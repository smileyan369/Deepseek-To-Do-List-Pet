"""Shared types for the assignment sync (学习通 / 雨课堂 → todo tasks)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

SOURCE_LABELS = {"chaoxing": "学习通", "yuketang": "雨课堂"}


@dataclass
class Assignment:
    source: str            # "chaoxing" / "yuketang"
    source_id: str         # stable per platform: course + work id
    course: str
    title: str
    due_at: datetime | None = None
    kind: str = "作业"
    detail_url: str = ""

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_id}"

    def task_name(self) -> str:
        # The platform is deliberately left out: the list is for the student,
        # not for provenance, and the course/title already say what it is.
        return " ".join(part for part in (self.course, self.title) if part).strip()[:120]


class AssignmentError(RuntimeError):
    """A platform refused the query; the message is shown to the user."""


def datetime_near(now: datetime, month: int, day: int, hour: int = 23, minute: int = 59) -> datetime:
    """Platforms print MM-DD HH:MM without a year; pick the most plausible year.

    A date within the next two months is taken as upcoming; anything further away
    is treated as a past deadline from an earlier semester instead of a future
    one (a May date read in November is last semester's backlog, not next year's
    homework).
    """
    candidates = []
    for year in (now.year - 1, now.year, now.year + 1):
        try:
            candidates.append(datetime(year, month, day, hour, minute))
        except ValueError:
            continue
    upcoming = [value for value in candidates if value >= now - timedelta(days=1)]
    if upcoming:
        nearest = min(upcoming, key=lambda value: value - now)
        if nearest - now <= timedelta(days=60):
            return nearest
    past = [value for value in candidates if value < now]
    if past:
        return max(past)
    return min(candidates, key=lambda value: abs(value - now))
