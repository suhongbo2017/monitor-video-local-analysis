from __future__ import annotations

import ctypes
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import dahua_netsdk as d
from app.config import ConfigError, Settings
from app.dahua_netsdk import (
    DahuaApiError,
    DahuaNetSdkClient,
    DahuaNotConfiguredError,
    DahuaSdkUnavailableError,
    NET_DEVICEINFO_Ex,
    NET_RECORDFILE_INFO,
    NET_TIME,
    friendly_sdk_error,
    net_time_to_datetime,
    parse_channel_map,
    parse_channel_titles_json,
    parse_dahua_time,
    resolve_channel_selection,
    to_net_time,
)
from conftest import FakeDahuaSdk, build_settings


def test_official_struct_layout_sizes():
    # 与官方 SDK C# NET_TIME / NET_RECORDFILE_INFO / NET_DEVICEINFO_Ex 对齐
    assert ctypes.sizeof(NET_TIME) == 24
    assert ctypes.sizeof(NET_RECORDFILE_INFO) == 196
    assert ctypes.sizeof(NET_DEVICEINFO_Ex) == 100


def test_local_time_conversion_roundtrip(tmp_path: Path):
    settings = build_settings(tmp_path)
    utc = parse_dahua_time("2026-12-29 12:00:00", settings, "开始时间")
    assert utc == datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
    assert parse_dahua_time("2026-12-29T12:00:00+08:00", settings) == utc
    assert parse_dahua_time("2026-12-29T04:00:00Z", settings) == utc
    net = to_net_time(utc, settings.dahua_nvr_tz_offset)
    assert (net.dwYear, net.dwMonth, net.dwDay, net.dwHour, net.dwMinute, net.dwSecond) == (
        2026,
        12,
        29,
        12,
        0,
        0,
    )
    assert net_time_to_datetime(net, "+08:00") == utc
    assert net_time_to_datetime(NET_TIME(), "+08:00") is None
    with pytest.raises(ValueError):
        parse_dahua_time("", settings, "开始时间")
    with pytest.raises(ValueError):
        parse_dahua_time("not-a-time", settings, "开始时间")


def test_channel_map_parse_and_selection():
    mapping = parse_channel_map("34020000001310000001=0, 34020000001310000002=1")
    assert mapping == {"34020000001310000001": 0, "34020000001310000002": 1}
    assert resolve_channel_selection({"channel_id": "34020000001310000002"}, mapping) == (
        1,
        "34020000001310000002",
    )
    assert resolve_channel_selection({"channel": 3}, mapping) == (3, None)
    assert resolve_channel_selection(
        {"channel": 1, "channel_id": "34020000001310000002"}, mapping
    ) == (1, "34020000001310000002")
    with pytest.raises(ValueError):
        parse_channel_map("bad-token")
    with pytest.raises(ValueError):
        parse_channel_map("a=-1")
    with pytest.raises(ValueError):
        parse_channel_map("a=0,a=1")
    with pytest.raises(ValueError):
        resolve_channel_selection({"channel_id": "unknown"}, mapping)
    with pytest.raises(ValueError):
        resolve_channel_selection({"channel": 0, "channel_id": "34020000001310000001"}, {"34020000001310000001": 2})
    with pytest.raises(ValueError):
        resolve_channel_selection({}, mapping)
    with pytest.raises(ValueError):
        resolve_channel_selection({"channel": 1024}, mapping)


def test_config_validation(tmp_path: Path):
    with pytest.raises(ConfigError):
        build_settings(tmp_path, DAHUA_NVR_PORT=0)
    with pytest.raises(ConfigError):
        build_settings(tmp_path, DAHUA_NVR_HOST="rtsp://192.168.1.5")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, DAHUA_NVR_TZ_OFFSET="UTC+8")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, DAHUA_NVR_STREAM_TYPE="third")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, DAHUA_DOWNLOAD_MAX_SEC=0)


