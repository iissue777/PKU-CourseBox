"""IAAA 会话验证与 Cookie 注入模块（不存储明文密码）。"""

from __future__ import annotations

import re
from bs4 import BeautifulSoup

from pku_sync.infra.http_client import COURSE_BASE_URL, PkuHttpClient, SessionExpiredError

PORTAL_HOME_URL = (
    f"{COURSE_BASE_URL}/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_1_1"
)
LOGIN_ENTRY_URL = f"{COURSE_BASE_URL}/webapps/bb-sso-BBLEARN/login.html"


class IaaaAuthProvider:
    """负责验证教学网会话 Cookie 有效性并识别当前登录用户。"""

    def __init__(self, http: PkuHttpClient) -> None:
        self.http = http
        self.username: str | None = None
        self.authenticated: bool = False

    async def verify_session(self) -> dict[str, object]:
        """请求教学网首页校验当前 Cookie 是否有效。"""
        if not self.http.has_cookies():
            self.authenticated = False
            self.username = None
            return {"authenticated": False, "username": None, "message": "尚未登录"}

        try:
            resp = await self.http.get(PORTAL_HOME_URL, check_session=True)
            name = self._extract_username(resp.text)
            self.authenticated = True
            self.username = name or "北京大学师生"
            return {
                "authenticated": True,
                "username": self.username,
                "message": "会话有效",
            }
        except SessionExpiredError as exc:
            self.authenticated = False
            self.username = None
            return {"authenticated": False, "username": None, "message": str(exc)}
        except Exception as exc:
            self.authenticated = False
            return {
                "authenticated": False,
                "username": None,
                "message": f"校验会话时网络异常：{exc}",
            }

    @staticmethod
    def _extract_username(html: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        for selector in (
            "#loggedInUserName",
            ".global-nav-bar-logout-link",
            "span#userName",
            "#global-nav-link",
        ):
            el = soup.select_one(selector)
            if el:
                text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
                if text and len(text) <= 40:
                    return text
        match = re.search(r"globalNavMenu\.setUserName\(['\"]([^'\"]+)['\"]\)", html)
        if match:
            return match.group(1).strip()
        return None

    def logout(self) -> None:
        self.http.clear_cookies()
        self.authenticated = False
        self.username = None
