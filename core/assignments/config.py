"""Assignment sync config, stored next to the todo data.

Passwords and session cookies never sit on disk in plain text: they go through
the same Windows DPAPI helper the chat API key uses.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from core.chat import _atomic_text, _protect_secret, _unprotect_secret


@dataclass
class AssignmentConfig:
    chaoxing_enabled: bool = True
    chaoxing_user: str = ""
    chaoxing_password: str = ""
    yuketang_enabled: bool = True
    yuketang_region: str = "standard"
    yuketang_sessionid: str = ""
    auto_sync: bool = True

    @property
    def configured(self) -> bool:
        chaoxing = self.chaoxing_enabled and bool(self.chaoxing_user and self.chaoxing_password)
        yuketang = self.yuketang_enabled and bool(self.yuketang_sessionid)
        return chaoxing or yuketang


@dataclass
class AssignmentState:
    known: list[str] = field(default_factory=list)   # assignments already placed once
    last_sync: str = ""
    last_result: str = ""


class AssignmentStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "assignment_sync.json"

    def load(self) -> tuple[AssignmentConfig, AssignmentState]:
        raw: dict = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if not isinstance(raw, dict):
            raw = {}
        password = _unprotect_secret(str(raw.get("chaoxing_password", "")))
        sessionid = _unprotect_secret(str(raw.get("yuketang_sessionid", "")))
        config = AssignmentConfig(
            chaoxing_enabled=bool(raw.get("chaoxing_enabled", True)),
            chaoxing_user=str(raw.get("chaoxing_user", "")),
            chaoxing_password=password,
            yuketang_enabled=bool(raw.get("yuketang_enabled", True)),
            yuketang_region=str(raw.get("yuketang_region", "standard")) or "standard",
            yuketang_sessionid=sessionid,
            auto_sync=bool(raw.get("auto_sync", True)),
        )
        state = AssignmentState(
            known=[str(item) for item in (raw.get("known") or []) if item],
            last_sync=str(raw.get("last_sync", "")),
            last_result=str(raw.get("last_result", "")),
        )
        return config, state

    def save(self, config: AssignmentConfig, state: AssignmentState) -> None:
        payload = {
            "chaoxing_enabled": config.chaoxing_enabled,
            "chaoxing_user": config.chaoxing_user,
            "chaoxing_password": _protect_secret(config.chaoxing_password, machine_scope=True),
            "yuketang_enabled": config.yuketang_enabled,
            "yuketang_region": config.yuketang_region,
            "yuketang_sessionid": _protect_secret(config.yuketang_sessionid, machine_scope=True),
            "auto_sync": config.auto_sync,
            "known": state.known[-500:],
            "last_sync": state.last_sync,
            "last_result": state.last_result,
        }
        _atomic_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2))
