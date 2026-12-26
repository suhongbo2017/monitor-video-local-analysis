from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from app.detector import (
    DetectorError,
    LetterboxMeta,
    PersonDetector,
    annotate_image,
    letterbox_image,
    nms_xyxy,
    postprocess_person,
)


def _raw_layout_84(entries: list[tuple[int, float, float, float, float, float, float, int]]) -> np.ndarray:
    """构造 [1, 84, N] 的 YOLOv8/YOLO11 风格原始输出。"""
    n = len(entries)
    raw = np.zeros((1, 84, n), dtype=np.float32)
    for col, (cx, cy, w, h, person_score, _extra, _u, _v) in enumerate(
        [(e[1], e[2], e[3], e[4], e[5], 0.0, 0.0, 0) for e in entries]
    ):
        raw[0, 0, col] = cx
        raw[0, 1, col] = cy
        raw[0, 2, col] = w
        raw[0, 3, col] = h
        raw[0, 4, col] = person_score
    return raw


def test_letterbox_landscape_and_portrait():
    meta_identity = LetterboxMeta(640, 640, 640, 1.0, 1.0, 0, 0)
    assert meta_identity.orig_width == 640

    landscape = Image.new("RGB", (1280, 720), (255, 0, 0))
    tensor, meta = letterbox_image(landscape, 640)
    assert tensor.shape == (1, 3, 640, 640)
    assert tensor.dtype == np.float32
    assert meta.orig_width == 1280 and meta.orig_height == 720
    assert meta.scale_x == pytest.approx(0.5) and meta.scale_y == pytest.approx(0.5)
    assert meta.pad_x == 0 and meta.pad_y == 140
    # 灰边 114/255
    assert tensor[0, 0, 0, 0] == pytest.approx(114 / 255.0, abs=1e-6)
    # 有效区域内的红色像素
    assert tensor[0, 0, 200, 320] == pytest.approx(1.0, abs=1e-5)
    assert tensor[0, 1, 200, 320] == pytest.approx(0.0, abs=1e-5)
    assert tensor[0, 2, 200, 320] == pytest.approx(0.0, abs=1e-5)
    assert tensor[0, 0, 639, 0] == pytest.approx(114 / 255.0, abs=1e-6)

    portrait = Image.new("RGB", (300, 600), (0, 255, 0))
    tensor2, meta2 = letterbox_image(portrait, 640)
    assert tensor2.shape == (1, 3, 640, 640)
    assert meta2.pad_x == 160 and meta2.pad_y == 0
    assert meta2.scale_x == pytest.approx(320 / 300)
    assert meta2.scale_y == pytest.approx(640 / 600)
    assert tensor2[0, 1, 100, 200] == pytest.approx(1.0, abs=1e-5)
    assert tensor2[0, 1, 100, 10] == pytest.approx(114 / 255.0, abs=1e-6)

    with pytest.raises(ValueError):
        letterbox_image(landscape, 0)


def test_postprocess_person_layout_mapping_threshold_and_nms():
    # 原图 640x480 通过 letterbox 到 640x640：scale=1, pad_y=80
    meta = LetterboxMeta(
        orig_width=640, orig_height=480, input_size=640, scale_x=1.0, scale_y=1.0, pad_x=0, pad_y=80
    )
    entries = [
        (0, 320.0, 320.0, 100.0, 200.0, 0.90, 0.0, 0.0, 0),
        (1, 322.0, 320.0, 100.0, 200.0, 0.75, 0.0, 0.0, 0),  # 与 #0 高重叠，NMS 抑制
        (2, 320.0, 320.0, 80.0, 80.0, 0.0, 0.0, 0.0, 0),  # 非 person 类别
        (3, 50.0, 100.0, 20.0, 20.0, 0.20, 0.0, 0.0, 0),  # 低于 0.5 阈值
        (4, 100.0, 200.0, 40.0, 60.0, 0.60, 0.0, 0.0, 0),
    ]
    raw = _raw_layout_84(entries)
    raw[0, 4 + 2, 2] = 0.99  # 非 person 类别得分高也不应输出

    results = postprocess_person(raw, meta, confidence_threshold=0.5, iou_threshold=0.45)
    assert len(results) == 2
    first, second = results
    assert first["class_id"] == 0 and first["class_name"] == "person"
    assert first["confidence"] == pytest.approx(0.9, abs=1e-6)
    # 模型坐标中心 (320,320) -> 原图 (320,240)，框 100x200 -> y: 140..340
    assert (first["x1"], first["y1"], first["x2"], first["y2"]) == pytest.approx((270.0, 140.0, 370.0, 340.0), abs=0.02)
    assert second["confidence"] == pytest.approx(0.6, abs=1e-6)
    assert (second["x1"], second["y1"], second["x2"], second["y2"]) == pytest.approx((80.0, 90.0, 120.0, 150.0), abs=0.02)

    # [1, N, 84] 布局结果一致
    transposed = raw.transpose(0, 2, 1)
    results_t = postprocess_person(transposed, meta, confidence_threshold=0.5)
    assert [d["confidence"] for d in results_t] == pytest.approx([0.9, 0.6], abs=1e-6)

    # 置信度阈值提高后无结果
    assert postprocess_person(raw, meta, confidence_threshold=0.95) == []
    # 阈值降低会纳入低分检测（但 #1 仍被 NMS 抑制）
    low = postprocess_person(raw, meta, confidence_threshold=0.1)
    assert [round(d["confidence"], 2) for d in low] == [0.9, 0.6, 0.2]


