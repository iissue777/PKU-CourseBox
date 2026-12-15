from pku_sync.providers.base import CourseInfo
from pku_sync.providers.blackboard import BlackboardCoursewareProvider, classify_file_category


def test_parse_courses_html() -> None:
    html = """
    <div class="termHeading">2026-2027学年第1学期</div>
    <ul>
      <li><a href="/webapps/blackboard/execute/launcher?type=Course&id=PkId{key=_98765_1, dataType=blackboard.data.course.Course}">有机化学(26-27学年第1学期)</a></li>
      <li><a href="/webapps/blackboard/execute/launcher?type=Course&id=_98766_1">材料科学基础</a></li>
    </ul>
    """
    courses = BlackboardCoursewareProvider.parse_courses_html(html)
    assert len(courses) == 2
    assert courses[0].course_id == "_98765_1"
    assert "有机化学" in courses[0].name
    assert courses[1].term == "2026-2027学年第1学期"


def test_parse_course_menu_separates_content_and_video() -> None:
    html = """
    <ul id="courseMenuPalette_contents">
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_1_1&content_id=_10_1">教学内容</a></li>
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_1_1&content_id=_11_1">课程通知</a></li>
      <li><a href="/webapps/bb-streammedia-hqy-BBLEARN/videoList.action?course_id=_1_1">教学视频</a></li>
    </ul>
    """
    content_menus, video_menus = BlackboardCoursewareProvider.parse_course_menu_html(html)
    assert len(content_menus) == 1
    assert content_menus[0][0] == "教学内容"
    assert len(video_menus) == 1
    assert video_menus[0][0] == "教学视频"


def test_parse_content_page_extracts_files_and_subfolders() -> None:
    course = CourseInfo(
        course_id="_98765_1",
        name="有机化学",
        term="2026秋",
        url="https://course.pku.edu.cn/webapps/blackboard/execute/launcher?type=Course&id=_98765_1",
    )
    html = """
    <ul id="content_listContainer">
      <li>
        <a href="/webapps/blackboard/content/listContent.jsp?course_id=_98765_1&content_id=_200_1">第12章 共轭体系</a>
      </li>
      <li>
        <a href="/bbcswebdav/pid-123-dt-content-rid-456_1/courses/001/Ch12.pdf">第12章讲义</a>
      </li>
    </ul>
    """
    files, subfolders = BlackboardCoursewareProvider.parse_content_page_html(
        html,
        course=course,
        section_path=["教学内容"],
        page_url="https://course.pku.edu.cn/webapps/blackboard/content/listContent.jsp?course_id=_98765_1&content_id=_10_1",
    )
    assert len(subfolders) == 1
    assert subfolders[0][0] == "第12章 共轭体系"
    assert len(files) == 1
    assert files[0].filename == "第12章讲义.pdf"
    assert files[0].file_ext == ".pdf"
    assert files[0].file_category == "pdf"
    assert classify_file_category(".pptx") == "ppt"
    assert classify_file_category(".docx") == "word"
    assert classify_file_category(".zip") == "other"
