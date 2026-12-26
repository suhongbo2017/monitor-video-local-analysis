from __future__ import annotations

import itertools
import json
from typing import Any, Callable

import httpx
import pytest

from app.imou import (
    DEVICE_DETAIL_PATH,
    ImouApiError,
    ImouClient,
    ImouNotConfiguredError,
    make_sign,
)
from conftest import build_settings

APP_ID = "lcdtestapp"
APP_SECRET = "testsecret"


class FakeClock:
    def __init__(self, now: float = 1700000000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def ok(data: Any = None, msg: str = "操作成功") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "result": {"code": "0", "msg": msg, "data": data if data is not None else {}},
            "id": "resp-id",
        },
    )


def api_error(code: str, msg: str = "错误") -> httpx.Response:
    return httpx.Response(
        200, json={"result": {"code": code, "msg": msg}, "id": "resp-id"}
    )


def body_of(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content.decode("utf-8"))


def make_client(
    tmp_path,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    clock: FakeClock | None = None,
    **overrides: Any,
) -> tuple[ImouClient, dict[str, Any]]:
    defaults: dict[str, Any] = {
        "IMOU_APP_ID": APP_ID,
        "IMOU_APP_SECRET": APP_SECRET,
    }
    defaults.update(overrides)
    settings = build_settings(tmp_path, **defaults)
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    counter = itertools.count(1)
    client = ImouClient(
        settings,
        http_client=http_client,
        clock=clock or FakeClock(),
        nonce_factory=lambda: f"nonce-{next(counter)}",
        request_id_factory=lambda: f"req-{next(counter)}",
    )
    return client, defaults