def test_iou_threshold_controls_suppression():
    meta = LetterboxMeta(640, 640, 640, 1.0, 1.0, 0, 0)
    raw = np.zeros((1, 84, 2), dtype=np.float32)
    # box A: 150..250, box B: 210..310 -> IoU = 4000 / (10000 + 10000 - 4000) = 0.25
    raw[0, 0:4, 0] = [200, 200, 100, 100]
    raw[0, 0:4, 1] = [260, 200, 100, 100]
    raw[0, 4, 0] = 0.9
    raw[0, 4, 1] = 0.8

    loose = postprocess_person(raw, meta, confidence_threshold=0.5, iou_threshold=0.45)
    assert len(loose) == 2
    strict = postprocess_person(raw, meta, confidence_threshold=0.5, iou_threshold=0.2)
    assert len(strict) == 1
    assert strict[0]["confidence"] == pytest.approx(0.9, abs=1e-6)

    keep = nms_xyxy(
        np.array([[0, 0, 10, 10], [2, 0, 12, 10], [20, 20, 30, 30]], dtype=np.float32),
        np.array([0.9, 0.8, 0.7], dtype=np.float32),
        0.4,
    )
    assert keep == [0, 2]


def test_postprocess_clips_to_image_and_drops_boxes_in_padding():
    meta = LetterboxMeta(640, 480, 640, 1.0, 1.0, 0, 80)
    raw = np.zeros((1, 84, 2), dtype=np.float32)
    # 上边界超出原图（模型 y 中心 50，高 100 -> 模型 0..100 -> 原图 -80..20 -> 裁剪 0..20）
    raw[0, 0:4, 0] = [630, 50, 100, 100]  # 右边界也超出
    raw[0, 4, 0] = 0.95
    # 完全落在 letterbox 上灰边内，裁剪后高度为 0，应丢弃
    raw[0, 0:4, 1] = [320, 10, 20, 4]
    raw[0, 4, 1] = 0.99
    out = postprocess_person(raw, meta, confidence_threshold=0.5)
    assert len(out) == 1
    box = out[0]
    assert box["x1"] == pytest.approx(580.0, abs=0.02)
    assert box["x2"] == pytest.approx(640.0, abs=0.02)
    assert box["y1"] == pytest.approx(0.0, abs=0.02)
    assert box["y2"] == pytest.approx(20.0, abs=0.02)
    assert 0 <= box["x1"] < box["x2"] <= 640
    assert 0 <= box["y1"] < box["y2"] <= 480


def test_postprocess_yolov5_objectness_layout():
    meta = LetterboxMeta(640, 640, 640, 1.0, 1.0, 0, 0)
    raw = np.zeros((1, 85, 2), dtype=np.float32)
    raw[0, 0:4, 0] = [100, 100, 40, 60]
    raw[0, 4, 0] = 0.9  # objectness
    raw[0, 5, 0] = 0.8  # person class score -> 0.72
    raw[0, 0:4, 1] = [300, 300, 40, 60]
    raw[0, 4, 1] = 0.1
    raw[0, 5, 1] = 0.99  # 0.099 低于阈值
    out = postprocess_person(raw, meta, confidence_threshold=0.5)
    assert len(out) == 1
    assert out[0]["confidence"] == pytest.approx(0.72, abs=1e-5)
    assert (out[0]["x1"], out[0]["y1"], out[0]["x2"], out[0]["y2"]) == pytest.approx((80, 70, 120, 130), abs=0.02)


def test_postprocess_rejects_unsupported_output_shapes():
    meta = LetterboxMeta(640, 640, 640, 1.0, 1.0, 0, 0)
    with pytest.raises(DetectorError):
        postprocess_person(np.zeros((1, 10, 10), dtype=np.float32), meta)
    with pytest.raises(DetectorError):
        postprocess_person(np.zeros((2, 84, 100), dtype=np.float32), meta)
    with pytest.raises(DetectorError):
        postprocess_person(np.zeros((100,), dtype=np.float32), meta)