def test_status_missing_config_and_sdk(tmp_path: Path):
    settings = build_settings(tmp_path)
    client = DahuaNetSdkClient(settings)
    status = client.status()
    assert status["configured"] is False
    assert status["ready"] is False
    assert status["missing"] == [
        "DAHUA_NVR_HOST",
        "DAHUA_NVR_USERNAME",
        "DAHUA_NVR_PASSWORD",
    ]
    assert "未配置大华 NVR 直连" in status["message"]
    with pytest.raises(DahuaNotConfiguredError):
        client.list_channels()

    configured = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="super-secret-value",
        DAHUA_NETSDK_DIR=str(tmp_path / "missing_sdk"),
    )
    client2 = DahuaNetSdkClient(configured)
    status2 = client2.status()
    assert status2["configured"] is True
    assert status2["sdk_available"] is False
    assert status2["ready"] is False
    assert "NetSDK" in (status2["message"] or "")
    assert "super-secret-value" not in str(status2)
    with pytest.raises(DahuaSdkUnavailableError):
        client2.list_channels()


def test_channel_title_json_and_fallback(tmp_path: Path):
    titles = parse_channel_titles_json(
        '{"params":{"table":[{"Name":"成品仓2"},{"Name":"3F仓库"}]}}'.encode("utf-8")
    )
    assert titles == ["成品仓2", "3F仓库"]
    assert parse_channel_titles_json(
        '{"params":{"table":{"2":{"Name":"C"},"0":{"Name":"A"},"1":{"Name":"B"}}}}'.encode("utf-8")
    ) == ["A", "B", "C"]
    assert parse_channel_titles_json(b"not json") == []

    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="secret-password",
    )
    fake = FakeDahuaSdk(channel_count=3)
    fake.fail_channel_title_config = True
    client = DahuaNetSdkClient(settings, sdk=fake)
    channels = client.list_channels()
    assert [item["name"] for item in channels["channels"]] == ["大门入口", "仓库A", "仓库B"]
    assert fake.query_channel_name_calls
    assert fake.logout_calls == [1001]


def test_fake_sdk_channels_query_and_errors(tmp_path: Path):
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="secret-password",
        DAHUA_NVR_CHANNEL_MAP="gb-ch1=0,gb-ch2=1",
    )
    fake = FakeDahuaSdk(channel_count=4)
    client = DahuaNetSdkClient(settings, sdk=fake)
    assert client.status()["ready"] is True

    channels = client.list_channels()
    assert channels["channel_count"] == 4
    assert channels["serial_number"] == "FAKE-SERIAL-001"
    assert channels["channels"][0] == {
        "channel": 0,
        "name": "大门入口",
        "channel_id": "gb-ch1",
    }
    assert channels["channels"][1]["name"] == "仓库A"
    assert channels["channels"][1]["channel_id"] == "gb-ch2"
    assert fake.channel_title_config_calls == [(1001, b"ChannelTitle", -1)]
    assert fake.logout_calls == [1001]

    start = parse_dahua_time("2026-12-29T04:00:00Z", settings)
    end = parse_dahua_time("2026-12-29T04:10:00Z", settings)
    result = client.query_records(0, start, end)
    assert result["count"] == 2
    assert result["stream_type"] == "main"
    assert result["records"][0]["name"] == "rec-0001"
    assert result["records"][0]["start_time"] == "2026-12-29T04:00:00Z"
    assert result["records"][0]["end_time"] == "2026-12-29T04:05:00Z"
    assert result["records"][0]["duration_sec"] == 300.0
    assert result["records"][0]["file_size"] == 4096 * 1024
    assert fake.stream_mode_calls == [(1001, 6, 1)]
    assert fake.logout_calls == [1001, 1001]

    # 无录像错误码按空列表处理
    fake.fail_query_code = 0x80000018
    empty = client.query_records(0, start, end)
    assert empty["records"] == []
    assert empty["count"] == 0
    fake.fail_query_code = 0

    # 登录失败：错误码可读，不泄露密码
    fake.fail_login_code = 0x8000006B
    with pytest.raises(DahuaApiError) as exc_info:
        client.list_channels()
    assert "连接超时" in str(exc_info.value)
    assert "secret-password" not in str(exc_info.value)
    fake.fail_login_code = 0

    # 查询失败
    fake.fail_query_code = 0x80000017
    with pytest.raises(DahuaApiError) as exc_info2:
        client.query_records(0, start, end)
    assert "设备不支持该操作" in str(exc_info2.value)
    assert "secret-password" not in str(exc_info2.value)
    fake.fail_query_code = 0
    assert friendly_sdk_error(0x80000018).startswith("未找到录像文件")
    assert "0x" in friendly_sdk_error(0x12345678)