def test_token_cached_and_request_signed(tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []
    device_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        calls.append((request.url.path, payload))
        if request.url.path == "/openapi/accessToken":
            assert payload["params"] == {}
            return ok({"accessToken": "At_token_one_123456", "expireTime": 259200})
        if request.url.path == "/openapi/v2/device.detail.page":
            device_payloads.append(payload)
            return ok({"count": 0, "deviceList": []})
        raise AssertionError(f"unexpected path {request.url.path}")

    client, _ = make_client(tmp_path, handler)
    try:
        client.list_devices_page(page=1, page_size=10)
        client.list_devices_page(page=2, page_size=10)
    finally:
        client.close()

    assert [path for path, _ in calls] == [
        "/openapi/accessToken",
        "/openapi/v2/device.detail.page",
        "/openapi/v2/device.detail.page",
    ]
    assert len(device_payloads) == 2
    for payload in device_payloads:
        system = payload["system"]
        assert system["ver"] == "1.0"
        assert system["appId"] == APP_ID
        assert system["time"] == 1700000000
        assert system["sign"] == make_sign(APP_SECRET, system["time"], system["nonce"])
        assert payload["params"]["token"] == "At_token_one_123456"
        assert payload["params"]["source"] == "bindAndShare"
        assert APP_SECRET not in str(payload)
        assert "appSecret" not in str(payload)
    assert device_payloads[0]["params"]["page"] == 1
    assert device_payloads[1]["params"]["page"] == 2
    assert DEVICE_DETAIL_PATH == "v2/device.detail.page"


def test_token_near_expiry_is_refreshed_and_reused_within_window(tmp_path):
    clock = FakeClock()
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if request.url.path == "/openapi/accessToken":
            token_calls += 1
            return ok(
                {
                    "accessToken": f"At_token_{token_calls}_abcdef",
                    "expireTime": 1000,
                }
            )
        assert request.url.path == "/openapi/v2/device.detail.page"
        return ok({"deviceList": []})

    client, _ = make_client(tmp_path, handler, clock=clock)
    try:
        client.list_devices_page()
        clock.advance(699)  # 尚未进入 300s 刷新窗口，复用缓存
        client.list_devices_page()
        assert token_calls == 1
        clock.advance(2)  # 701 > 1000 - 300，进入刷新窗口
        client.list_devices_page()
        assert token_calls == 2
    finally:
        client.close()


def test_tk1002_refreshes_token_and_retries_once(tmp_path):
    token_calls = 0
    device_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            token_calls += 1
            return ok(
                {
                    "accessToken": f"At_token_{token_calls}_abcdef",
                    "expireTime": 259200,
                }
            )
        token = payload["params"]["token"]
        device_tokens.append(token)
        if token == "At_token_1_abcdef":
            return api_error("TK1002", "token 已过期或不存在，请重新获取 token")
        return ok(
            {
                "deviceList": [
                    {
                        "deviceId": "DEV001",
                        "deviceName": "客厅",
                        "deviceStatus": "online",
                        "channelList": [{"channelId": "0", "channelName": "通道1"}],
                    }
                ]
            }
        )

    client, _ = make_client(tmp_path, handler)
    try:
        result = client.list_devices_page()
    finally:
        client.close()

    assert token_calls == 2
    assert device_tokens == ["At_token_1_abcdef", "At_token_2_abcdef"]
    assert result["devices"][0]["deviceId"] == "DEV001"
    assert result["devices"][0]["channels"][0]["channelId"] == "0"


def test_tk1002_twice_does_not_loop_forever(tmp_path):
    token_calls = 0
    device_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, device_calls
        if request.url.path == "/openapi/accessToken":
            token_calls += 1
            return ok({"accessToken": f"At_token_{token_calls}_abcdef", "expireTime": 259200})
        device_calls += 1
        return api_error("TK1002", "token 已过期")

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc_info:
            client.list_devices_page()
    finally:
        client.close()
    assert exc_info.value.code == "TK1002"
    assert token_calls == 2
    assert device_calls == 2


def test_access_token_error_is_not_cached(tmp_path):
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        token_calls += 1
        return api_error("SN1001", "签名校验异常")

    client, _ = make_client(tmp_path, handler)
    try:
        for _ in range(2):
            with pytest.raises(ImouApiError) as exc_info:
                client.list_devices_page()
            assert exc_info.value.code == "SN1001"
            assert "签名校验失败" in str(exc_info.value)
    finally:
        client.close()
    assert token_calls == 2


def test_unconfigured_client_raises_clear_error_without_http(tmp_path):
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError("should not call HTTP")

    settings = build_settings(tmp_path, IMOU_APP_ID="", IMOU_APP_SECRET="")
    client = ImouClient(
        settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        assert client.configured is False
        assert client.missing_environment() == ["IMOU_APP_ID", "IMOU_APP_SECRET"]
        with pytest.raises(ImouNotConfiguredError) as exc_info:
            client.list_devices_page()
        assert "未配置乐橙凭据" in str(exc_info.value)
        assert "IMOU_APP_ID" in str(exc_info.value)
    finally:
        client.close()
    assert called is False


def test_device_pagination_and_normalization(tmp_path):
    device_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_dev_123456", "expireTime": 259200})
        params = payload["params"]
        device_calls.append(params)
        assert request.url.path == "/openapi/v2/device.detail.page"
        if params["page"] == 1:
            return ok(
                {
                    "count": 2,
                    "deviceList": [
                        {
                            "deviceId": "DEV1",
                            "deviceName": "门口",
                            "deviceModel": "IPC-C22",
                            "deviceStatus": "online",
                            "playTokenV2": "pt_secret",
                            "deviceUsernameV2": "u",
                            "devicePasswordV2": "p",
                            "channelList": [
                                {
                                    "channelId": "0",
                                    "channelName": "通道1",
                                    "channelStatus": "online",
                                    "csStatus": "on",
                                    "resolutions": [
                                        {"name": "1080P", "imageSize": "1920x1080", "streamType": "main"}
                                    ],
                                }
                            ],
                        },
                        {"deviceId": "DEV2", "deviceName": "后院", "channelList": []},
                    ],
                }
            )
        if params["page"] == 2:
            return ok(
                {
                    "count": 1,
                    "deviceList": [
                        {
                            "deviceId": "DEV3",
                            "channelName": "x",
                            "channelList": [{"channelId": 1, "channelName": "通道2"}],
                        }
                    ],
                }
            )
        return ok({"deviceList": []})

    client, _ = make_client(tmp_path, handler)
    try:
        first = client.list_devices_page(page=1, page_size=2, source="bind")
        assert len(first["devices"]) == 2
        assert first["devices"][0]["channels"][0]["channelId"] == "0"
        assert first["devices"][0]["channels"][0]["csStatus"] == "on"
        dumped = json.dumps(first, ensure_ascii=False)
        assert "playTokenV2" not in dumped
        assert "devicePasswordV2" not in dumped

        all_devices = client.list_devices(page_size=2, fetch_all=True, max_pages=5)
        assert all_devices["fetched_pages"] == 2
        assert all_devices["complete"] is True
        assert [d["deviceId"] for d in all_devices["devices"]] == ["DEV1", "DEV2", "DEV3"]
        assert all_devices["devices"][2]["channels"][0]["channelId"] == "1"

        single_page = client.list_devices(page_size=2, fetch_all=False)
        assert single_page["fetched_pages"] == 1
        assert len(single_page["devices"]) == 2
    finally:
        client.close()

    # 首两次分页调用 + 单独一次 + 单页一次
    assert len(device_calls) == 4
    assert device_calls[0]["source"] == "bind"
    assert device_calls[0]["pageSize"] == 2
    assert {c["source"] for c in device_calls[1:]} == {"bindAndShare"}


def test_device_query_validation(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("invalid params should not trigger HTTP")

    client, _ = make_client(tmp_path, handler)
    try:
        for kwargs in (
            {"page": 0, "page_size": 10},
            {"page": 1, "page_size": 0},
            {"page": 1, "page_size": 51},
            {"page": 1, "page_size": 10, "source": "other"},
        ):
            with pytest.raises(ValueError):
                client.list_devices_page(**kwargs)
        with pytest.raises(ValueError):
            client.list_devices(page_size=10, fetch_all=True, max_pages=0)
    finally:
        client.close()


def _record(record_id: str, begin: str, end: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "recordId": record_id,
        "deviceId": "DEV1",
        "channelId": "0",
        "beginTime": begin,
        "endTime": end,
        "size": "123456",
        "thumbUrl": "https://example.test/thumb.jpg",
        "encryptMode": 0,
        "recordRegionId": "region-1",
        "type": "2000",
    }
    payload.update(extra)
    return payload


def test_query_cloud_records_query_range_pagination(tmp_path):
    token_calls = 0
    query_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            token_calls += 1
            return ok({"accessToken": "At_token_q_123456", "expireTime": 259200})
        assert request.url.path == "/openapi/queryCloudRecords"
        params = payload["params"]
        query_calls.append(params)
        if len(query_calls) == 1:
            return ok(
                {
                    "records": [
                        _record("r1", "2026-12-20 00:10:00", "2026-12-20 00:20:00", size=100),
                        _record("r2", "2026-12-20 00:30:00", "2026-12-20 00:40:00"),
                        _record("r3", "2026-12-20 00:50:00", "2026-12-20 01:00:00"),
                    ]
                }
            )
        return ok(
            {
                "records": [
                    _record("r4", "2026-12-20 01:10:00", "2026-12-20 01:20:00"),
                ]
            }
        )

    client, _ = make_client(tmp_path, handler)
    try:
        records = client.query_cloud_records(
            "DEV1",
            "0",
            "2026-12-20 00:00:00",
            "2026-12-20 06:00:00",
            method="queryCloudRecords",
            page_size=3,
        )
    finally:
        client.close()

    assert token_calls == 1
    assert len(query_calls) == 2
    first, second = query_calls
    assert first["beginTime"] == "2026-12-20 00:00:00"
    assert first["endTime"] == "2026-12-20 06:00:00"
    assert first["queryRange"] == "1-3"
    assert second["beginTime"] == "2026-12-20 01:00:00"
    assert second["endTime"] == "2026-12-20 06:00:00"
    assert second["queryRange"] == "1-3"
    assert all(c["token"] == "At_token_q_123456" for c in query_calls)
    assert [r["record_id"] for r in records] == ["r1", "r2", "r3", "r4"]
    assert records[0]["size"] == "100"
    assert records[0]["encrypt_mode"] == 0
    assert records[0]["begin_time"] == "2026-12-20 00:10:00"
    assert records[0]["type"] == "2000"
    assert "raw" in records[0]


def test_query_cloud_records_stops_at_end_and_handles_op1019(tmp_path):
    calls = 0
    mode = "full_end"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_s_123456", "expireTime": 259200})
        calls += 1
        if mode == "no_records":
            return api_error("OP1019", "该时间段无录像")
        params = payload["params"]
        assert params["queryRange"] == "1-2"
        return ok(
            {
                "records": [
                    _record("a1", "2026-12-20 04:00:00", "2026-12-20 05:00:00"),
                    _record("a2", "2026-12-20 05:00:00", "2026-12-20 06:00:00"),
                ]
            }
        )

    client, _ = make_client(tmp_path, handler)
    try:
        records = client.query_cloud_records(
            "DEV1", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00", page_size=2
        )
        assert len(records) == 2
        assert calls == 1  # 本批最大 endTime 已等于查询结束时间，不再请求下一页

        mode = "no_records"
        assert (
            client.query_cloud_records(
                "DEV1", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00", page_size=2
            )
            == []
        )
        assert calls == 2
    finally:
        client.close()


def test_get_cloud_records_reverse_pagination(tmp_path):
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_g_123456", "expireTime": 259200})
        assert request.url.path == "/openapi/getCloudRecords"
        params = payload["params"]
        calls.append(params)
        if len(calls) == 1:
            return ok(
                {
                    "records": [
                        _record("g1", "2026-12-20 05:00:00", "2026-12-20 05:10:00"),
                        _record("g2", "2026-12-20 04:00:00", "2026-12-20 04:10:00"),
                    ]
                }
            )
        return ok(
            {"records": [_record("g3", "2026-12-20 02:00:00", "2026-12-20 02:10:00")]}
        )

    client, _ = make_client(tmp_path, handler)
    try:
        records = client.query_cloud_records(
            "DEV1",
            "0",
            "2026-12-20 00:00:00",
            "2026-12-20 06:00:00",
            method="getCloudRecords",
            page_size=2,
        )
    finally:
        client.close()

    assert len(calls) == 2
    assert calls[0]["count"] == 2
    assert "queryRange" not in calls[0]
    assert calls[0]["beginTime"] == "2026-12-20 00:00:00"
    assert calls[0]["endTime"] == "2026-12-20 06:00:00"
    assert calls[1]["endTime"] == "2026-12-20 03:59:59"
    assert calls[1]["count"] == 2
    assert [r["record_id"] for r in records] == ["g3", "g2", "g1"]


def test_cloud_records_pagination_limit_errors(tmp_path):
    page_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal page_calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_l_123456", "expireTime": 259200})
        page_calls += 1
        params = payload["params"]
        assert payload["params"]["queryRange"] == "1-2"
        # 每次返回满页且时间递增，模拟异常长的分页
        begin = params["beginTime"]
        start_h, start_m = int(begin[11:13]), int(begin[14:16])
        base_minutes = start_h * 60 + start_m
        records = []
        for offset in (10, 20):
            m = base_minutes + offset
            records.append(
                _record(
                    f"p{page_calls}-{offset}",
                    f"2026-12-20 {m // 60:02d}:{m % 60:02d}:00",
                    f"2026-12-20 {m // 60:02d}:{(m % 60) + 5:02d}:00",
                )
            )
        return ok({"records": records})

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc_info:
            client.query_cloud_records(
                "DEV1",
                "0",
                "2026-12-20 00:00:00",
                "2026-12-20 23:00:00",
                page_size=2,
                max_pages=2,
            )
        assert exc_info.value.code == "PAGINATION_LIMIT"
        assert "最大页数" in str(exc_info.value)
    finally:
        client.close()
    assert page_calls == 2


def test_cloud_query_and_playback_parameter_validation(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("validation errors must happen before HTTP")

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "0", "2026-12-20 06:00:00", "2026-12-20 00:00:00")
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00", method="bad")
        with pytest.raises(ValueError):
            client.query_cloud_records("", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00")
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "", "2026-12-20 00:00:00", "2026-12-20 06:00:00")
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00", page_size=0)
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00", page_size=101)
        with pytest.raises(ValueError):
            client.query_cloud_records("DEV", "0", "2026/12/20 00:00:00", "2026-12-20 06:00:00")
        with pytest.raises(ValueError):
            client.query_cloud_records(
                "DEV", "0", "2026-12-20T00:00:00+08:00", "2026-12-20 06:00:00"
            )
        with pytest.raises(ValueError):
            client.create_device_flv_live(
                "DEV", "0", "2026-12-20 00:00:00", "2026-12-21 00:00:01"
            )
        with pytest.raises(ValueError):
            client.create_device_record_hls(
                "DEV", "0", "2026-12-20 23:00:00", "2026-12-21 01:00:00"
            )
    finally:
        client.close()


def test_create_playback_prefers_flv_hd(tmp_path):
    flv_params: list[dict[str, Any]] = []
    mode = {"flv": "hd"}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_f_123456", "expireTime": 259200})
        assert request.url.path == "/openapi/createDeviceFlvLive"
        flv_params.append(payload["params"])
        if mode["flv"] == "hd":
            return ok(
                {
                    "deviceId": "DEV1",
                    "channelId": "0",
                    "flv": "https://example.test/live.flv?sig=abc",
                    "flvHD": "https://example.test/live_hd.flv?sig=def",
                }
            )
        return ok({"flv": "https://example.test/live.flv?sig=abc"})

    client, _ = make_client(tmp_path, handler)
    try:
        result = client.create_playback_url(
            "DEV1", "0", "2026-12-20 10:00:00", "2026-12-21 02:00:00"
        )
        assert result["url"].endswith("live_hd.flv?sig=def")
        assert result["protocol"] == "flv"
        assert result["method"] == "createDeviceFlvLive"
        assert result["quality"] == "hd"

        mode["flv"] = "sd"
        result2 = client.create_playback_url(
            "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 11:00:00"
        )
        assert result2["url"].endswith("live.flv?sig=abc")
        assert result2["quality"] == "sd"
    finally:
        client.close()

    assert len(flv_params) == 2
    params = flv_params[0]
    assert params["deviceId"] == "DEV1"
    assert params["channelId"] == "0"
    assert params["type"] == "playback"
    assert params["recordType"] == "cloudRecord"
    assert params["beginTime"] == "2026-12-20 10:00:00"
    assert params["endTime"] == "2026-12-21 02:00:00"
    assert params["token"] == "At_token_f_123456"


def test_playback_hls_fallback_only_same_day(tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_h_123456", "expireTime": 259200})
        calls.append((request.url.path, payload["params"]))
        if request.url.path == "/openapi/createDeviceFlvLive":
            return api_error("OP1021", "获取播放地址失败")
        if request.url.path == "/openapi/createDeviceRecordHls":
            return ok({"url": "https://example.test/playback/index.m3u8?sig=xyz"})
        raise AssertionError(request.url.path)

    client, _ = make_client(tmp_path, handler)
    try:
        result = client.create_playback_url(
            "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 11:00:00"
        )
        assert result["protocol"] == "hls"
        assert result["method"] == "createDeviceRecordHls"
        assert result["url"].endswith("index.m3u8?sig=xyz")
    finally:
        client.close()

    assert [path for path, _ in calls] == [
        "/openapi/createDeviceFlvLive",
        "/openapi/createDeviceRecordHls",
    ]
    hls_params = calls[1][1]
    assert hls_params["recordType"] == "cloudRecord"
    assert hls_params["beginTime"] == "2026-12-20 10:00:00"
    assert hls_params["endTime"] == "2026-12-20 11:00:00"
    assert "type" not in hls_params
    assert APP_SECRET not in str(calls)


def test_playback_cross_day_does_not_fallback_hls(tmp_path):
    hls_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal hls_called
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_x_123456", "expireTime": 259200})
        if request.url.path == "/openapi/createDeviceFlvLive":
            return api_error("DV1007", "设备离线")
        if request.url.path == "/openapi/createDeviceRecordHls":
            hls_called = True
        raise AssertionError(request.url.path)

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc_info:
            client.create_playback_url(
                "DEV1", "0", "2026-12-20 23:00:00", "2026-12-21 01:00:00"
            )
        assert exc_info.value.code == "DV1007"
        assert "跨自然日" in str(exc_info.value)
        assert "无法回退" in str(exc_info.value)
        assert hls_called is False

        # allow_hls_fallback=False 时同一天也不回退
        with pytest.raises(ImouApiError) as exc_info2:
            client.create_playback_url(
                "DEV1",
                "0",
                "2026-12-20 10:00:00",
                "2026-12-20 11:00:00",
                allow_hls_fallback=False,
            )
        assert exc_info2.value.code == "DV1007"
        assert hls_called is False
    finally:
        client.close()


def test_playback_both_interfaces_fail_reports_combined_error(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_b_123456", "expireTime": 259200})
        if request.url.path == "/openapi/createDeviceFlvLive":
            return api_error("OP1021", "FLV 播放地址失败")
        if request.url.path == "/openapi/createDeviceRecordHls":
            return api_error("OP1009", "权限不足")
        raise AssertionError(request.url.path)

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc_info:
            client.create_playback_url(
                "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 11:00:00"
            )
    finally:
        client.close()
    assert exc_info.value.code == "PLAYBACK_FAILED"
    assert "HLS 回退失败" in str(exc_info.value)
    assert "OP1021" in str(exc_info.value)
    assert "OP1009" in str(exc_info.value)


def test_playback_rejects_non_http_url_and_sanitizes_errors(tmp_path):
    mode = {"response": ok({"flv": "file:///C:/secret.flv?sig=secret"})}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_z_123456", "expireTime": 259200})
        return mode["response"]

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc_info:
            client.create_playback_url(
                "DEV1",
                "0",
                "2026-12-20 10:00:00",
                "2026-12-20 11:00:00",
                allow_hls_fallback=False,
            )
        assert exc_info.value.code == "INVALID_RESPONSE"
        assert "secret" not in str(exc_info.value)

        # 错误码响应中若服务端回显 URL / token / appSecret，必须全部脱敏
        mode["response"] = api_error(
            "OP1009",
            f"拒绝访问 https://bad.test/x?token=abc At_othertoken123456 {APP_SECRET}",
        )
        with pytest.raises(ImouApiError) as exc_info2:
            client.create_device_flv_live(
                "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 11:00:00"
            )
        text = str(exc_info2.value)
        assert "https://bad.test" not in text
        assert "At_othertoken" not in text
        assert APP_SECRET not in text
        assert "权限不足" in text
    finally:
        client.close()


def test_http_invalid_json_and_timeout_errors_are_readable(tmp_path):
    state = {"mode": "http"}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["mode"] == "http":
            return httpx.Response(502, text="bad gateway")
        if state["mode"] == "invalid_json":
            return httpx.Response(200, text="<html>not json</html>")
        if state["mode"] == "timeout":
            raise httpx.ConnectTimeout("timed out", request=request)
        raise AssertionError(state["mode"])

    client, _ = make_client(tmp_path, handler)
    try:
        with pytest.raises(ImouApiError) as exc1:
            client.list_devices_page()
        assert exc1.value.code == "HTTP_502"
        assert "HTTP 502" in str(exc1.value)

        state["mode"] = "invalid_json"
        with pytest.raises(ImouApiError) as exc2:
            client.list_devices_page()
        assert exc2.value.code == "INVALID_RESPONSE"
        assert "无法解析" in str(exc2.value)

        state["mode"] = "timeout"
        with pytest.raises(ImouApiError) as exc3:
            client.list_devices_page()
        assert exc3.value.code == "NETWORK_TIMEOUT"
        assert "请求超时" in str(exc3.value)
    finally:
        client.close()


def _local_record(record_id: str, begin: str, end: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "recordId": record_id,
        "channelID": "0",
        "beginTime": begin,
        "endTime": end,
        "type": "normal",
        "fileLength": 123456,
    }
    payload.update(extra)
    return payload


def test_query_local_records_pagination_and_dedupe(tmp_path):
    token_calls = 0
    local_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            token_calls += 1
            return ok({"accessToken": "At_token_local_123456", "expireTime": 259200})
        assert request.url.path == "/openapi/queryLocalRecords"
        params = payload["params"]
        local_calls.append(params)
        if len(local_calls) == 1:
            return ok(
                {
                    "sessionId": "s-1",
                    "records": [
                        _local_record(
                            "/mnt/dvr/2026-12-20/a.dav",
                            "2026-12-20 00:05:00",
                            "2026-12-20 01:00:00",
                        ),
                        _local_record(
                            "/mnt/dvr/2026-12-20/b.dav",
                            "2026-12-20 01:00:00",
                            "2026-12-20 02:00:00",
                            fileLength=222,
                        ),
                    ],
                }
            )
        return ok(
            {
                "records": [
                    _local_record(
                        "/mnt/dvr/2026-12-20/b.dav",
                        "2026-12-20 01:00:00",
                        "2026-12-20 02:00:00",
                        fileLength=222,
                    ),
                    {
                        "channelID": "0",
                        "beginTime": "2026-12-20 02:00:00",
                        "endTime": "2026-12-20 03:00:00",
                        "type": "normal",
                        "fileLength": 333,
                    },
                ]
            }
        )

    client, _ = make_client(tmp_path, handler)
    try:
        records = client.query_local_records(
            "DEV1",
            "0",
            "2026-12-20 00:00:00",
            "2026-12-20 03:00:00",
            page_size=2,
        )
    finally:
        client.close()

    assert token_calls == 1
    assert len(local_calls) == 2
    first, second = local_calls
    assert first["deviceId"] == "DEV1"
    assert first["channelId"] == "0"
    assert first["beginTime"] == "2026-12-20 00:00:00"
    assert first["endTime"] == "2026-12-20 03:00:00"
    assert first["type"] == "All"
    assert first["queryRange"] == "1-2"
    assert first["token"] == "At_token_local_123456"
    assert second["beginTime"] == "2026-12-20 02:00:00"
    assert second["queryRange"] == "1-2"

    assert [r["record_id"] for r in records] == [
        "/mnt/dvr/2026-12-20/a.dav",
        "/mnt/dvr/2026-12-20/b.dav",
        records[2]["record_id"],
    ]
    assert records[2]["record_id"].startswith("auto-local-")
    assert records[0]["record_type"] == "local"
    assert records[0]["channel_id"] == "0"
    assert records[0]["size"] == "123456"
    assert records[0]["type"] == "normal"
    assert records[1]["size"] == "222"
    assert records[0]["begin_time"] == "2026-12-20 00:05:00"


def test_query_local_records_errors_limits_and_validation(tmp_path):
    mode = {"kind": "empty"}
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_local_e_123456", "expireTime": 259200})
        assert request.url.path == "/openapi/queryLocalRecords"
        calls += 1
        if mode["kind"] == "empty":
            return api_error("OP1019", "该时间段无录像")
        if mode["kind"] == "invalid":
            return ok({"records": "not-a-list"})
        params = payload["params"]
        start = params["beginTime"][11:13]
        hour = int(start)
        return ok(
            {
                "records": [
                    _local_record(
                        f"r{calls}-{i}",
                        f"2026-12-20 {hour + i:02d}:00:00",
                        f"2026-12-20 {hour + i:02d}:30:00",
                    )
                    for i in (0, 1)
                ]
            }
        )

    client, _ = make_client(tmp_path, handler)
    try:
        assert (
            client.query_local_records(
                "DEV1", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00"
            )
            == []
        )
        assert calls == 1

        mode["kind"] = "invalid"
        with pytest.raises(ImouApiError) as exc_info:
            client.query_local_records(
                "DEV1", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00"
            )
        assert exc_info.value.code == "INVALID_RESPONSE"
        assert "records 格式非法" in str(exc_info.value)

        mode["kind"] = "page"
        calls = 0
        with pytest.raises(ImouApiError) as exc_info2:
            client.query_local_records(
                "DEV1",
                "0",
                "2026-12-20 00:00:00",
                "2026-12-20 23:00:00",
                page_size=2,
                max_pages=2,
            )
        assert exc_info2.value.code == "PAGINATION_LIMIT"
        assert "本地录像查询超过最大页数" in str(exc_info2.value)
        assert calls == 2

        calls = 0
        with pytest.raises(ValueError):
            client.query_local_records(
                "DEV1", "0", "2026-12-20 06:00:00", "2026-12-20 00:00:00"
            )
        with pytest.raises(ValueError):
            client.query_local_records(
                "", "0", "2026-12-20 00:00:00", "2026-12-20 06:00:00"
            )
        with pytest.raises(ValueError):
            client.query_local_records(
                "DEV1", "", "2026-12-20 00:00:00", "2026-12-20 06:00:00"
            )
        with pytest.raises(ValueError):
            client.query_local_records(
                "DEV1",
                "0",
                "2026-12-20 00:00:00",
                "2026-12-20 06:00:00",
                page_size=101,
            )
        with pytest.raises(ValueError):
            client.query_local_records(
                "DEV1",
                "0",
                "2026-12-20 00:00:00",
                "2026-12-20 06:00:00",
                file_type="",
            )
        assert calls == 0
    finally:
        client.close()


def test_local_playback_uses_local_record_type_and_error_hints(tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []
    mode = {"flv": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = body_of(request)
        if request.url.path == "/openapi/accessToken":
            return ok({"accessToken": "At_token_lp_123456", "expireTime": 259200})
        calls.append((request.url.path, payload["params"]))
        if request.url.path == "/openapi/createDeviceFlvLive":
            if mode["flv"] == "fail":
                return api_error("OP1021", "FLV 播放地址失败")
            if mode["flv"] == "busy":
                return api_error("FL1006", "已达到个人版套餐3路并发上限")
            if mode["flv"] == "quota":
                return api_error("FL1005", "开发者没有可用带宽且剩余流量不足。")
            return ok(
                {
                    "flv": "https://example.test/local.flv?sig=s1",
                    "flvHD": "https://example.test/local_hd.flv?sig=s2",
                }
            )
        if request.url.path == "/openapi/createDeviceRecordHls":
            return ok({"url": "https://example.test/local/index.m3u8?sig=s3"})
        raise AssertionError(request.url.path)

    client, _ = make_client(tmp_path, handler)
    try:
        flv = client.create_device_flv_live(
            "DEV1",
            "0",
            "2026-12-20 10:00:00",
            "2026-12-20 10:00:20",
            record_type="local",
        )
        assert flv["protocol"] == "flv"
        assert flv["url"].endswith("local_hd.flv?sig=s2")
        assert calls[-1][1]["type"] == "playback"
        assert calls[-1][1]["recordType"] == "localRecord"

        hls = client.create_device_record_hls(
            "DEV1",
            "0",
            "2026-12-20 10:00:00",
            "2026-12-20 10:00:20",
            record_type="local",
        )
        assert hls["protocol"] == "hls"
        assert calls[-1][1]["recordType"] == "localRecord"

        # FLV 失败且同一天时回退 HLS，同样携带 localRecord
        mode["flv"] = "fail"
        fallback = client.create_playback_url(
            "DEV1",
            "0",
            "2026-12-20 10:00:00",
            "2026-12-20 10:00:20",
            record_type="local",
        )
        assert fallback["method"] == "createDeviceRecordHls"
        assert calls[-1][0] == "/openapi/createDeviceRecordHls"
        assert calls[-1][1]["recordType"] == "localRecord"

        # FL1006 有可读错误提示（并发套餐上限）
        mode["flv"] = "busy"
        with pytest.raises(ImouApiError) as busy_exc:
            client.create_playback_url(
                "DEV1",
                "0",
                "2026-12-20 10:00:00",
                "2026-12-20 10:00:20",
                allow_hls_fallback=False,
                record_type="local",
            )
        assert busy_exc.value.code == "FL1006"
        assert "套餐上限" in str(busy_exc.value)

        # FL1005（带宽/流量不足）也有可读提示，且不透传敏感地址
        mode["flv"] = "quota"
        with pytest.raises(ImouApiError) as quota_exc:
            client.create_playback_url(
                "DEV1",
                "0",
                "2026-12-20 10:00:00",
                "2026-12-20 10:00:20",
                allow_hls_fallback=False,
                record_type="local",
            )
        assert quota_exc.value.code == "FL1005"
        assert "带宽" in str(quota_exc.value)
        assert "流量" in str(quota_exc.value)

        # record_type 非法时不发 HTTP
        before = len(calls)
        for kwargs in (
            {"record_type": "cloudRecord"},
            {"record_type": "bad"},
        ):
            with pytest.raises(ValueError):
                client.create_device_flv_live(
                    "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 10:00:20", **kwargs
                )
            with pytest.raises(ValueError):
                client.create_device_record_hls(
                    "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 10:00:20", **kwargs
                )
            with pytest.raises(ValueError):
                client.create_playback_url(
                    "DEV1", "0", "2026-12-20 10:00:00", "2026-12-20 10:00:20", **kwargs
                )
        assert len(calls) == before
    finally:
        client.close()
