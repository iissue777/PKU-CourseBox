import json

from pku_sync.engine.hls_downloader import parse_m3u8_manifest, rewrite_local_m3u8
from pku_sync.providers.base import CourseInfo
from pku_sync.providers.video_hqy import HqyVideoProvider


def test_parse_hqy_video_table_html() -> None:
    course = CourseInfo(course_id="_999_1", name="科工导论", term="2026秋", url="")
    html = """
    <table>
      <tbody id="listContainer_databody">
        <tr>
          <th>第1讲 绪论</th>
          <td><span class="table-data-cell-value">2026-09-14 08:00</span></td>
          <td><span class="table-data-cell-value">张教授</span></td>
          <td><span class="table-data-cell-value"><a href="playVideo.action?id=101">观看回放</a></span></td>
        </tr>
      </tbody>
    </table>
    """
    videos = HqyVideoProvider.parse_hqy_video_table_html(html, course=course)
    assert len(videos) == 1
    assert videos[0].stream_type == "hqy_lazy"
    assert "第1讲 绪论" in videos[0].title
    assert videos[0].recorded_at == "2026-09-14 08:00"
    assert videos[0].teacher == "张教授"
    assert videos[0].playback_page_url.endswith("playVideo.action?id=101")


def test_parse_sub_info_json_hls_and_mp4() -> None:
    hls_payload = json.dumps(
        {
            "list": [
                {
                    "sub_content": json.dumps(
                        {
                            "save_playback": {
                                "is_m3u8": "yes",
                                "contents": "https://resourcese.pku.edu.cn/play/0/a/b/playlist.m3u8",
                            }
                        }
                    )
                }
            ]
        }
    )
    assert HqyVideoProvider.parse_sub_info_json(hls_payload) == (
        "hls",
        "https://resourcese.pku.edu.cn/play/0/a/b/playlist.m3u8",
    )

    mp4_payload = json.dumps(
        {
            "list": [
                {
                    "sub_content": json.dumps(
                        {
                            "save_playback": {
                                "is_m3u8": "no",
                                "contents": "https://resourcese.pku.edu.cn/replay/lecture1.mp4?token=abc",
                            }
                        }
                    )
                }
            ]
        }
    )
    assert HqyVideoProvider.parse_sub_info_json(mp4_payload) == (
        "direct",
        "https://resourcese.pku.edu.cn/replay/lecture1.mp4?token=abc",
    )


def test_parse_video_list_extracts_m3u8_and_direct() -> None:
    course = CourseInfo(course_id="_1_1", name="普通物理", term="2026秋", url="")
    html = """
    <script>
      var playUrl = "https://resourcese.pku.edu.cn/play/0/harpocrates/abc123XYZ/playlist.m3u8?title=%E7%AC%AC1%E8%AE%B2";
    </script>
    <a href="/webapps/bb-streammedia-hqy-BBLEARN/downloadVideo.action?resourceId=abc123XYZ">第1讲下载</a>
    """
    videos, _ = HqyVideoProvider.parse_video_list_html(
        html,
        course=course,
        section_name="教学视频",
        page_url="https://course.pku.edu.cn/webapps/bb-streammedia-hqy-BBLEARN/play.action",
    )
    assert len(videos) == 2
    assert any(v.stream_type == "hls" and v.title == "第1讲" for v in videos)
    assert any(v.stream_type == "direct" for v in videos)


def test_build_hqy_download_url_from_m3u8() -> None:
    m3u8 = "https://resourcese.pku.edu.cn/play/0/harpocrates/hash9988/playlist.m3u8?title=test"
    dl = HqyVideoProvider.build_hqy_download_url_from_m3u8(m3u8)
    assert dl == "https://course.pku.edu.cn/webapps/bb-streammedia-hqy-BBLEARN/downloadVideo.action?resourceId=hash9988"


def test_parse_m3u8_manifest_plain_and_drm() -> None:
    plain = """#EXTM3U
#EXT-X-TARGETDURATION:10
#EXTINF:10.0,
seg001.ts
#EXTINF:10.0,
seg002.ts
#EXT-X-ENDLIST
"""
    res = parse_m3u8_manifest(plain, "https://resourcese.pku.edu.cn/play/0/a/b/playlist.m3u8")
    assert not res["is_master"]
    assert not res["encrypted"]
    assert len(res["segments"]) == 2
    assert res["segments"][0].endswith("/seg001.ts")

    drm = """#EXTM3U
#EXT-X-KEY:METHOD=SAMPLE-AES,URI="https://license.example.com/key"
#EXTINF:10.0,
seg001.ts
"""
    res_drm = parse_m3u8_manifest(drm, "https://example.com/playlist.m3u8")
    assert res_drm["encrypted"] is True

    aes = """#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="https://resourcese.pku.edu.cn/key.bin",IV=0x00000000000000000000000000000001
#EXTINF:10.0,
seg001.ts
#EXTINF:10.0,
seg002.ts
"""
    res_aes = parse_m3u8_manifest(aes, "https://resourcese.pku.edu.cn/play/playlist.m3u8")
    assert res_aes["aes128_standard"] is True
    assert res_aes["encrypted"] is False
    assert "https://resourcese.pku.edu.cn/key.bin" in res_aes["key_uris"]

    rewritten = rewrite_local_m3u8(
        aes,
        ["000000.ts", "000001.ts"],
        {"https://resourcese.pku.edu.cn/key.bin": "key_0.bin"},
    )
    assert 'URI="key_0.bin"' in rewritten
    assert "000000.ts" in rewritten
    assert "000001.ts" in rewritten
