"""Blackboard Learn（course.pku.edu.cn）课程列表与课件目录树递归解析器。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import warnings
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from pku_sync.infra.http_client import COURSE_BASE_URL, PkuHttpClient
from pku_sync.providers.base import CourseInfo, CoursewareItem
from pku_sync.storage.path_sanitizer import infer_file_extension, parse_content_disposition


def classify_file_category(ext: str) -> str:
    """将文件后缀归类为 pdf / ppt / word / other。"""
    e = (ext or "").lower().lstrip(".")
    if e == "pdf":
        return "pdf"
    if e in ("ppt", "pptx", "pps", "ppsx"):
        return "ppt"
    if e in ("doc", "docx", "rtf"):
        return "word"
    return "other"

# 常见的非课件功能栏目关键词（遍历课件时跳过，避免无意义抓取）
_SKIP_MENU_KEYWORDS = (
    "课程通知", "通知", "公告", "成绩", "讨论板", "小组", "工具", "日历",
    "发送邮件", "课程信息", "人员", "助教", "announcements", "grades",
    "discussion", "groups", "email", "tools", "calendar",
)

# 识别视频/回放栏目的关键词
VIDEO_MENU_KEYWORDS = (
    "教学视频", "课堂实录", "课程回放", "录播", "视频", "回放", "直播",
    "streammedia", "hqy", "onlineroom", "video", "replay", "lecture",
)


class BlackboardCoursewareProvider:
    """解析北大教学网已选课程列表与每门课的嵌套课件目录树。"""

    def __init__(self, http: PkuHttpClient) -> None:
        self.http = http

    async def fetch_courses(self) -> list[CourseInfo]:
        """拉取当前用户已选课程列表（优先 Blackboard AJAX 模块，失败回退门户首页）。"""
        ajax_url = (
            f"{COURSE_BASE_URL}/webapps/portal/execute/tabs/tabAction"
            "?action=refreshAjaxModule&modId=_3_1&tabId=_1_1&tab_tab_group_id=_1_1"
        )
        courses: list[CourseInfo] = []
        try:
            resp = await self.http.get(ajax_url)
            courses = self.parse_courses_html(resp.text)
        except Exception:
            courses = []

        if not courses:
            home_url = f"{COURSE_BASE_URL}/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_1_1"
            resp = await self.http.get(home_url)
            courses = self.parse_courses_html(resp.text)

        return courses

    @staticmethod
    def parse_courses_html(html: str) -> list[CourseInfo]:
        """从 Blackboard 课程列表 HTML/XML 片段中提取课程 ID、名称、学期与入口 URL。"""
        soup = BeautifulSoup(html, "html.parser")
        seen_ids: set[str] = set()
        results: list[CourseInfo] = []

        # Blackboard 课程卡片通常按学期分组在 .termHeading / h3 下，或链接包含 id=_xxxx_1
        current_term = "默认学期"
        for el in soup.find_all(["h3", "h4", "div", "a"]):
            if el.name in ("h3", "h4", "div") and (
                "termHeading" in (el.get("class") or [])
                or "term" in " ".join(el.get("class") or []).lower()
            ):
                heading = el.get_text(" ", strip=True)
                if heading and len(heading) <= 50:
                    current_term = heading
                continue

            if el.name != "a":
                continue

            href = el.get("href") or ""
            if "type=Course" not in href and "course_id=" not in href:
                continue

            full_url = urljoin(COURSE_BASE_URL, href.strip())
            qs = parse_qs(urlparse(full_url).query)
            raw_id = (qs.get("id") or qs.get("course_id") or [""])[0].strip()
            # Blackboard AJAX 返回的 id 常为 "PkId{key=_104985_1, dataType=...}"，提取标准 _104985_1
            pk_match = re.search(r"key=(_\d+_\d+)", raw_id)
            course_id = pk_match.group(1) if pk_match else raw_id
            if not course_id or course_id in seen_ids:
                continue

            raw_name = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if not raw_name:
                continue

            term = current_term
            # 若课程名本身带学期信息（如 "(25-26学年第2学期)" 或 "2026秋"），自动提取
            term_match = re.search(
                r"(\d{2,4}[-–]\d{2,4}学年第[123一二三]学期|\d{4}[春夏秋冬]季?学期?)",
                raw_name,
            )
            if term_match:
                term = term_match.group(1)

            seen_ids.add(course_id)
            results.append(
                CourseInfo(
                    course_id=course_id,
                    name=raw_name,
                    term=term,
                    url=full_url,
                )
            )

        return results

    async def fetch_course_menus(self, course: CourseInfo) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """获取课程左侧导航菜单，分离出 (课件栏目列表, 视频回放栏目列表)。"""
        launcher_url = (
            course.url
            if course.url.startswith("http")
            else f"{COURSE_BASE_URL}/webapps/blackboard/execute/launcher?type=Course&id={course.course_id}"
        )
        resp = await self.http.get(launcher_url)
        return self.parse_course_menu_html(resp.text, str(resp.url))

    @staticmethod
    def parse_course_menu_html(
        html: str, base_url: str = COURSE_BASE_URL
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """解析课程左侧菜单，返回 (content_menus, video_menus)。"""
        soup = BeautifulSoup(html, "html.parser")
        menu_root = soup.select_one("#courseMenuPalette_contents") or soup
        content_menus: list[tuple[str, str]] = []
        video_menus: list[tuple[str, str]] = []
        seen_urls: set[str] = set()

        for a in menu_root.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue
            title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if not title:
                continue

            full_url = urljoin(base_url, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            lower_title = title.lower()
            lower_url = full_url.lower()

            if any(k in lower_title or k in lower_url for k in VIDEO_MENU_KEYWORDS):
                video_menus.append((title, full_url))
                continue

            if "listcontent.jsp" in lower_url or "content/listcontent" in lower_url:
                if not any(sk in lower_title for sk in _SKIP_MENU_KEYWORDS):
                    content_menus.append((title, full_url))

        return content_menus, video_menus

    async def fetch_courseware(self, course: CourseInfo) -> list[CoursewareItem]:
        """递归遍历指定课程的全部课件栏目，返回扁平化的可下载课件列表。"""
        content_menus, _ = await self.fetch_course_menus(course)
        items: list[CoursewareItem] = []
        visited_pages: set[str] = set()
        seen_item_keys: set[str] = set()

        for menu_title, menu_url in content_menus:
            await self._crawl_content_page(
                course=course,
                page_url=menu_url,
                section_path=[menu_title],
                visited_pages=visited_pages,
                seen_item_keys=seen_item_keys,
                out_items=items,
                depth=0,
            )

        # 对页面链接本身不带后缀的课件，并发执行轻量 HEAD 探测以识别真实 PDF/PPT/Word 类型
        await self._enrich_missing_extensions(items)
        return items

    async def _enrich_missing_extensions(self, items: list[CoursewareItem]) -> None:
        missing = [it for it in items if not it.file_ext]
        if not missing:
            return

        sem = asyncio.Semaphore(8)

        async def _probe_one(it: CoursewareItem) -> None:
            async with sem:
                headers = {"Referer": it.referer_url} if it.referer_url else {}
                try:
                    client = self.http._ensure_client()
                    resp = await client.head(it.download_url, headers=headers)
                    if resp.status_code in (405, 501):
                        resp = await client.get(
                            it.download_url,
                            headers={**headers, "Range": "bytes=0-0"},
                        )
                    cd_name = parse_content_disposition(
                        resp.headers.get("content-disposition")
                    )
                    ext = ""
                    if cd_name:
                        _, cd_ext = os.path.splitext(cd_name)
                        if cd_ext and len(cd_ext) <= 10:
                            ext = cd_ext.lower()
                    if not ext:
                        ext = infer_file_extension(
                            final_url=str(resp.url),
                            content_type=resp.headers.get("content-type") or "",
                        )
                    if ext:
                        it.file_ext = ext
                        it.file_category = classify_file_category(ext)
                        if not it.filename.lower().endswith(ext):
                            it.filename = f"{it.filename}{ext}"
                except Exception:
                    pass

        await asyncio.gather(*(_probe_one(it) for it in missing))

    async def _crawl_content_page(
        self,
        *,
        course: CourseInfo,
        page_url: str,
        section_path: list[str],
        visited_pages: set[str],
        seen_item_keys: set[str],
        out_items: list[CoursewareItem],
        depth: int,
    ) -> None:
        if depth > 8 or page_url in visited_pages:
            return
        visited_pages.add(page_url)

        resp = await self.http.get(page_url)
        files, subfolders = self.parse_content_page_html(
            resp.text,
            course=course,
            section_path=section_path,
            page_url=str(resp.url),
        )

        for item in files:
            if item.item_key not in seen_item_keys:
                seen_item_keys.add(item.item_key)
                out_items.append(item)

        for folder_name, folder_url in subfolders:
            if folder_url not in visited_pages:
                await self._crawl_content_page(
                    course=course,
                    page_url=folder_url,
                    section_path=[*section_path, folder_name],
                    visited_pages=visited_pages,
                    seen_item_keys=seen_item_keys,
                    out_items=out_items,
                    depth=depth + 1,
                )

    @staticmethod
    def parse_content_page_html(
        html: str,
        *,
        course: CourseInfo,
        section_path: list[str],
        page_url: str,
    ) -> tuple[list[CoursewareItem], list[tuple[str, str]]]:
        """解析单个 Blackboard 内容页，提取本页所有可下载附件与子文件夹链接。"""
        soup = BeautifulSoup(html, "html.parser")
        container = soup.select_one("#content_listContainer") or soup

        files: list[CoursewareItem] = []
        subfolders: list[tuple[str, str]] = []
        seen_subfolders: set[str] = set()

        for a in container.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue

            full_url = urljoin(page_url, href)
            lower_url = full_url.lower()
            link_text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))

            # 1) 检测子文件夹（listContent.jsp 且携带不同 content_id）
            if "listcontent.jsp" in lower_url and full_url != page_url:
                if full_url not in seen_subfolders and link_text:
                    seen_subfolders.add(full_url)
                    subfolders.append((link_text, full_url))
                continue

            # 2) 检测课件附件（/bbcswebdav/ 或常见文档/压缩包后缀）
            is_bb_file = "/bbcswebdav/" in lower_url or "download" in lower_url
            is_doc_ext = bool(
                re.search(
                    r"\.(pdf|pptx?|docx?|xlsx?|zip|rar|7z|tar\.gz|md|txt|csv|ipynb|py|c|cpp|m|mp3|wav)(\?|$)",
                    lower_url,
                )
            )
            if not (is_bb_file or is_doc_ext):
                continue

            # 推断文件名与后缀分类
            url_filename = unquote(urlparse(full_url).path.rsplit("/", 1)[-1])
            filename = link_text or url_filename or "未命名课件"
            # 如果链接文字不含后缀而 URL 中有后缀，自动补齐后缀
            if "." not in filename and "." in url_filename:
                ext_part = "." + url_filename.rsplit(".", 1)[-1]
                if len(ext_part) <= 10:
                    filename = f"{filename}{ext_part}"

            _, detected_ext = os.path.splitext(filename)
            file_ext = detected_ext.lower() if (detected_ext and len(detected_ext) <= 10) else ""
            file_category = classify_file_category(file_ext)

            key_raw = f"{course.course_id}|file|{full_url}"
            item_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]

            files.append(
                CoursewareItem(
                    item_key=item_key,
                    course_id=course.course_id,
                    course_name=course.name,
                    term=course.term,
                    title=link_text or filename,
                    filename=filename,
                    file_ext=file_ext,
                    file_category=file_category,
                    section_path=list(section_path),
                    download_url=full_url,
                    referer_url=page_url,
                )
            )

        return files, subfolders
