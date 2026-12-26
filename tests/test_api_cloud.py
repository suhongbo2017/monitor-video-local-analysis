from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.imou import ImouClient
from app.main import create_app
from conftest import build_settings

APP_ID = "lcdtestapp"
APP_SECRET = "testsecret-value"


def _ok(data: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={"result": {"code": "0", "msg": "操作成功", "data": data}, "id": "resp"},
    )


def _err(code: str, msg: str = "错误") -> httpx.Response:
    return httpx.Response(
        200, json={"result": {"code": code, "msg": msg}, "id": "resp"}
    )


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content.decode("utf-8"))


def test_health_config_page_and_unconfigured_cloud(tmp_path: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        h = health.json()
        assert h["status"] == "ok"
        assert h["database"]["ok"] is True
        assert h["ffmpeg"]["available"] is True
        assert h["model"]["exists"] is False
        assert h["model"]["auto_download"] is False
        assert h["imou"]["configured"] is False
        assert h["imou"]["missing"] == ["IMOU_APP_ID", "IMOU_APP_SECRET"]
        assert "未配置乐橙凭据" in h["imou"]["message"]
        assert APP_SECRET not in health.text

        cfg = client.get("/api/config").json()
        assert cfg["defaults"]["frame_fps"] == 1.0
        assert cfg["allowed_model_input_sizes"] == [320, 416, 512, 640]
        assert cfg["imou"]["configured"] is False
        assert cfg["cloud"]["pull_max_records"] == 3
        assert cfg["import_allowed_roots"]

        status = client.get("/api/cloud/status")
        assert status.status_code == 200
        status_body = status.json()
        assert status_body["configured"] is False
        assert status_body["missing"] == ["IMOU_APP_ID", "IMOU_APP_SECRET"]
        assert "未配置乐橙凭据" in status_body["message"]

        # 未配置凭据时云接口统一 503，且不崩溃
        devices = client.get("/api/cloud/devices")
        assert devices.status_code == 503 and "未配置乐橙凭据" in devices.json()["detail"]
        records = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert records.status_code == 503 and "未配置乐橙凭据" in records.json()["detail"]
        local_records = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert local_records.status_code == 503 and "未配置乐橙凭据" in local_records.json()["detail"]
        pull = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert pull.status_code == 503 and "未配置乐橙凭据" in pull.json()["detail"]
        playback = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert playback.status_code == 503 and "未配置乐橙凭据" in playback.json()["detail"]

        # 静态页面与本地导入目录提示不依赖凭据
        index = client.get("/")
        assert index.status_code == 200
        assert "乐橙视频分析" in index.text
        assert "uploadForm" in index.text and "cloudBanner" in index.text
        assert "cloudRecordType" in index.text
        assert "设备本地录像" in index.text
        assert client.get("/static/app.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/favicon.ico").status_code == 204
        local = client.post("/api/videos/import-local", json={"path": "missing.mp4"})
        assert local.status_code == 400
        assert "data/imports" in local.json()["detail"]

        assert client.get("/api/videos").json() == {
            "items": [],
            "total": 0,
            "limit": 50,
            "offset": 0,
        }
        assert client.get("/api/tasks").json() == {"items": []}


def test_cloud_endpoints_with_mock_http(tmp_path: Path):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID=APP_ID,
        IMOU_APP_SECRET=APP_SECRET,
    )
    state = {"record_error": False, "flv_error": False, "hls_error": False}
    counts = {"token": 0, "device_pages": 0, "query": 0, "flv": 0, "hls": 0}
    captured: dict[str, list[dict[str, Any]]] = {"query": [], "flv": [], "hls": []}
    counter = itertools.count(1)

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _body(request)
        params = payload.get("params", {})
        path = request.url.path
        if path == "/openapi/accessToken":
            counts["token"] += 1
            return _ok({"accessToken": "At_cached_token_123456", "expireTime": 259200})
        if path == "/openapi/v2/device.detail.page":
            counts["device_pages"] += 1
            page = params["page"]
            if page == 1:
                return _ok(
                    {
                        "count": 2,
                        "deviceList": [
                            {
                                "deviceId": "DEV1",
                                "deviceName": "门口",
                                "deviceStatus": "online",
                                "channelList": [
                                    {"channelId": "0", "channelName": "通道1", "channelStatus": "online", "csStatus": "on"}
                                ],
                            },
                            {
                                "deviceId": "DEV2",
                                "deviceName": "车库",
                                "deviceStatus": "offline",
                                "channelList": [],
                            },
                        ],
                    }
                )
            if page == 2:
                return _ok(
                    {
                        "count": 1,
                        "deviceList": [
                            {
                                "deviceId": "DEV3",
                                "deviceName": "后院",
                                "deviceStatus": "online",
                                "channelList": [{"channelId": "0", "channelName": "通道1"}],
                            }
                        ],
                    }
                )
            return _ok({"deviceList": []})
        if path == "/openapi/queryCloudRecords":
            counts["query"] += 1
            captured["query"].append(params)
            if state["record_error"]:
                return _err(
                    "OP1009",
                    f"权限不足 https://leak.example/x?token=abc At_leaktoken123456 {APP_SECRET}",
                )
            return _ok(
                {
                    "records": [
                        {
                            "recordId": "rec-1",
                            "deviceId": "DEV1",
                            "channelId": "0",
                            "beginTime": "2026-12-20 00:10:00",
                            "endTime": "2026-12-20 00:40:00",
                            "size": "100",
                            "thumbUrl": "http://example.invalid/t1.jpg",
                            "encryptMode": 0,
                            "recordRegionId": "reg",
                            "type": "2000",
                        },
                        {
                            "recordId": "rec-2",
                            "deviceId": "DEV1",
                            "channelId": "0",
                            "beginTime": "2026-12-20 00:40:00",
                            "endTime": "2026-12-20 06:00:00",
                            "size": "200",
                            "thumbUrl": "http://example.invalid/t2.jpg",
                            "encryptMode": 0,
                            "recordRegionId": "reg",
                            "type": "1000",
                        },
                    ]
                }
            )
        if path == "/openapi/createDeviceFlvLive":
            counts["flv"] += 1
            captured["flv"].append(params)
            if state["flv_error"]:
                return _err("OP1021", "获取 FLV 播放地址失败")
            n = next(counter)
            return _ok({"flv": f"https://example.invalid/flv_{n}.flv?sig=flvsecret{n}"})
        if path == "/openapi/createDeviceRecordHls":
            counts["hls"] += 1
            captured["hls"].append(params)
            if state["hls_error"]:
                return _err("OP1009", "权限不足")
            n = next(counter)
            return _ok({"url": f"https://example.invalid/hls_{n}/index.m3u8?sig=hlssecret{n}"})
        raise AssertionError(f"unexpected path {path}")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    imou = ImouClient(settings, http_client=http_client)
    app = create_app(settings, imou_client=imou)

    with TestClient(app) as client:
        # 分页获取设备与通道
        resp = client.get("/api/cloud/devices", params={"fetch_all": "true", "page_size": 2})
        assert resp.status_code == 200, resp.text
        devices = resp.json()
        assert devices["configured"] is True
        assert devices["fetched_pages"] == 2
        assert devices["complete"] is True
        assert [d["deviceId"] for d in devices["devices"]] == ["DEV1", "DEV2", "DEV3"]
        assert devices["devices"][0]["channels"][0]["channelId"] == "0"
        assert counts["device_pages"] == 2
        assert counts["token"] == 1

        # 查询云录像片段并入库
        resp = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 06:00:00",
                "page_size": 2,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["count"] == 2
        assert [r["record_id"] for r in body["records"]] == ["rec-1", "rec-2"]
        assert body["records"][0]["begin_time"] == "2026-12-20 00:10:00"
        assert "raw" not in body["records"][0]
        assert captured["query"][0]["queryRange"] == "1-2"
        assert captured["query"][0]["token"] == "At_cached_token_123456"
        assert counts["query"] == 1
        with Database(settings.db_path).connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM cloud_records").fetchone()[0] == 2

        # 回放地址：26 小时请求自动拆成 24h + 2h 两段，token 复用
        resp = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-21 02:00:00",
            },
        )
        assert resp.status_code == 200, resp.text
        playback = resp.json()
        assert playback["count"] == 2
        assert [(s["begin_time"], s["end_time"]) for s in playback["segments"]] == [
            ("2026-12-20 00:00:00", "2026-12-21 00:00:00"),
            ("2026-12-21 00:00:00", "2026-12-21 02:00:00"),
        ]
        assert all(s["protocol"] == "flv" and s["method"] == "createDeviceFlvLive" for s in playback["segments"])
        assert all(s["url"].startswith("https://example.invalid/flv_") for s in playback["segments"])
        assert counts["flv"] == 2
        assert captured["flv"][0]["type"] == "playback"
        assert captured["flv"][0]["recordType"] == "cloudRecord"
        assert counts["token"] == 1
        assert counts["hls"] == 0

        # 云 API 业务错误 -> 502，且错误消息脱敏
        state["record_error"] = True
        resp = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert "OP1009" in detail and "权限不足" in detail
        assert "leak.example" not in detail and "At_leaktoken" not in detail
        assert APP_SECRET not in detail
        state["record_error"] = False

        # 同一天 FLV 失败时自动回退 HLS
        state["flv_error"] = True
        resp = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 10:00:00",
                "end_time": "2026-12-20 11:00:00",
            },
        )
        assert resp.status_code == 200, resp.text
        seg = resp.json()["segments"][0]
        assert seg["protocol"] == "hls"
        assert seg["method"] == "createDeviceRecordHls"
        assert counts["hls"] == 1
        assert captured["hls"][0]["recordType"] == "cloudRecord"
        assert "type" not in captured["hls"][0]

        # FLV 与 HLS 都失败 -> 502，包含两段错误
        state["hls_error"] = True
        resp = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 10:00:00",
                "end_time": "2026-12-20 11:00:00",
            },
        )
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert "生成回放地址失败" in detail
        assert "FLV 接口失败" in detail and "HLS 回退失败" in detail
        assert APP_SECRET not in detail

        # 跨自然日 FLV 失败不回退 HLS
        state["hls_error"] = False
        hls_before = counts["hls"]
        resp = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 23:00:00",
                "end_time": "2026-12-21 01:00:00",
            },
        )
        assert resp.status_code == 502
        assert "跨自然日" in resp.json()["detail"]
        assert counts["hls"] == hls_before

        # 参数校验
        bad_range = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-01-01 00:00:00",
                "end_time": "2026-03-01 00:00:00",
            },
        )
        assert bad_range.status_code == 400
        bad_order = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 06:00:00",
                "end_time": "2026-12-20 00:00:00",
            },
        )
        assert bad_order.status_code == 400
        bad_source = client.get("/api/cloud/devices", params={"source": "bad"})
        assert bad_source.status_code == 400
        assert client.get("/api/cloud/devices", params={"page_size": 51}).status_code == 422
        assert counts["token"] == 1

    assert imou.configured is True


