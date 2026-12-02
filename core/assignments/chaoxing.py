"""学习通 (Chaoxing) read-only assignment reader.

Login is the documented AES form post; homework lists and their 作答时间 window
come from the student pages. Only `未交` entries are returned, and deadlines in
the past are dropped so a backlog from last semester cannot flood the list.
Every request is a GET/query; nothing is submitted or signed in.
"""

from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime, timedelta

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from .base import Assignment, AssignmentError, datetime_near

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_AES_KEY = b"u2oh6Vu^HWe4_AES"
_WORK_WINDOW = re.compile(r"作答时间[:：]?\s*(\d{2})-(\d{2}) (\d{2}):(\d{2})\s*至\s*(\d{2})-(\d{2}) (\d{2}):(\d{2})")


def _encrypt(text: str) -> str:
    return base64.b64encode(AES.new(_AES_KEY, AES.MODE_CBC, _AES_KEY).encrypt(pad(text.encode(), 16))).decode()


def _text(response: requests.Response) -> str:
    return response.content.decode("utf-8", "replace")


def _clean(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def parse_work_window(plain: str, now: datetime) -> datetime | None:
    """Read the `作答时间 ... 至 MM-DD HH:MM` deadline; the end is the deadline."""
    match = _WORK_WINDOW.search(plain)
    if not match:
        return None
    month, day, hour, minute = (int(match.group(5)), int(match.group(6)),
                                int(match.group(7)), int(match.group(8)))
    return datetime_near(now, month, day, hour, minute)


class ChaoxingClient:
    def __init__(self, user: str, password: str):
        self.user = (user or "").strip()
        self.password = password or ""
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://passport2.chaoxing.com/login?fid=&refer=https%3A%2F%2Fi.chaoxing.com",
        })
        self.fid = ""

    # ---- auth ----

    def login(self) -> None:
        if not self.user or not self.password:
            raise AssignmentError("未填写学习通手机号和密码")
        response = self.session.post("https://passport2.chaoxing.com/fanyalogin", timeout=25, data={
            "fid": "-1", "uname": _encrypt(self.user), "password": _encrypt(self.password),
            "refer": "https://i.chaoxing.com", "t": "true", "forbidotherlogin": "0",
            "validate": "", "doubleFactorLogin": "0", "independentId": "0",
        })
        try:
            body = json.loads(response.content.decode("gbk", "replace"))
        except ValueError:
            body = {}
        if not body.get("status"):
            message = body.get("msg2") or body.get("msg") or "账号或密码错误，或需要验证码"
            raise AssignmentError(f"学习通登录失败：{message}")
        base = _text(self.session.get("https://i.chaoxing.com/base", timeout=25))
        found = re.search(r"fid\s*=\s*'?(\d+)", base)
        if not found:
            raise AssignmentError("学习通登录后没有找到学校 fid，可能需要先在网页完成验证")
        self.fid = found.group(1)

    # ---- data ----

    def courses(self) -> list[dict]:
        html = _text(self.session.get(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata",
            params={"courseType": "1", "courseFid": self.fid}, timeout=25))
        names = {}
        for match in re.finditer(
                r'href="([^"]*stucoursemiddle[^"]*)"[^>]*>.*?<span class="course-name[^"]*"[^>]*title="([^"]+)"',
                html, re.S):
            ids = re.search(r"courseid=(\d+)&(?:amp;)?clazzid=(\d+)&(?:amp;)?cpi=(\d+)", match.group(1))
            if ids:
                names[ids.groups()] = match.group(2)
        order: list[tuple[str, str, str]] = []
        for ids in re.findall(r"courseid=(\d+)&(?:amp;)?clazzid=(\d+)&(?:amp;)?cpi=(\d+)", html):
            if ids in names and ids not in order:
                order.append(ids)
        return [{"courseid": cid, "clazzid": clazz, "cpi": cpi, "name": names[(cid, clazz, cpi)]}
                for cid, clazz, cpi in order]

    def _hidden(self, html: str, element_id: str) -> str:
        match = re.search(r'id="%s"[^>]*value="([^"]*)"' % element_id, html) or \
            re.search(r'value="([^"]*)"[^>]*id="%s"' % element_id, html)
        return match.group(1) if match else ""

    def _works(self, course: dict) -> list[tuple[str, str, str]]:
        middle = _text(self.session.get("https://mooc1.chaoxing.com/visit/stucoursemiddle", timeout=25, params={
            "courseid": course["courseid"], "clazzid": course["clazzid"],
            "cpi": course["cpi"], "ismooc2": "1", "v": "2"}))
        html = _text(self.session.get("https://mooc1.chaoxing.com/mooc2/work/list", timeout=25, params={
            "courseId": course["courseid"], "classId": course["clazzid"], "cpi": course["cpi"],
            "ut": "s", "openc": self._hidden(middle, "openc"), "enc": self._hidden(middle, "workEnc"),
            "t": str(int(time.time() * 1000)), "stuenc": self._hidden(middle, "enc"),
            "isdisplaytable": "2"}))
        found = []
        for link, block in re.findall(r'<li[^>]*onclick="goTask\(this\);"[^>]*data="([^"]+)"[^>]*>(.*?)</li>',
                                      html, re.S):
            title = re.search(r'class="overHidden2 fl"[^>]*>(.*?)</p>', block, re.S)
            status = re.search(r'class="status fl"[^>]*>(.*?)</p>', block, re.S)
            found.append((_clean(title.group(1)) if title else _clean(block)[:60],
                          _clean(status.group(1)) if status else "", link))
        return found

    def _due(self, url: str, now: datetime) -> datetime | None:
        return parse_work_window(_clean(_text(self.session.get(url, timeout=25))), now)

    def fetch(self, now: datetime | None = None) -> list[Assignment]:
        now = now or datetime.now()
        self.login()
        result: list[Assignment] = []
        for course in self.courses():
            try:
                works = self._works(course)
            except (requests.RequestException, AssignmentError):
                continue
            for title, status, link in works:
                if "未交" not in status:
                    continue
                kind = "作业"
                due = None
                if "/mooc-ans/mooc2/work/task" in link:
                    try:
                        due = self._due(link, now)
                    except requests.RequestException:
                        due = None
                    time.sleep(0.25)
                else:
                    kind = "课堂任务"
                if due is not None and due < now - timedelta(hours=1):
                    continue
                work_id = re.search(r"workId=(\d+)", link)
                active_id = re.search(r"activeId=(\d+)", link)
                remote_id = work_id.group(1) if work_id else (active_id.group(1) if active_id else link[-40:])
                result.append(Assignment(
                    source="chaoxing", source_id=f"{course['courseid']}:{remote_id}",
                    course=course["name"], title=title, due_at=due, kind=kind, detail_url=link))
            time.sleep(0.45)
        return result
