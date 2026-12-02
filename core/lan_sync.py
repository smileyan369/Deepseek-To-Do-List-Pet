"""Phone sync over the local network.

The desktop pet is the server: the phone posts its whole task list, this module
merges it by last-write-wins, and the merged list goes back. Nothing leaves the
LAN, and the only thing both sides need to agree on is the token.

Deletions need a little care: the pet has no "done" state (a finished task is
just removed), so a removed task would look identical to a task the phone has
never seen. `tombstones` remembers removals with a timestamp, and travels to the
phone so it can drop the same task.
"""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from core.chat import _atomic_text
from core.models import Task

DEFAULT_PORT = 8765
APK_NAME = "deskpet-todo.apk"


# --------------------------------------------------------------------- config

@dataclass
class LanSyncConfig:
    enabled: bool = False
    port: int = DEFAULT_PORT
    token: str = ""
    last_sync: str = ""
    last_result: str = ""


class LanSyncStore:
    """Config lives beside data.json; the token has to be readable to show it on screen."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "lan_sync.json"

    def load(self) -> LanSyncConfig:
        exists = self.path.exists()
        raw: dict = {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError):
            pass
        token = str(raw.get("token") or "")
        if not token:
            token = new_token()
        port = raw.get("port", DEFAULT_PORT)
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        if not 1024 <= port <= 65535:
            port = DEFAULT_PORT
        config = LanSyncConfig(
            enabled=bool(raw.get("enabled", True)),
            port=port,
            token=token,
            last_sync=str(raw.get("last_sync") or ""),
            last_result=str(raw.get("last_result") or ""),
        )
        if not exists:
            # Persist right away: a token that only lives in memory changes on
            # every launch and silently breaks the phone's saved copy.
            try:
                self.save(config)
            except OSError:
                pass
        return config

    def save(self, config: LanSyncConfig, tombstones: dict | None = None) -> None:
        payload = {
            "enabled": config.enabled,
            "port": config.port,
            "token": config.token,
            "last_sync": config.last_sync,
            "last_result": config.last_result,
            "tombstones": tombstones or {},
        }
        _atomic_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2))

    def load_tombstones(self) -> dict[str, int]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("tombstones") or {}
            return {str(k): int(v) for k, v in items.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}


def new_token() -> str:
    """Short enough to retype on a phone, long enough not to be guessed."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


# ------------------------------------------------------------------ conversion

def ms_to_iso(ms: int) -> str:
    try:
        moment = datetime.fromtimestamp(ms / 1000)
    except (OSError, OverflowError, ValueError):
        moment = datetime(1970, 1, 1)
    return moment.isoformat(timespec="milliseconds")


def iso_to_ms(text: str) -> int:
    try:
        value = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return 0
    try:
        return int(value.timestamp() * 1000)
    except (OSError, OverflowError, ValueError):
        # Windows' mktime refuses times that land before 1970 in UTC, which a
        # phone with a skewed clock (or an epoch-0 timestamp) can produce.
        base = datetime(1970, 1, 1, tzinfo=value.tzinfo) if value.tzinfo else datetime(1970, 1, 1)
        return int((value - base).total_seconds() * 1000)


def priority_to_three(priority: int) -> int:
    """Pet keeps five levels; the phone shows three."""
    if priority <= 2:
        return 1
    return 2 if priority == 3 else 3


def priority_to_five(three: int) -> int:
    return {1: 1, 2: 3, 3: 5}.get(int(three or 2), 3)


def task_to_remote(task: Task) -> dict:
    return {
        "id": task.id,
        "title": task.name,
        "dueAt": iso_to_ms(task.due_at) if task.due_at else 0,
        "prio": task.priority,
        "updatedAt": iso_to_ms(task.updated_at or task.created_at),
        "done": False,
        "deleted": False,
    }