def test_cloud_endpoints_local_record_type_with_mock_http(tmp_path: Path):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID=APP_ID,
        IMOU_APP_SECRET=APP_SECRET,
    )
    state = {"record_error": None}
    captured: dict[str, list[dict[str, Any]]] = {"query_local": [], "flv": [], "hls": []}
    counter = itertools.count(1)

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _body(request)
        params = payload.get("params", {})
        path = request.url.path
        if path == "/openapi/accessToken":
            return _ok({"accessToken": "At_local_token_123456", "expireTime": 259200})
        if path == "/openapi/queryLocalRecords":
            captured["query_local"].append(params)
            if state["record_error"]:
                return _err(state["record_error"], "本地录像查询失败")
            return _ok(
                {
                    "sessionId": "s-1",
                    "records": [
                        {
                            "recordId": "/mnt/dvr/2026-12-20/0/dav/10/1/1/100/10.00.00-11.00.00[R][0@0][0].dav",
                            "channelID": "0",
                            "beginTime": "2026-12-20 10:00:00",
                            "endTime": "2026-12-20 11:00:00",
                            "type": "normal",
                            "fileLength": 959381504,
                        },
                        {
                            "recordId": "/mnt/dvr/2026-12-20/0/dav/11/1/1/101/11.00.00-12.00.00[R][0@0][0].dav",
                            "channelID": "0",
                            "beginTime": "2026-12-20 11:00:00",
                            "endTime": "2026-12-20 12:00:00",
                            "type": "normal",
                            "fileLength": 959184896,
                        },
                    ],
                }
            )
        if path == "/openapi/createDeviceFlvLive":
            captured["flv"].append(params)
            n = next(counter)
            return _ok(
                {
                    "flv": f"https://example.invalid/local_{n}.flv?sig=localflv{n}",
                    "flvHD": f"https://example.invalid/local_hd_{n}.flv?sig=localflvhd{n}",
                }
            )
        if path == "/openapi/createDeviceRecordHls":
            captured["hls"].append(params)
            return _ok({"url": "https://example.invalid/local/index.m3u8?sig=localhls"})
        raise AssertionError(f"unexpected path {path}")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    imou = ImouClient(settings, http_client=http_client)
    app = create_app(settings, imou_client=imou)

    with TestClient(app) as client:
        # 查询设备本地录像片段
        resp = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 23:59:59",
                "page_size": 2,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["configured"] is True
        assert body["record_type"] == "local"
        assert body["method"] == "queryLocalRecords"
        assert body["count"] == 2
        assert body["records"][0]["record_type"] == "local"
        assert body["records"][0]["channel_id"] == "0"
        assert body["records"][0]["size"] == "959381504"
        assert body["records"][0]["begin_time"] == "2026-12-20 10:00:00"
        assert body["records"][0]["type"] == "normal"
        assert "raw" not in body["records"][0]
        assert captured["query_local"][0]["deviceId"] == "DEV1"
        assert captured["query_local"][0]["channelId"] == "0"
        assert captured["query_local"][0]["type"] == "All"
        assert captured["query_local"][0]["queryRange"] == "1-2"
        assert captured["query_local"][0]["token"] == "At_local_token_123456"
        with Database(settings.db_path).connection() as conn:
            rows = conn.execute("SELECT * FROM cloud_records ORDER BY id").fetchall()
            assert len(rows) == 2
            assert rows[0]["record_id"].startswith("/mnt/dvr/")
            assert rows[0]["type"] == "normal"

        # 本地录像回放地址：recordType=localRecord
        resp = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 10:00:00",
                "end_time": "2026-12-20 10:00:20",
            },
        )
        assert resp.status_code == 200, resp.text
        playback = resp.json()
        assert playback["record_type"] == "local"
        assert playback["count"] == 1
        seg = playback["segments"][0]
        assert seg["method"] == "createDeviceFlvLive"
        assert seg["protocol"] == "flv"
        assert "localflvhd" in seg["url"]
        assert captured["flv"][0]["type"] == "playback"
        assert captured["flv"][0]["recordType"] == "localRecord"
        assert captured["flv"][0]["beginTime"] == "2026-12-20 10:00:00"
        assert captured["flv"][0]["endTime"] == "2026-12-20 10:00:20"

        # 错误映射：设备能力不支持 DV1019 -> 502 可读中文
        state["record_error"] = "DV1019"
        resp = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert "DV1019" in detail and "设备能力集不支持" in detail

        # 权限不足 OP1009 -> 502；未绑定/通道不存在 DV1028 -> 502
        for code, hint in (("OP1009", "权限不足"), ("DV1028", "设备未绑定或通道不存在")):
            state["record_error"] = code
            resp = client.get(
                "/api/cloud/records",
                params={
                    "device_id": "DEV1",
                    "channel_id": "0",
                    "record_type": "local",
                    "begin_time": "2026-12-20 00:00:00",
                    "end_time": "2026-12-20 01:00:00",
                },
            )
            assert resp.status_code == 502
            assert code in resp.json()["detail"] and hint in resp.json()["detail"]

        # 无录像 OP1019 -> 200 空列表
        state["record_error"] = "OP1019"
        resp = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["count"] == 0
        assert resp.json()["records"] == []
        state["record_error"] = None

        # 参数校验：record_type 非法 400；拉取非法 record_type 400
        bad_type = client.get(
            "/api/cloud/records",
            params={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "bad",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 01:00:00",
            },
        )
        assert bad_type.status_code == 400
        assert "record_type" in bad_type.json()["detail"]
        bad_playback = client.post(
            "/api/cloud/playback-url",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "bad",
                "begin_time": "2026-12-20 10:00:00",
                "end_time": "2026-12-20 10:00:20",
            },
        )
        assert bad_playback.status_code == 400
        bad_pull = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "bad",
                "begin_time": "2026-12-20 10:00:00",
                "end_time": "2026-12-20 10:00:20",
            },
        )
        assert bad_pull.status_code == 400
        assert "record_type" in bad_pull.json()["detail"]
        assert APP_SECRET not in resp.text

    assert imou.configured is True
