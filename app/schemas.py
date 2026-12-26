"""HTTP 请求体模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class AnalyzeRequest(BaseModel):
    frame_fps: float | None = None
    frame_interval_seconds: float | None = None
    confidence_threshold: float | None = None
    iou_threshold: float | None = None
    max_frames: int | None = None
    input_size: int | None = None


class LocalImportRequest(BaseModel):
    path: str
    auto_analyze: bool = False


class CloudPullRequest(AnalyzeRequest):
    device_id: str
    channel_id: str = "0"
    begin_time: str
    end_time: str
    record_type: str = "cloud"
    method: str = "queryCloudRecords"
    max_records: int | None = None
    analyze: bool = True


class PlaybackUrlRequest(BaseModel):
    device_id: str
    channel_id: str = "0"
    begin_time: str
    end_time: str
    record_type: str = "cloud"
    allow_hls_fallback: bool = True


class NvrPullRequest(AnalyzeRequest):
    channel: Any = None
    begin_time: str
    end_time: str
    auto_analyze: bool = True


def dump_model(model: BaseModel | None) -> dict[str, Any]:
    if model is None:
        return {}
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=True)
    return model.dict(exclude_none=True)
