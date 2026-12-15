from pathlib import Path

from fastapi.testclient import TestClient

from pku_sync.providers.base import CoursewareItem, VideoItem
from pku_sync.server.api import AppRuntime, create_app


def test_api_status_and_config(tmp_path: Path) -> None:
    rt = AppRuntime(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "state.db",
        desktop_mode=False,
    )
    app = create_app(rt)
    client = TestClient(app)

    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["authenticated"] is False
    assert data["ffmpeg"]["available"] is True

    r_cfg = client.put(
        "/api/config",
        json={"extract_mp3": True, "max_file_concurrency": 6},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["extract_mp3"] is True
    assert r_cfg.json()["max_file_concurrency"] == 6

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "燕园课匣" in r_root.text


def test_course_resources_and_selective_queue(tmp_path: Path) -> None:
    rt = AppRuntime(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "state.db",
        desktop_mode=False,
    )
    rt.db.upsert_course("_c1", "有机化学", "2026-2027学年第1学期", "https://course.pku.edu.cn/c1")
    cw1 = CoursewareItem(
        item_key="cw_key_1",
        course_id="_c1",
        course_name="有机化学",
        term="2026-2027学年第1学期",
        title="第1章课件",
        filename="Ch01.pptx",
        section_path=["教学内容"],
        download_url="https://course.pku.edu.cn/bbcswebdav/Ch01.pptx",
    )
    v1 = VideoItem(
        item_key="vid_key_1",
        course_id="_c1",
        course_name="有机化学",
        term="2026-2027学年第1学期",
        title="第1讲回放",
        stream_url="https://resourcese.pku.edu.cn/play/0/a/b/playlist.m3u8",
    )
    rt.scheduler._scanned_courseware["_c1"] = [cw1]
    rt.scheduler._scanned_videos["_c1"] = [v1]
    rt.scheduler._item_index["cw_key_1"] = ("courseware", cw1)
    rt.scheduler._item_index["vid_key_1"] = ("video", v1)

    app = create_app(rt)
    client = TestClient(app)

    r = client.get("/api/courses/_c1/resources")
    assert r.status_code == 200
    body = r.json()
    assert body["scanned"] is True
    assert len(body["courseware"]) == 1
    assert body["courseware"][0]["filename"] == "Ch01.pptx"
    assert len(body["videos"]) == 1
    assert body["videos"][0]["title"] == "第1讲回放"

