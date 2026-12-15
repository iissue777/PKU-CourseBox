"""异步 HTTP 客户端：Cookie 会话管理、礼貌限速（RateLimiter + Jitter）与 Session 过期检测。"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any
from urllib.parse import urlparse

import httpx

COURSE_BASE_URL = "https://course.pku.edu.cn"
IAAA_HOST = "iaaa.pku.edu.cn"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


class SessionExpiredError(RuntimeError):
    """当教学网会话过期、被重定向到 IAAA 登录页或返回 401/403 时抛出。"""


class PoliteRateLimiter:
    """带随机抖动的异步速率限制器，保护校园网服务器不过载。"""

    def __init__(self, min_interval_ms: int = 250) -> None:
        self.min_interval_sec = max(0.05, min_interval_ms / 1000.0)
        self._lock = asyncio.Lock()
        self._last_ts = 0.0

    def set_interval_ms(self, min_interval_ms: int) -> None:
        self.min_interval_sec = max(0.05, min_interval_ms / 1000.0)

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            jitter = random.uniform(0.0, self.min_interval_sec * 0.25)
            wait_sec = (self._last_ts + self.min_interval_sec + jitter) - now
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            self._last_ts = time.monotonic()


class PkuHttpClient:
    """封装带 Cookie 管理与 Session 过期检测的异步 HTTP 客户端。"""

    def __init__(self, request_interval_ms: int = 250, timeout_sec: float = 30.0) -> None:
        self.rate_limiter = PoliteRateLimiter(request_interval_ms)
        self._cookies: dict[str, str] = {}
        self._timeout = httpx.Timeout(timeout_sec, connect=15.0)
        self._client: httpx.AsyncClient | None = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            # 北大校内域名直连速度远快于走本地代理，默认禁用系统代理（trust_env=False）
            self._client = httpx.AsyncClient(
                headers=DEFAULT_HEADERS,
                timeout=httpx.Timeout(120.0, connect=15.0, read=120.0),
                follow_redirects=True,
                trust_env=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
            self._apply_cookies()
        return self._client

    def _apply_cookies(self) -> None:
        if self._client is None:
            return
        for k, v in self._cookies.items():
            self._client.cookies.set(k, v, domain="course.pku.edu.cn")
            self._client.cookies.set(k, v, domain=".pku.edu.cn")

    def set_cookies(self, cookies: dict[str, str]) -> None:
        self._cookies = {k.strip(): v.strip() for k, v in cookies.items() if k.strip()}
        if self._client and not self._client.is_closed:
            self._client.cookies.clear()
            self._apply_cookies()

    def set_cookie_header(self, cookie_header: str) -> dict[str, str]:
        parsed: dict[str, str] = {}
        for part in cookie_header.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                parsed[k.strip()] = v.strip()
        self.set_cookies(parsed)
        return parsed

    def get_cookies(self) -> dict[str, str]:
        return dict(self._cookies)

    def clear_cookies(self) -> None:
        self._cookies.clear()
        if self._client and not self._client.is_closed:
            self._client.cookies.clear()

    def has_cookies(self) -> bool:
        return bool(self._cookies)

    @staticmethod
    def _check_session_valid(response: httpx.Response) -> None:
        final_host = urlparse(str(response.url)).netloc.lower()
        if IAAA_HOST in final_host:
            raise SessionExpiredError("会话已过期，请求被重定向至 IAAA 登录页，请重新登录。")
        if response.status_code in (401, 403):
            raise SessionExpiredError(f"认证失效（HTTP {response.status_code}），请重新登录。")
        # Blackboard 有时返回 200 但页面内容为登录重定向表单
        content_type = response.headers.get("content-type", "").lower()
        if "text/html" in content_type and len(response.content) < 20000:
            text_sample = response.text[:4000]
            if "iaaa.pku.edu.cn/iaaa/oauth.jsp" in text_sample or "bb-sso-BBLEARN" in text_sample:
                if "portal/execute/tabs" not in str(response.url):
                    raise SessionExpiredError("检测到教学网登录跳转页面，当前会话已失效。")

    async def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        check_session: bool = True,
        rate_limit: bool = True,
    ) -> httpx.Response:
        if rate_limit:
            await self.rate_limiter.acquire()
        client = self._ensure_client()
        resp = await client.get(url, params=params, headers=headers)
        if check_session:
            self._check_session_valid(resp)
        resp.raise_for_status()
        return resp

    async def head(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        check_session: bool = True,
    ) -> httpx.Response:
        await self.rate_limiter.acquire()
        client = self._ensure_client()
        resp = await client.head(url, headers=headers)
        if check_session:
            self._check_session_valid(resp)
        return resp

    def stream(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ):
        client = self._ensure_client()
        return client.stream(method, url, headers=headers)

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