def remote_to_task(raw: dict, prio_scale: int = 3) -> Task | None:
    task_id = str(raw.get("id") or "").strip()
    title = str(raw.get("title") or "").strip()
    if not task_id or not title:
        return None
    due_ms = int(raw.get("dueAt") or 0)
    stamp = ms_to_iso(int(raw.get("updatedAt") or 0) or int(datetime.now().timestamp() * 1000))
    raw_prio = raw.get("prio", 2)
    if prio_scale >= 5:
        priority = max(1, min(5, int(raw_prio or 3)))     # the phone speaks 1..5
    else:
        priority = priority_to_five(raw_prio)             # legacy 3-level phone
    task = Task(task_id, title, ms_to_iso(due_ms) if due_ms > 0 else None,
                stamp, secrets.randbits(63), priority,
                updated_at=stamp)
    return task


# --------------------------------------------------------------------- merging

@dataclass
class MergeReport:
    added: int = 0
    updated: int = 0
    removed: int = 0
    kept: int = 0

    def summary(self) -> str:
        parts = []
        if self.added:
            parts.append(f"手机新增 {self.added}")
        if self.updated:
            parts.append(f"手机更新 {self.updated}")
        if self.removed:
            parts.append(f"手机删除 {self.removed}")
        head = "，".join(parts) if parts else "没有变化"
        return f"{head}（电脑端共 {self.kept} 条）"


def merge_phone_payload(tasks: list[Task], tombstones: dict[str, int],
                        payload: dict) -> tuple[list[Task], dict[str, int], MergeReport]:
    """Apply the phone's list onto the pet's list. Returns new state + a report.

    Rules, in order of what wins:
    - a phone tombstone removes the task here (the phone is explicit about it);
    - a task the pet does not have is added unless the pet deleted it after;
    - a task both sides have follows the newer timestamp;
    - a task only the pet has is kept and will travel back on the response.
    """
    report = MergeReport()
    by_id = {task.id: task for task in tasks}
    tombs = dict(tombstones)
    try:
        prio_scale = int(payload.get("prioScale") or 3)
    except (TypeError, ValueError):
        prio_scale = 3

    for raw in payload.get("tasks") or []:
        if not isinstance(raw, dict):
            continue
        task_id = str(raw.get("id") or "")
        if not task_id:
            continue
        stamp = int(raw.get("updatedAt") or 0)

        if raw.get("deleted"):
            if task_id in by_id:
                by_id.pop(task_id)
                tombs[task_id] = stamp or now_ms()
                report.removed += 1
            continue

        # The phone removes finished tasks too (it marks them done instead of
        # deleting), and the pet has no done state, so done means gone here.
        if raw.get("done"):
            if task_id in by_id:
                by_id.pop(task_id)
                tombs[task_id] = stamp or now_ms()
                report.removed += 1
            continue

        incoming = remote_to_task(raw, prio_scale)
        if incoming is None:
            continue

        local = by_id.get(task_id)
        if local is None:
            if tombs.get(task_id, 0) >= stamp:
                continue                      # deleted here after the phone's edit
            by_id[task_id] = incoming
            tombs.pop(task_id, None)
            report.added += 1
            continue

        local_stamp = iso_to_ms(local.updated_at or local.created_at)
        if stamp > local_stamp:
            local.name = incoming.name
            local.due_at = incoming.due_at
            # A legacy three-level phone cannot express 4 or 2, so it is not
            # allowed to overwrite the priority on an existing task.
            if prio_scale >= 5:
                local.priority = incoming.priority
            local.updated_at = incoming.updated_at
            report.updated += 1

    report.kept = len(by_id)
    return list(by_id.values()), tombs, report


def build_response(tasks: list[Task], tombstones: dict[str, int]) -> dict:
    """The pet's whole state: live tasks plus tombstones the phone must drop."""
    items = [task_to_remote(task) for task in tasks]
    for task_id, stamp in tombstones.items():
        items.append({"id": task_id, "title": "", "dueAt": 0, "prio": 3,
                      "updatedAt": stamp, "done": False, "deleted": True})
    return {"ok": True, "version": 1, "prioScale": 5, "tasks": items,
            "serverTime": now_ms()}


def now_ms() -> int:
    return int(datetime.now().timestamp() * 1000)