def test_fake_sdk_download_success_and_failure(tmp_path: Path):
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="secret-password",
    )
    fake = FakeDahuaSdk()
    client = DahuaNetSdkClient(settings, sdk=fake)
    start = parse_dahua_time("2026-12-29T04:00:00Z", settings)
    end = parse_dahua_time("2026-12-29T04:05:00Z", settings)
    dest = tmp_path / "clip.dav"
    progress: list[tuple[int, str]] = []
    result = client.download_by_time(
        0,
        start,
        end,
        dest,
        stream_type="sub",
        progress_cb=lambda pct, msg: progress.append((pct, msg)),
    )
    assert dest.is_file() and dest.stat().st_size == fake.download_bytes + 4
    assert result["size_bytes"] == fake.download_bytes + 4
    assert result["media_duration_sec"] == 300.0
    assert result["download_speed_ratio"] and result["download_speed_ratio"] > 0
    assert result["stream_type"] == "sub"
    assert result["stopped"] is True
    assert fake.download_handles == [2002]
    assert fake.stop_download_calls == [2002]
    assert fake.stream_mode_calls[-1] == (1001, 6, 2)

    # 启动下载失败
    fake.fail_download_start = 0x80000018
    with pytest.raises(DahuaApiError) as exc_info:
        client.download_by_time(0, start, end, tmp_path / "fail.dav")
    assert "未找到录像文件" in str(exc_info.value)
    assert fake.stop_download_calls == [2002]
    assert not (tmp_path / "fail.dav").exists()
    fake.fail_download_start = 0

    # 文件超限时清理
    fake.download_bytes = 5000
    small = build_settings(
        tmp_path / "small",
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="secret-password",
        DAHUA_DOWNLOAD_MAX_MB=1,
    )
    client_small = DahuaNetSdkClient(small, sdk=fake)
    # 真实 MB 上限 1 MB，fake 5KB 不超；用 cancel 测试不可用，改为 size_limit 直接验证超限分支
    with pytest.raises(DahuaApiError):
        client_small.download_by_time(
            0, start, end, tmp_path / "big.dav", max_bytes=100
        )
    assert not (tmp_path / "big.dav").exists()


def test_real_sdk_dll_loads_if_available(tmp_path: Path):
    sdk_dir = (Path.cwd() / ".cache" / "dahua_sdk" / "sdk" / "libs" / "dhnetsdk.dll").resolve()
    if not sdk_dir.is_file():
        pytest.skip("本机未安装大华 NetSDK（.cache/dahua_sdk/sdk/libs）")
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="127.0.0.1",
        DAHUA_NVR_PORT=1,
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="not-a-real-password",
        DAHUA_NETSDK_DIR=str(sdk_dir.parent),
        DAHUA_NVR_TIMEOUT_SEC=1,
    )
    client = DahuaNetSdkClient(settings)
    assert client.status()["sdk_available"] is True
    # 端口 1 无可达设备：真实 DLL 登录必须快速失败并返回可读错误，而不是崩溃
    with pytest.raises(DahuaApiError) as exc_info:
        client.list_channels()
    assert "登录大华 NVR 失败" in str(exc_info.value)
    assert "not-a-real-password" not in str(exc_info.value)
