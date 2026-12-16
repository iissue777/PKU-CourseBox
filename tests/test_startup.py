import json
import socket
import time
from pathlib import Path

from pku_sync.desktop.splash import SplashHandle
from pku_sync.desktop.window import _pick_available_port
from run_app import DEFAULT_SERVER_PORT, _read_configured_port


def test_pick_available_port_is_fast_and_handles_conflict() -> None:
    # 1. 占用一个临时端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = int(blocker.getsockname()[1])

        t0 = time.perf_counter()
        picked = _pick_available_port(busy_port)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert picked != busy_port
        assert 1024 <= picked <= 65535
        assert elapsed_ms < 200.0

    # 2. 释放后应能立即选中该空闲端口（不再触发 Windows 2000ms connect_ex 超时）
    t1 = time.perf_counter()
    picked_free = _pick_available_port(busy_port)
    elapsed_free_ms = (time.perf_counter() - t1) * 1000.0

    assert picked_free == busy_port
    assert elapsed_free_ms < 200.0


def test_read_configured_port_variants(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert _read_configured_port(missing) == DEFAULT_SERVER_PORT

    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps({"server_port": 19999}), encoding="utf-8")
    assert _read_configured_port(valid) == 19999

    broken = tmp_path / "broken.json"
    broken.write_text("{not valid json", encoding="utf-8")
    assert _read_configured_port(broken) == DEFAULT_SERVER_PORT

    out_of_range = tmp_path / "out_of_range.json"
    out_of_range.write_text(json.dumps({"server_port": 80}), encoding="utf-8")
    assert _read_configured_port(out_of_range) == DEFAULT_SERVER_PORT


def test_splash_handle_close_is_idempotent() -> None:
    handle = SplashHandle()
    handle.close()
    handle.close()
    assert handle._closed.is_set()