def test_annotate_image_draws_boxes_and_resizes(tmp_path):
    image = Image.new("RGB", (640, 480), (255, 255, 255))
    dest = tmp_path / "annotated.jpg"
    detections = [
        {"class_id": 0, "class_name": "person", "confidence": 0.9123, "x1": 500, "y1": 300, "x2": 600, "y2": 400}
    ]
    annotate_image(image, detections, dest, max_width=320)
    assert dest.is_file() and dest.stat().st_size > 1000
    with Image.open(dest) as out:
        assert out.size == (320, 240)
        rgb = out.convert("RGB")
        # 原框 (500,300)-(600,400) 按 0.5 缩放后约在 (250,150)-(300,200)，边框应被绘制
        assert rgb.getpixel((250, 175)) != (255, 255, 255)
        # 远离检测框的左下角应保持白色（JPEG 轻微误差）
        px = rgb.getpixel((20, 220))
        assert all(channel > 240 for channel in px)
        assert dest.read_bytes()[:2] == b"\xff\xd8"


class _FakeInput:
    def __init__(self, name: str, shape: list):
        self.name = name
        self.shape = shape
        self.type = "tensor(float)"


class _FakeOutput:
    def __init__(self, name: str, shape: list):
        self.name = name
        self.shape = shape
        self.type = "tensor(float)"


class _FakeSession:
    def __init__(self, raw: np.ndarray, input_shape: list, output_shape: list | None = None):
        self.raw = raw
        self.input_shape = input_shape
        self.output_shape = output_shape or list(raw.shape)
        self.feeds: dict[str, np.ndarray] | None = None
        self.output_names: list[str] | None = None

    def get_inputs(self):
        return [_FakeInput("images", self.input_shape)]

    def get_outputs(self):
        return [_FakeOutput("output0", self.output_shape)]

    def run(self, output_names, feeds):
        self.output_names = list(output_names)
        self.feeds = dict(feeds)
        return [self.raw]


def _fixed_model_raw_person() -> np.ndarray:
    # 对 640x480 原图 letterbox 到 640（pad_y=80）：框中心 model (320,320) 对应原图 (320,240)
    raw = np.zeros((1, 84, 100), dtype=np.float32)
    raw[0, 0, 0] = 320.0
    raw[0, 1, 0] = 320.0
    raw[0, 2, 0] = 100.0
    raw[0, 3, 0] = 200.0
    raw[0, 4, 0] = 0.91
    return raw


def test_person_detector_fake_session_fixed_input():
    raw = _fixed_model_raw_person()
    session = _FakeSession(raw, [1, 3, 640, 640])
    detector = PersonDetector(session, model_path="fake.onnx", input_size=640)
    image = Image.new("RGB", (640, 480), (0, 0, 255))
    detections, elapsed = detector.detect(image, confidence_threshold=0.5, iou_threshold=0.45)
    assert len(detections) == 1
    assert detections[0]["confidence"] == pytest.approx(0.91, abs=1e-5)
    assert (detections[0]["x1"], detections[0]["y1"], detections[0]["x2"], detections[0]["y2"]) == pytest.approx(
        (270.0, 140.0, 370.0, 340.0), abs=0.02
    )
    assert elapsed >= 0
    assert session.output_names == ["output0"]
    assert session.feeds is not None and "images" in session.feeds
    tensor = session.feeds["images"]
    assert tensor.shape == (1, 3, 640, 640)
    assert tensor.dtype == np.float32

    # 固定输入模型不允许通过 analysis 请求改成 320
    with pytest.raises(DetectorError) as exc_info:
        PersonDetector(session, model_path="fake.onnx", input_size=320)
    assert "固定输入" in str(exc_info.value)


def test_person_detector_dynamic_input_320():
    raw = np.zeros((1, 84, 100), dtype=np.float32)
    # 320 输入、640x480 原图：new 320x240, pad_y=40, scale=0.5
    raw[0, 0, 0] = 160.0
    raw[0, 1, 0] = 160.0
    raw[0, 2, 0] = 50.0
    raw[0, 3, 0] = 100.0
    raw[0, 4, 0] = 0.88
    session = _FakeSession(raw, ["batch", 3, "height", "width"])
    detector = PersonDetector(session, model_path="fake.onnx", input_size=320)
    detections, _ = detector.detect(
        Image.new("RGB", (640, 480), (0, 0, 0)), confidence_threshold=0.5
    )
    assert len(detections) == 1
    assert session.feeds is not None
    assert session.feeds["images"].shape == (1, 3, 320, 320)
    d = detections[0]
    assert (d["x1"], d["y1"], d["x2"], d["y2"]) == pytest.approx((270.0, 140.0, 370.0, 340.0), abs=0.02)


def test_person_detector_reports_session_error():
    class BrokenSession(_FakeSession):
        def run(self, output_names, feeds):
            raise RuntimeError("boom")

    session = BrokenSession(_fixed_model_raw_person(), [1, 3, 640, 640])
    detector = PersonDetector(session, model_path="fake.onnx", input_size=640)
    with pytest.raises(DetectorError) as exc_info:
        detector.detect(Image.new("RGB", (64, 64)))
    assert "推理失败" in str(exc_info.value)
