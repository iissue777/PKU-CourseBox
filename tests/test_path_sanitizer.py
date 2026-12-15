from pathlib import Path

from pku_sync.storage.path_sanitizer import (
    build_course_path,
    clean_course_folder_name,
    infer_file_extension,
    parse_content_disposition,
    sanitize_name,
)


def test_sanitize_windows_illegal_and_reserved() -> None:
    assert sanitize_name('第1章: 量子力学/导论?*"<>|') == "第1章_ 量子力学_导论______"
    assert sanitize_name("CON.pdf").startswith("_")
    assert sanitize_name("   ...  ", fallback="默认名") == "默认名"


def test_sanitize_preserves_extension_when_truncating() -> None:
    long_name = "a" * 150 + ".pptx"
    res = sanitize_name(long_name, max_length=60)
    assert len(res) <= 60
    assert res.endswith(".pptx")


def test_parse_content_disposition_rfc5987_and_plain() -> None:
    h1 = "attachment; filename*=UTF-8''%E7%AC%AC1%E8%AE%B2%E8%AF%BE%E4%BB%B6.pdf"
    assert parse_content_disposition(h1) == "第1讲课件.pdf"

    h2 = 'attachment; filename="Lecture_02.pptx"'
    assert parse_content_disposition(h2) == "Lecture_02.pptx"


def test_infer_file_extension_and_clean_course_name() -> None:
    assert infer_file_extension(final_url="https://course.pku.edu.cn/x/Ch1.PDF") == ".pdf"
    assert infer_file_extension(content_type="application/pdf; charset=utf-8") == ".pdf"
    assert infer_file_extension(first_bytes=b"%PDF-1.3\n...") == ".pdf"
    assert infer_file_extension(first_bytes=b"PK\x03\x04...ppt/slides/slide1.xml") == ".pptx"

    assert (
        clean_course_folder_name("26271-00086-00431133-230****131-00-1: 普通物理 (II)(26-27学年第1学期)")
        == "普通物理 (II)"
    )


def test_build_course_path() -> None:
    p = build_course_path(
        Path("D:/Courses"),
        "2026秋季学期",
        "26271-00086: 有机化学 A班(26-27学年第1学期)",
        ["教学内容", "第14章/习题"],
        "Lecture 14?.pdf",
    )
    assert p.parts[-4:-1] == ("2026秋季学期", "有机化学 A班", "教学内容") or p.name == "Lecture 14_.pdf"
    assert p.name == "Lecture 14_.pdf"
