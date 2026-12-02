"""雨课堂 (Yuketang) read-only assignment reader + QR login.

Auth is a `sessionid` cookie obtained by scanning a QR code once. Homework comes
from the course progress tree (`score_deadline` on leaves), which is the only
place the web student API exposes a real deadline. Read-only throughout.
"""

from __future__ import annotations

import time
from datetime import datetime

import requests

from .base import Assignment, AssignmentError

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

REGIONS = {
    "standard": "www.yuketang.cn",
    "hetang": "pro.yuketang.cn",
    "changjiang": "changjiang.yuketang.cn",
    "huanghe": "huanghe.yuketang.cn",
}
REGION_NAMES = {"standard": "雨课堂", "hetang": "荷塘雨课堂",
                "changjiang": "长江雨课堂", "huanghe": "黄河雨课堂"}
HOMEWORK_LEAF_TYPES = {5: "考试/作业", 6: "作业", 19: "章节作业"}


def _host(region: str) -> str:
    return REGIONS.get(region, REGIONS["standard"])


def _ok(payload: dict) -> tuple[bool, str]:
    """Normalize the platform's three success conventions."""
    if not isinstance(payload, dict):
        return False, "响应格式异常"
    if isinstance(payload.get("success"), bool):
        return payload["success"], str(payload.get("msg") or "")
    if "errcode" in payload:
        return payload.get("errcode") in (0, "0"), str(payload.get("errmsg") or "")
    return payload.get("code") in (0, "0"), str(payload.get("msg") or "")


def request_qr(region: str = "standard") -> tuple[str, str]:
    """Ask for a login QR; returns (qrContent, token)."""
    host = _host(region)
    response = requests.get(f"https://{host}/api/v3/user/login/app-web-pre-info",
                            headers={"User-Agent": UA, "Accept": "application/json,text/plain,*/*",
                                     "Referer": f"https://{host}/web"}, timeout=25)
    try:
        body = response.json()
    except ValueError as exc:
        raise AssignmentError("雨课堂二维码接口返回了无法解析的内容") from exc
    if body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise AssignmentError(f"雨课堂二维码获取失败：{body.get('msg') or response.status_code}")
    data = body["data"]
    qr_content, token = data.get("qrContent"), data.get("token")
    if not isinstance(qr_content, str) or not isinstance(token, str):
        raise AssignmentError("雨课堂二维码字段变化，请更新程序")
    return qr_content, token


def wait_for_login(region: str, token: str, timeout: float = 280.0, cancelled=None) -> str:
    """Long-poll the QR confirmation; returns the sessionid cookie or raises."""
    host = _host(region)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cancelled is not None and cancelled():
            raise AssignmentError("已取消扫码登录")
        try:
            response = requests.post(
                f"https://{host}/api/v3/user/login/app-web-login",
                headers={"User-Agent": UA, "Accept": "application/json,text/plain,*/*",
                         "Content-Type": "application/json", "Referer": f"https://{host}/web"},
                json={"token": token}, timeout=45)
        except requests.Timeout:
            continue
        except requests.RequestException as exc:
            raise AssignmentError(f"雨课堂扫码请求失败：{exc}") from exc
        sessionid = response.cookies.get("sessionid")
        try:
            body = response.json()
        except ValueError:
            continue
        if body.get("code") == 0 and isinstance(body.get("data"), dict):
            if not sessionid:
                raise AssignmentError("雨课堂登录成功但没有拿到 sessionid")
            return sessionid
    raise AssignmentError("二维码已过期，请重新扫码")


class YuketangClient:
    def __init__(self, sessionid: str, region: str = "standard"):
        self.sessionid = (sessionid or "").strip()
        self.region = region if region in REGIONS else "standard"
        self.host = _host(self.region)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA, "Accept": "application/json, text/plain, */*",
            "Cookie": f"sessionid={self.sessionid}", "xtbz": "ykt",
        })

    def _call(self, path: str, query: dict | None = None, method: str = "GET", body: dict | None = None,
              timeout: float = 30.0):
        url = f"https://{self.host}{path}"
        try:
            response = self.session.request(method, url, params=query, json=body, timeout=timeout)
        except requests.RequestException as exc:
            raise AssignmentError(f"雨课堂网络错误：{exc}") from exc
        if response.status_code != 200:
            raise AssignmentError(f"雨课堂 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise AssignmentError("雨课堂返回了无法解析的内容") from exc
        ok, message = _ok(payload)
        if not ok:
            if payload.get("code") in (50000, 401002, 10005):
                raise AssignmentError("雨课堂登录已失效，请重新扫码")
            raise AssignmentError(f"雨课堂接口错误：{message or payload.get('code')}")
        data = payload.get("data")
        if data is None:
            raise AssignmentError("雨课堂响应缺少 data")
        return data

    def verify(self) -> dict:
        return self._call("/api/v3/user/basic-info")

    def courses(self) -> list[dict]:
        data = self._call("/v2/api/web/courses/list", {"identity": 2})
        result = []
        for item in data.get("list") or []:
            course = item.get("course") or {}
            result.append({
                "classroom_id": str(item.get("classroom_id") or ""),
                "course_id": str(course.get("id") or ""),
                "name": str(course.get("name") or item.get("name") or ""),
                "term": item.get("term"),
            })
        return [course for course in result if course["classroom_id"] and course["course_id"]]

    def assignments(self, now: datetime | None = None) -> list[Assignment]:
        now = now or datetime.now()
        self.verify()
        courses = self.courses()
        terms = [int(str(course["term"])) for course in courses
                 if str(course.get("term") or "").isdigit()]
        current_term = max(terms) if terms else None
        result: list[Assignment] = []
        for course in courses:
            term = str(course.get("term") or "")
            if current_term is not None and term.isdigit() and int(term) != current_term:
                continue  # last semester's unfinished work must not flood the list
            try:
                data = self._call("/c27/online_courseware/schedule/course/progress/", {
                    "classroom_id": course["classroom_id"], "course_id": course["course_id"]})
            except AssignmentError:
                continue
            for section in data.get("course_progress") or []:
                for leaf in (section or {}).get("section_leaf_list") or []:
                    try:
                        leaf_type = int(leaf.get("leaf_type") or 0)
                        stamp = float(leaf.get("score_deadline") or 0)
                    except (TypeError, ValueError):
                        continue
                    if leaf_type not in HOMEWORK_LEAF_TYPES:
                        continue
                    progress = leaf.get("progress") or {}
                    if "已完成" in str(progress.get("status") or "") or int(progress.get("done") or 0) == 1:
                        continue
                    due = None
                    if stamp > 0:
                        if stamp > 1e12:
                            stamp /= 1000
                        due = datetime.fromtimestamp(stamp)
                    if due is not None and due < now:
                        continue  # expired homework stays off the list
                    if due is None and current_term is None:
                        continue  # no term information: only trust dated homework
                    result.append(Assignment(
                        source="yuketang",
                        source_id=f"{course['classroom_id']}:{leaf.get('id')}",
                        course=course["name"],
                        title=str(leaf.get("name") or "").strip(),
                        due_at=due,
                        kind=HOMEWORK_LEAF_TYPES[leaf_type]))
            time.sleep(0.3)
        return result
