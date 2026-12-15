from pathlib import Path

from pku_sync.storage.db import SyncDatabase
from pku_sync.storage.index_generator import generate_course_readme


def test_db_incremental_and_readme_generation(tmp_path: Path) -> None:
    db = SyncDatabase(tmp_path / "state.db")
    db.upsert_course("_1_1", "分析化学", "2026秋季学期", "https://course.pku.edu.cn/c1")

    course_dir = tmp_path / "2026秋季学期" / "分析化学"
    pdf_file = course_dir / "教学内容" / "第1讲.pdf"
    pdf_file.parent.mkdir(parents=True, exist_ok=True)
    pdf_file.write_bytes(b"%PDF-1.4 sample content")

    db.upsert_synced_item(
        item_key="k1",
        course_id="_1_1",
        item_type="courseware",
        title="第1讲.pdf",
        section_path="教学内容",
        source_url="https://course.pku.edu.cn/bbcswebdav/1.pdf",
        local_path=str(pdf_file),
        file_size=pdf_file.stat().st_size,
        etag="etag-1",
    )

    assert db.is_up_to_date("k1", expected_size=pdf_file.stat().st_size, expected_etag="etag-1")
    assert not db.is_up_to_date("k1", expected_etag="etag-2")

    items = db.list_course_items("_1_1")
    readme = generate_course_readme(course_dir, "分析化学", "2026秋季学期", items)
    content = readme.read_text(encoding="utf-8")
    assert "# 分析化学" in content
    assert "第1讲.pdf" in content
