"""HTTP 请求体模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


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


class GbCaptureRequest(AnalyzeRequest):
    duration_sec: int | None = None
    auto_analyze: bool = True


class GbImportRequest(AnalyzeRequest):
    auto_analyze: bool = True


class GbHistoryFetchRequest(AnalyzeRequest):
    start: str = ""
    end: str = ""
    mode: str = "playback"
    auto_analyze: bool = True


class ActivityScanRequest(BaseModel):
    channel_id: str = ""
    start: str = ""
    end: str = ""
    source: str = "auto"
    nvr_id: str = ""
    dahua_channel: int | None = None


class ActivityPlayRequest(BaseModel):
    channel_id: str = ""
    start: str = ""
    end: str = ""


class NvrDownloadRequest(BaseModel):
    start: str = ""
    end: str = ""


class AuthPasswordRequest(BaseModel):
    password: str = Field(repr=False)


class AuthChangePasswordRequest(BaseModel):
    current_password: str = Field(repr=False)
    new_password: str = Field(repr=False)


class NetworkConfigRequest(BaseModel):
    mode: str


class DahuaNvrConfigInput(BaseModel):
    nvr_id: str
    name: str = ""
    host: str = ""
    port: int = 37777
    username: str = ""
    password: str = Field(default="", repr=False)
    channel_map: str = ""
    tz_offset: str = "+08:00"
    stream_type: str = "main"


class DahuaConfigUpdateRequest(BaseModel):
    nvrs: list[DahuaNvrConfigInput] = Field(default_factory=list)


class DahuaPreviewCaptureRequest(BaseModel):
    nvr_id: str = ""
    stream_type: str = ""


class DahuaMappingAutoRequest(BaseModel):
    nvr_id: str = ""
    overwrite: bool = False


class DahuaMappingUpdateRequest(BaseModel):
    nvr_id: str = ""
    channel_map: str = ""


class DahuaDownloadRequest(AnalyzeRequest):
    nvr_id: str = ""
    channel: int | None = None
    channel_id: str = ""
    start: str = ""
    end: str = ""
    stream_type: str = "main"
    auto_analyze: bool = True


class VideoRenameRequest(BaseModel):
    name: Any = ""


def dump_model(model: BaseModel | None) -> dict[str, Any]:
    if model is None:
        return {}
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=True)
    return model.dict(exclude_none=True)
