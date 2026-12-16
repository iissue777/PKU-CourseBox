"""北大教学网视频回放解析器（适配 bb-streammedia-hqy-BBLEARN/videoList.action 与 yjapise.pku.edu.cn）。"""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from pku_sync.infra.http_client import COURSE_BASE_URL, PkuHttpClient
from pku_sync.providers.base import CourseInfo, VideoItem

VIDEO_LIST_URL = f"{COURSE_BASE_URL}/webapps/bb-streammedia-hqy-BBLEARN/videoList.action"
VIDEO_SUB_INFO_URL = (
    "https://yjapise.pku.edu.cn/courseapi/v2/schedule/get-sub-info-by-auth-data"
)

# 匹配页面/脚本中的 m3u8 地址（备用回退解析）
_M3U8_RE = re.compile(r"https?://[^\s'\"<>]+?\.m3u8(?:\?[^\s'\"<>]*)?", re.IGNORECASE)
_HQY_HASH_RE = re.compile(
    r"resourcese\.pku\.edu\.cn/play/[^/]+/[^/]+/([a-zA-Z0-9_-]+)/playlist\.m3u8",
    re.IGNORECASE,
)


class HqyVideoProvider:
    """解析北大教学网课程回放列表，并在下载时解析出真实的 HLS (.m3u8) 或 MP4 地址。"""

    def __init__(self, http: PkuHttpClient) -> None:
        self.http = http

    async def fetch_course_videos(
        self,
        course: CourseInfo,
        video_menus: list[tuple[str, str]] | None = None,
    ) -> list[VideoItem]:
        """拉取课程的教学视频回放列表：优先请求标准 videoList.action，并兼容自定义菜单页。"""
        all_videos: list[VideoItem] = []
        seen_keys: set[str] = set()

        # 1) 主路径：直接调用北大教学网标准回放列表接口 videoList.action
        # 兼容旧缓存中可能带 PkId{key=_104985_1,...} 包装的 course_id
        pk_match = re.search(r"key=(_\d+_\d+)", course.course_id)
        clean_cid = pk_match.group(1) if pk_match else course.course_id
        try:
            resp = await self.http.get(
                VIDEO_LIST_URL,
                params={
                    "sortDir": "ASCENDING",
                    "numResults": "100",
                    "editPaging": "false",
                    "course_id": clean_cid,
                    "mode": "view",
                    "startIndex": "0",
                },
            )
            hqy_videos = self.parse_hqy_video_table_html(
                resp.text,
                course=course,
                page_url=str(resp.url),
            )
            for v in hqy_videos:
                if v.item_key not in seen_keys:
                    seen_keys.add(v.item_key)
                    all_videos.append(v)
        except Exception:
            pass

        # 2) 回退路径：若标准列表为空且左侧菜单存在其他视频栏目，扫描其静态链接
        if not all_videos and video_menus:
            for menu_title, menu_url in video_menus:
                if "videolist.action" in menu_url.lower():
                    continue
                try:
                    resp = await self.http.get(menu_url)
                    videos, _ = self.parse_video_list_html(
                        resp.text,
                        course=course,
                        section_name=menu_title,
                        page_url=str(resp.url),
                    )
                    for v in videos:
                        if v.item_key not in seen_keys:
                            seen_keys.add(v.item_key)
                            all_videos.append(v)
                except Exception:
                    continue

        return all_videos

    @classmethod
    def parse_hqy_video_table_html(
        cls,
        html: str,
        *,
        course: CourseInfo,
        page_url: str = VIDEO_LIST_URL,
    ) -> list[VideoItem]:
        """解析 bb-streammedia-hqy-BBLEARN/videoList.action 返回的回放表格。"""
        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select("tbody#listContainer_databody > tr")
        videos: list[VideoItem] = []

        for tr in rows:
            cells = tr.find_all(["th", "td"], recursive=False)
            if not cells:
                continue

            raw_title = re.sub(r"\s+", " ", cells[0].get_text(" ", strip=True))
            values = tr.select("span.table-data-cell-value")
            if len(values) < 3:
                continue

            recorded_at = re.sub(r"\s+", " ", values[0].get_text(" ", strip=True))
            teacher = re.sub(r"\s+", " ", values[1].get_text(" ", strip=True))
            link_el = values[2].find("a", href=True)
            if not link_el:
                continue

            playback_url = urljoin(page_url, link_el["href"].strip())
            display_title = raw_title or f"课堂实录_{recorded_at}"
            if recorded_at and recorded_at not in display_title:
                display_title = f"{display_title} ({recorded_at})"

            key_raw = f"{course.course_id}|hqy_video|{raw_title}|{recorded_at}"
            item_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]

            videos.append(
                VideoItem(
                    item_key=item_key,
                    course_id=course.course_id,
                    course_name=course.name,
                    term=course.term,
                    title=display_title,
                    section_path=["教学视频"],
                    stream_url=playback_url,
                    stream_type="hqy_lazy",
                    playback_page_url=playback_url,
                    referer_url=page_url,
                    recorded_at=recorded_at,
                    teacher=teacher,
                )
            )

        return videos

    async def resolve_video_stream(self, item: VideoItem) -> VideoItem:
        """将 hqy_lazy 回放条目解析为真实的 HLS (.m3u8) 或直链 MP4 播放地址。"""
        if item.stream_type != "hqy_lazy":
            return item

        play_url = item.playback_page_url or item.stream_url
        if not play_url:
            raise RuntimeError("缺少回放播放页链接")

        # Step 1: 打开播放页，提取 #content iframe[src]
        play_resp = await self.http.get(play_url)
        soup = BeautifulSoup(play_resp.text, "html.parser")
        iframe = soup.select_one("#content iframe[src]") or soup.select_one("iframe[src]")
        if not iframe:
            raise RuntimeError("未在回放播放页中找到内嵌视频 iframe")

        iframe_src = urljoin(str(play_resp.url), iframe["src"].strip())

        # Step 2: 请求 iframe src，捕获 302 Location 里的 course_id / sub_id / app_id / auth_data
        await self.http.rate_limiter.acquire()
        client = self.http._ensure_client()
        redir_resp = await client.get(iframe_src, follow_redirects=False)
        loc = redir_resp.headers.get("location")
        if not loc:
            # 某些情况下直接跟随重定向后的最终 URL 也带有这些参数
            final_resp = await self.http.get(iframe_src, check_session=False)
            loc = str(final_resp.url)
        else:
            loc = urljoin(iframe_src, loc)

        qs = parse_qs(urlparse(loc).query)
        course_id = (qs.get("course_id") or [""])[0]
        sub_id = (qs.get("sub_id") or [""])[0]
        app_id = (qs.get("app_id") or [""])[0]
        auth_data = (qs.get("auth_data") or [""])[0]

        if not (course_id and sub_id and app_id and auth_data):
            raise RuntimeError(f"未能从跳转地址解析出智云课堂鉴权参数：{loc[:160]}")

        # Step 3: 调用 yjapise.pku.edu.cn 获取 sub_info JSON
        sub_resp = await self.http.get(
            VIDEO_SUB_INFO_URL,
            params={
                "all": "1",
                "course_id": course_id,
                "sub_id": sub_id,
                "with_sub_data": "1",
                "app_id": app_id,
                "auth_data": auth_data,
            },
            check_session=False,
        )

        streams = self.parse_sub_info_all_streams(sub_resp.text)
        stream_type, media_url = streams[0]
        return item.model_copy(
            update={
                "stream_type": stream_type,
                "stream_url": media_url,
                "extra_streams": streams[1:],
                "referer_url": loc,
            }
        )

    @classmethod
    def parse_sub_info_all_streams(cls, text: str) -> list[tuple[str, str]]:
        """解析 yjapise sub_info JSON 中全部有效回放分段，按顺序返回 [('hls' | 'direct', media_url), ...]。"""
        data = json.loads(text)
        items = data.get("list") or []
        if not items:
            raise RuntimeError("回放详情接口返回空列表（可能该节尚未生成回放）")

        streams: list[tuple[str, str]] = []
        seen_urls: set[str] = set()
        last_error: str | None = None

        for entry in items:
            raw_sub_content = entry.get("sub_content")
            if isinstance(raw_sub_content, str):
                try:
                    sub_content = json.loads(raw_sub_content)
                except Exception:
                    last_error = "回放详情 sub_content JSON 解析失败"
                    continue
            elif isinstance(raw_sub_content, dict):
                sub_content = raw_sub_content
            else:
                last_error = "回放详情缺少 sub_content 字段"
                continue

            playback = sub_content.get("save_playback") or {}
            is_m3u8 = str(playback.get("is_m3u8") or "").lower()
            media_url = str(playback.get("contents") or "").strip()
            if not media_url:
                last_error = "该节课程暂无可用的回放视频地址"
                continue
            if media_url in seen_urls:
                continue

            path_lower = urlparse(media_url).path.lower()
            if is_m3u8 == "yes" or ".m3u8" in path_lower:
                streams.append(("hls", media_url))
                seen_urls.add(media_url)
            elif path_lower.endswith(".mp4"):
                streams.append(("direct", media_url))
                seen_urls.add(media_url)
            else:
                last_error = f"暂不支持的回放媒体格式：{media_url[:120]}"

        if not streams:
            raise RuntimeError(last_error or "该节课程暂无可用的回放视频地址")
        return streams

    @classmethod
    def parse_sub_info_json(cls, text: str) -> tuple[str, str]:
        """解析 yjapise sub_info JSON，返回主回放流 ('hls' | 'direct', media_url)。"""
        return cls.parse_sub_info_all_streams(text)[0]

    @classmethod
    def parse_video_list_html(
        cls,
        html: str,
        *,
        course: CourseInfo,
        section_name: str,
        page_url: str,
        fallback_title: str = "",
    ) -> tuple[list[VideoItem], list[tuple[str, str]]]:
        """备用解析器：从任意 HTML 中提取直接内嵌的 m3u8 或 downloadVideo.action 链接。"""
        soup = BeautifulSoup(html, "html.parser")
        videos: list[VideoItem] = []
        detail_links: list[tuple[str, str]] = []
        seen_streams: set[str] = set()

        for m3u8_url in _M3U8_RE.findall(html):
            clean_url = m3u8_url.replace("\\/", "/").replace("&amp;", "&")
            if clean_url in seen_streams:
                continue
            seen_streams.add(clean_url)

            qs = parse_qs(urlparse(clean_url).query)
            title_from_qs = unquote((qs.get("title") or [""])[0]).strip()
            title = title_from_qs or fallback_title or "教学视频"

            videos.append(
                cls._build_video_item(
                    course=course,
                    title=title,
                    section_name=section_name,
                    stream_url=clean_url,
                    stream_type="hls",
                    referer_url=page_url,
                )
            )

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue
            full_url = urljoin(page_url, href)
            lower_url = full_url.lower()
            link_text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)) or fallback_title

            if "downloadvideo.action" in lower_url or lower_url.endswith(".mp4"):
                if full_url not in seen_streams:
                    seen_streams.add(full_url)
                    videos.append(
                        cls._build_video_item(
                            course=course,
                            title=link_text or "教学视频",
                            section_name=section_name,
                            stream_url=full_url,
                            stream_type="direct",
                            referer_url=page_url,
                        )
                    )

        return videos, detail_links

    @staticmethod
    def build_hqy_download_url_from_m3u8(m3u8_url: str) -> str | None:
        match = _HQY_HASH_RE.search(m3u8_url)
        if not match:
            return None
        resource_id = match.group(1)
        return (
            f"{COURSE_BASE_URL}/webapps/bb-streammedia-hqy-BBLEARN/"
            f"downloadVideo.action?resourceId={resource_id}"
        )

    @staticmethod
    def _build_video_item(
        *,
        course: CourseInfo,
        title: str,
        section_name: str,
        stream_url: str,
        stream_type: str,
        referer_url: str,
    ) -> VideoItem:
        key_raw = f"{course.course_id}|video|{stream_url}"
        item_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]
        return VideoItem(
            item_key=item_key,
            course_id=course.course_id,
            course_name=course.name,
            term=course.term,
            title=title,
            section_path=[section_name or "教学视频"],
            stream_url=stream_url,
            stream_type=stream_type,
            referer_url=referer_url,
        )