# ------------------------------------------------------------------ http server

def local_ip() -> str:
    """Best-effort LAN address, without sending a single packet."""
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        address = sock.getsockname()[0]
        sock.close()
        return address
    except OSError:
        return "127.0.0.1"


_TAILSCALE_CACHE: dict[str, str] = {}


def tailscale_ip() -> str:
    """This machine's Tailscale IPv4, or "" when it is not on a tailnet.

    The address is stable for the life of the node, so the phone can keep using
    it from any network - that is what makes cross-network sync work without a
    tunnel, a public IP or a relay. Cached: the whole app asks for it once.
    """
    import shutil
    import subprocess

    cached = _TAILSCALE_CACHE.get("value")
    if cached is not None:
        return cached
    candidates = [shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe"]
    for exe in candidates:
        if not exe:
            continue
        try:
            done = subprocess.run([exe, "ip", "-4"], capture_output=True,
                                  text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in (done.stdout or "").splitlines():
            address = line.strip()
            if address and address[0].isdigit() and "." in address:
                _TAILSCALE_CACHE["value"] = address
                return address
    _TAILSCALE_CACHE["value"] = ""
    return ""


def apk_path() -> Path | None:
    """Where the phone installer lives: repo checkout, exe folder, or working dir."""
    import sys

    roots = [Path(__file__).resolve().parent.parent, Path.cwd()]
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(sys.executable).resolve().parent)
    candidates = []
    for root in roots:
        candidates.append(root / "mobile" / "build" / APK_NAME)
        candidates.append(root / APK_NAME)
    for path in candidates:
        if path.is_file():
            return path
    return None


INSTALL_HTML = """<!doctype html><meta charset="utf-8">
<title>桌宠待办 · 手机安装</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 *{{box-sizing:border-box}}
 body{{font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;background:#f4fafd;
      color:#143364;margin:0;padding:18px;line-height:1.65}}
 .card{{background:#fff;border:1px solid #dcebf4;border-radius:16px;padding:20px;
       max-width:420px;margin:0 auto}}
 h1{{font-size:20px;margin:0 0 6px}}
 .hint{{color:#6b8299;font-size:13px;margin:8px 0}}
 .kv{{display:flex;justify-content:space-between;align-items:center;gap:10px;
      background:#f4fafd;border-radius:10px;padding:10px 12px;margin:6px 0;font-size:13px}}
 .kv span{{color:#6b8299;flex:0 0 auto}}
 code{{font-family:ui-monospace,Consolas,monospace;font-size:13px;color:#143364;
       user-select:all;-webkit-user-select:all;min-width:0;overflow-wrap:anywhere;text-align:right}}
 a.btn{{display:block;text-align:center;background:#35c9d0;color:#10243f;border:1px solid #1f8fa5;
       text-decoration:none;padding:15px;border-radius:12px;font-weight:600;margin:16px 0 10px}}
 img{{display:block;margin:16px auto 0;width:200px;height:200px;image-rendering:pixelated}}
</style>
<div class="card">
  <h1>桌宠待办</h1>
  <p class="hint">装好后在 App 的「设置」里填这两项：</p>
  <div class="kv"><span>局域网</span><code>{host}</code></div>
  {ts_row}
  <div class="kv"><span>令牌</span><code>{token}</code></div>
  <a class="btn" href="/app.apk">下载 APK</a>
  {ts_hint}
  <p class="hint">局域网地址只在同一个 WiFi 下有效。装完记得允许通知和「闹钟和提醒」，
  不然提醒会被系统拖晚。</p>
  <img src="/qr.png" alt="" onerror="this.remove()">
</div>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "DeskPetSync/1.0"

    # -- plumbing -----------------------------------------------------------
    def log_message(self, fmt, *args):  # keep the console quiet
        return

    @property
    def owner(self) -> "LanSyncServer":
        return self.server.owner  # type: ignore[attr-defined]

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authorized(self) -> bool:
        return self.headers.get("X-Pet-Token", "") == self.owner.config.token

    # -- routes -------------------------------------------------------------
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            self._json(200, {"ok": True, "service": "deskpet-sync",
                             "version": 1, "tasks": self.owner.task_count()})
            return
        if path in ("/", "/install"):
            port = self.owner.config.port
            reachable = self.owner.tailscale
            ts_row = (f'<div class="kv"><span>Tailscale</span>'
                      f'<code>{reachable}:{port}</code></div>') if reachable else ""
            ts_hint = ('<p class="hint">出门在外（4G 或别的 WiFi）用 Tailscale 那一行，'
                       '手机上也装 Tailscale 并登录同一个账号即可。</p>') if reachable else ""
            body = INSTALL_HTML.format(host=f"{local_ip()}:{port}",
                                       ts_row=ts_row, ts_hint=ts_hint,
                                       token=self.owner.config.token)
            self._send(200, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/qr.png":
            png = self.owner.qr_png()
            if png is None:
                self._send(404, b"no qr", "text/plain")
            else:
                self._send(200, png, "image/png")
            return
        if path == "/app.apk":
            file = apk_path()
            if file is None:
                self._json(404, {"ok": False, "error": "APK 还没打包，见 mobile/build.ps1"})
                return
            self._send(200, file.read_bytes(), "application/vnd.android.package-archive")
            return
        if path == "/tasks":
            if not self._authorized():
                self._json(401, {"ok": False, "error": "bad token"})
                return
            payload = self.owner.snapshot()
            self._json(200, payload if payload is not None else {"ok": False})
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path != "/sync":
            self._json(404, {"ok": False, "error": "not found"})
            return
        if not self._authorized():
            self._json(401, {"ok": False, "error": "bad token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 4 * 1024 * 1024:
                raise ValueError("bad length")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("bad body")
        except (ValueError, UnicodeDecodeError) as exc:
            self._json(400, {"ok": False, "error": f"bad request: {exc}"})
            return

        result = self.owner.handle_sync(payload)
        self._json(200 if result.get("ok") else 500, result)


class _Server(ThreadingHTTPServer):
    """A phone that drops the connection is normal; don't print a traceback."""

    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys

        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class LanSyncServer:
    """Runs the HTTP server on a daemon thread; all task access goes through callbacks."""

    def __init__(self, config: LanSyncConfig,
                 on_sync: Callable[[dict], dict],
                 on_snapshot: Callable[[], dict | None],
                 task_count: Callable[[], int]):
        self.config = config
        self.on_sync = on_sync
        self.on_snapshot = on_snapshot
        self.task_count = task_count
        self.tailscale = tailscale_ip()
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.error = ""

    @property
    def running(self) -> bool:
        return self.httpd is not None

    def start(self) -> bool:
        if self.httpd is not None:
            return True
        try:
            httpd = _Server(("0.0.0.0", self.config.port), _Handler)
        except OSError as exc:
            self.error = f"端口 {self.config.port} 用不了：{exc}"
            return False
        httpd.daemon_threads = True
        httpd.owner = self  # type: ignore[attr-defined]
        self.httpd = httpd
        self.thread = threading.Thread(target=httpd.serve_forever, daemon=True,
                                       name="deskpet-lan-sync")
        self.thread.start()
        self.error = ""
        return True

    def stop(self) -> None:
        if self.httpd is None:
            return
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except OSError:
            pass
        self.httpd = None
        self.thread = None

    def restart(self, config: LanSyncConfig) -> bool:
        self.stop()
        self.config = config
        return self.start()

    def handle_sync(self, payload: dict) -> dict:
        try:
            return self.on_sync(payload)
        except Exception as exc:  # a broken merge must not kill the server
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def snapshot(self) -> dict | None:
        return self.on_snapshot()

    def qr_png(self) -> bytes | None:
        """QR of the install URL, drawn lazily so a missing Pillow never breaks sync."""
        try:
            import io

            import qrcode

            url = f"http://{local_ip()}:{self.config.port}/"
            image = qrcode.make(url).get_image()
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
        except Exception:
            return None
