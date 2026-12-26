"""本地人形检测：YOLO11n COCO ONNX 的 CPU 推理、letterbox 预处理与 NMS 后处理。"""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .config import ALLOWED_MODEL_INPUT_SIZES, Settings

MODEL_DISPLAY_NAME = "YOLO11n ONNX (COCO, person)"


class ModelError(RuntimeError):
    """模型下载/加载/推理错误。"""


class DetectorError(ModelError):
    pass


@dataclass(frozen=True)
class LetterboxMeta:
    orig_width: int
    orig_height: int
    input_size: int
    scale_x: float
    scale_y: float
    pad_x: int
    pad_y: int


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def display_model_path(settings: Settings) -> str:
    try:
        return settings.model_path.resolve().relative_to(settings.project_root.resolve()).as_posix()
    except ValueError:
        return str(settings.model_path)


def model_status(settings: Settings, *, verify: bool = False) -> dict[str, Any]:
    path = settings.model_path
    exists = path.is_file() and path.stat().st_size > 0
    status: dict[str, Any] = {
        "name": MODEL_DISPLAY_NAME,
        "path": display_model_path(settings),
        "exists": exists,
        "size_bytes": path.stat().st_size if exists else 0,
        "url": settings.model_url,
        "sha256_expected": settings.model_sha256 or None,
        "auto_download": settings.auto_download_model,
        "input_size": settings.model_input_size,
    }
    if exists and verify:
        actual = file_sha256(path)
        status["sha256_actual"] = actual
        status["sha256_ok"] = not settings.model_sha256 or actual == settings.model_sha256
    return status


def download_model(
    settings: Settings,
    *,
    force: bool = False,
    progress: Callable[[int, int], None] | None = None,
    http_client: Any = None,
) -> Path:
    """下载官方 YOLO11n ONNX 到本地缓存，校验大小与 SHA-256。"""
    import httpx

    target = settings.model_path
    expected = settings.model_sha256.strip().lower()

    if target.is_file() and target.stat().st_size > 0 and not force:
        if expected:
            actual = file_sha256(target)
            if actual != expected:
                raise ModelError(
                    f"本地模型校验失败（SHA-256 不匹配）：{display_model_path(settings)}。"
                    "请删除该文件后重新运行 python scripts/download_model.py --force，"
                    "或将 MODEL_SHA256 设为对应模型的哈希留空以跳过校验"
                )
        return target

    if not settings.model_url:
        raise ModelError("未配置 MODEL_URL，无法自动下载模型")

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".part")
    if temp.exists():
        temp.unlink()

    client = http_client or httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(connect=20.0, read=180.0, write=30.0, pool=20.0),
        trust_env=True,
    )
    owns_client = http_client is None
    try:
        digest = hashlib.sha256()
        downloaded = 0
        with client.stream("GET", settings.model_url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            with open(temp, "wb") as handle:
                for chunk in response.iter_bytes(1024 * 1024):
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > 300 * 1024 * 1024:
                        raise ModelError("模型文件异常（超过 300MB），已中止下载")
                    handle.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(downloaded, total)
        if downloaded < 64 * 1024:
            raise ModelError("下载的模型文件过小，可能不是有效的 ONNX 模型")
        actual = digest.hexdigest()
        if expected and actual != expected:
            raise ModelError(
                f"模型 SHA-256 校验失败：期望 {expected[:12]}…，实际 {actual[:12]}…"
            )
        os.replace(temp, target)
        return target
    except ModelError:
        if temp.exists():
            temp.unlink()
        raise
    except Exception as exc:
        if temp.exists():
            temp.unlink()
        reason = type(exc).__name__
        if isinstance(exc, httpx.HTTPStatusError):
            reason = f"HTTP {exc.response.status_code}"
        raise ModelError(
            f"下载人形检测模型失败（{reason}）。请检查网络/代理后重试，"
            "或运行 python scripts/download_model.py 手动下载"
        ) from exc
    finally:
        if owns_client:
            client.close()


def letterbox_image(
    image: Image.Image, input_size: int
) -> tuple[np.ndarray, LetterboxMeta]:
    """RGB 图像等比缩放 + 灰边填充（114）到 input_size×input_size，返回 NCHW float32。"""
    if input_size <= 0:
        raise ValueError("input_size 必须大于 0")
    rgb = image.convert("RGB")
    orig_w, orig_h = rgb.size
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError("图像尺寸无效")
    scale = min(input_size / orig_w, input_size / orig_h)
    new_w = max(1, int(round(orig_w * scale)))
    new_h = max(1, int(round(orig_h * scale)))
    resized = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = np.full((input_size, input_size, 3), 114, dtype=np.uint8)
    pad_x = (input_size - new_w) // 2
    pad_y = (input_size - new_h) // 2
    canvas[pad_y : pad_y + new_h, pad_x : pad_x + new_w] = np.asarray(
        resized, dtype=np.uint8
    )
    tensor = np.ascontiguousarray(
        canvas.transpose(2, 0, 1).astype(np.float32) / 255.0
    )[None, ...]
    meta = LetterboxMeta(
        orig_width=orig_w,
        orig_height=orig_h,
        input_size=input_size,
        scale_x=new_w / orig_w,
        scale_y=new_h / orig_h,
        pad_x=pad_x,
        pad_y=pad_y,
    )
    return tensor, meta


def nms_xyxy(
    boxes: np.ndarray, scores: np.ndarray, iou_threshold: float
) -> list[int]:
    """纯 NumPy 贪心 NMS，返回按置信度降序的保留下标。"""
    if len(boxes) == 0:
        return []
    order = list(np.argsort(-scores, kind="stable"))
    keep: list[int] = []
    while order:
        current = order.pop(0)
        keep.append(int(current))
        if not order:
            break
        cx1, cy1, cx2, cy2 = boxes[current]
        rest = boxes[order]
        ix1 = np.maximum(cx1, rest[:, 0])
        iy1 = np.maximum(cy1, rest[:, 1])
        ix2 = np.minimum(cx2, rest[:, 2])
        iy2 = np.minimum(cy2, rest[:, 3])
        inter_w = np.maximum(0.0, ix2 - ix1)
        inter_h = np.maximum(0.0, iy2 - iy1)
        inter = inter_w * inter_h
        area_current = max(0.0, float(cx2 - cx1)) * max(0.0, float(cy2 - cy1))
        area_rest = np.maximum(0.0, rest[:, 2] - rest[:, 0]) * np.maximum(
            0.0, rest[:, 3] - rest[:, 1]
        )
        union = area_current + area_rest - inter
        iou = np.where(union > 0, inter / np.maximum(union, 1e-9), 0.0)
        order = [idx for idx, value in zip(order, iou) if value <= iou_threshold]
    return keep


def postprocess_person(
    raw_output: np.ndarray | list[Any],
    meta: LetterboxMeta,
    *,
    confidence_threshold: float = 0.35,
    iou_threshold: float = 0.45,
    max_detections: int = 100,
) -> list[dict[str, Any]]:
    """把 YOLO 原始输出解码为 person(COCO class 0) 检测框并映射回原图坐标。

    支持 Ultralytics YOLOv8/YOLO11 输出 [1, 84, N] 或 [1, N, 84]，
    以及带 objectness 的 YOLOv5 风格 [1, 85, N] / [1, N, 85]。
    """
    arr = np.asarray(raw_output, dtype=np.float32)
    if arr.ndim == 3:
        if arr.shape[0] != 1:
            raise DetectorError("模型输出 batch 大小不为 1，无法处理")
        arr = arr[0]
    if arr.ndim != 2:
        raise DetectorError(f"不支持的模型输出形状：{tuple(arr.shape)}")

    rows, cols = int(arr.shape[0]), int(arr.shape[1])
    # 兼容 [84/85, N]（Ultralytics 导出常见）与 [N, 84/85] 两种布局。
    # 当 N 很小时（如单元测试的合成输出）不能依赖 N > 84 的判断。
    if rows in (84, 85) and cols not in (84, 85):
        arr = arr.T
    elif cols in (84, 85):
        pass
    elif rows in (84, 85):
        arr = arr.T
    else:
        raise DetectorError(
            f"不支持的模型输出形状：{tuple(arr.shape)}（期望 84 或 85 个通道）"
        )
    channels = int(arr.shape[1])
    if channels not in (84, 85):
        raise DetectorError(
            f"不支持的模型输出形状：{tuple(arr.shape)}（期望 84 或 85 个通道）"
        )

    if channels == 84:
        person_scores = arr[:, 4]
    else:  # 85: 4 bbox + objectness + 80 class scores
        person_scores = arr[:, 4] * arr[:, 5]

    mask = person_scores >= float(confidence_threshold)
    if not np.any(mask):
        return []
    selected = np.flatnonzero(mask)
    candidates = arr[selected]
    scores = person_scores[selected]

    cx = candidates[:, 0]
    cy = candidates[:, 1]
    width = candidates[:, 2]
    height = candidates[:, 3]
    boxes_input = np.stack(
        [cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0],
        axis=1,
    )

    boxes = np.empty_like(boxes_input)
    boxes[:, 0] = (boxes_input[:, 0] - meta.pad_x) / meta.scale_x
    boxes[:, 1] = (boxes_input[:, 1] - meta.pad_y) / meta.scale_y
    boxes[:, 2] = (boxes_input[:, 2] - meta.pad_x) / meta.scale_x
    boxes[:, 3] = (boxes_input[:, 3] - meta.pad_y) / meta.scale_y
    boxes[:, 0] = np.clip(boxes[:, 0], 0.0, meta.orig_width)
    boxes[:, 1] = np.clip(boxes[:, 1], 0.0, meta.orig_height)
    boxes[:, 2] = np.clip(boxes[:, 2], 0.0, meta.orig_width)
    boxes[:, 3] = np.clip(boxes[:, 3], 0.0, meta.orig_height)

    valid = (boxes[:, 2] - boxes[:, 0] >= 1.0) & (boxes[:, 3] - boxes[:, 1] >= 1.0)
    if not np.all(valid):
        boxes = boxes[valid]
        scores = scores[valid]
    if len(boxes) == 0:
        return []

    keep = nms_xyxy(boxes, scores, float(iou_threshold))[: max(1, int(max_detections))]
    detections: list[dict[str, Any]] = []
    for idx in keep:
        x1, y1, x2, y2 = (round(float(v), 2) for v in boxes[idx])
        if x2 <= x1 or y2 <= y1:
            continue
        detections.append(
            {
                "class_id": 0,
                "class_name": "person",
                "confidence": round(float(scores[idx]), 4),
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
            }
        )
    detections.sort(key=lambda d: d["confidence"], reverse=True)
    return detections


def _load_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def annotate_image(
    image: Image.Image,
    detections: list[dict[str, Any]],
    dest_path: str | Path,
    *,
    label_prefix: str = "person",
    max_width: int = 1280,
) -> Path:
    """绘制检测框与置信度标注图（JPEG），用于结果页展示。"""
    rgb = image.convert("RGB")
    width, height = rgb.size
    scale = 1.0
    if width > max_width:
        scale = max_width / width
        rgb = rgb.resize(
            (max_width, max(1, int(round(height * scale)))), Image.Resampling.LANCZOS
        )
        width, height = rgb.size
    draw = ImageDraw.Draw(rgb)
    line_width = max(2, width // 320)
    font_size = max(12, min(24, width // 40))
    font = _load_font(font_size)
    for det in detections:
        x1, y1, x2, y2 = (
            int(round(float(det[k]) * scale)) for k in ("x1", "y1", "x2", "y2")
        )
        x1 = max(0, min(width - 1, x1))
        y1 = max(0, min(height - 1, y1))
        x2 = max(0, min(width - 1, x2))
        y2 = max(0, min(height - 1, y2))
        color = (255, 64, 64)
        draw.rectangle([x1, y1, x2, y2], outline=color, width=line_width)
        label = f"{label_prefix} {float(det.get('confidence', 0.0)):.2f}"
        bbox = draw.textbbox((0, 0), label, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        pad = 3
        label_x = x1
        label_y = y1 - text_h - pad * 2
        if label_y < 0:
            label_y = min(height - text_h - pad * 2, y1 + 1)
        label_x = max(0, min(width - text_w - pad * 2, label_x))
        draw.rectangle(
            [label_x, label_y, label_x + text_w + pad * 2, label_y + text_h + pad * 2],
            fill=color,
        )
        draw.text(
            (label_x + pad, label_y + pad - bbox[1]),
            label,
            fill=(255, 255, 255),
            font=font,
        )
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    rgb.save(dest, format="JPEG", quality=85)
    return dest


class PersonDetector:
    """ONNX Runtime CPU 人形检测器。"""

    def __init__(
        self,
        session: Any,
        *,
        model_path: str | Path,
        confidence_threshold: float = 0.35,
        iou_threshold: float = 0.45,
        input_size: int = 640,
        model_name: str = MODEL_DISPLAY_NAME,
    ):
        self.model_path = Path(model_path)
        self.model_name = model_name
        self._confidence = float(confidence_threshold)
        self._iou = float(iou_threshold)
        inputs = session.get_inputs()
        outputs = session.get_outputs()
        if not inputs or not outputs:
            raise DetectorError("ONNX 模型缺少输入或输出节点")
        input_meta = inputs[0]
        self._input_name = input_meta.name
        self._output_name = outputs[0].name
        shape = list(input_meta.shape or [])
        fixed_size: int | None = None
        if len(shape) == 4:
            h, w = shape[2], shape[3]
            if isinstance(h, int) and isinstance(w, int) and h > 0 and w > 0:
                if h != w:
                    raise DetectorError(f"当前仅支持方形输入的 YOLO 模型，模型输入为 {h}x{w}")
                fixed_size = int(h)
        if fixed_size is not None and int(input_size) != fixed_size:
            raise DetectorError(
                f"当前 ONNX 模型固定输入为 {fixed_size}x{fixed_size}，"
                f"不支持 input_size={input_size}；请使用默认值 {fixed_size}"
            )
        self.input_size = int(fixed_size or input_size)
        if self.input_size % 32 != 0:
            raise DetectorError(f"模型输入尺寸必须为 32 的倍数，当前为 {self.input_size}")
        self._session = session

    @classmethod
    def from_file(
        cls,
        model_path: str | Path,
        *,
        input_size: int = 640,
        confidence_threshold: float = 0.35,
        iou_threshold: float = 0.45,
        intra_op_threads: int = 4,
    ) -> "PersonDetector":
        path = Path(model_path)
        if not path.is_file() or path.stat().st_size <= 0:
            raise DetectorError(f"模型文件不存在或为空：{path.name}")
        try:
            import onnxruntime as ort
        except Exception as exc:  # pragma: no cover - 依赖缺失时的可读错误
            raise DetectorError(
                "缺少 onnxruntime，未安装 CPU 推理依赖，请执行 pip install -r requirements.txt"
            ) from exc
        options = ort.SessionOptions()
        if intra_op_threads > 0:
            options.intra_op_num_threads = int(intra_op_threads)
            options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.log_severity_level = 3
        try:
            session = ort.InferenceSession(
                str(path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            raise DetectorError(
                f"加载 ONNX 模型失败：{path.name}（{type(exc).__name__}）。"
                "请重新运行 python scripts/download_model.py --force 下载模型"
            ) from exc
        return cls(
            session,
            model_path=path,
            input_size=input_size,
            confidence_threshold=confidence_threshold,
            iou_threshold=iou_threshold,
        )

    def detect(
        self,
        image: Image.Image,
        *,
        confidence_threshold: float | None = None,
        iou_threshold: float | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        """对单帧图像做 CPU 推理，返回 (person 检测列表, 推理耗时毫秒)。"""
        import time

        tensor, meta = letterbox_image(image, self.input_size)
        start = time.perf_counter()
        try:
            outputs = self._session.run([self._output_name], {self._input_name: tensor})
        except Exception as exc:
            raise DetectorError(f"人形检测推理失败：{type(exc).__name__}") from exc
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if not outputs:
            raise DetectorError("人形检测模型没有返回输出")
        detections = postprocess_person(
            outputs[0],
            meta,
            confidence_threshold=(
                self._confidence
                if confidence_threshold is None
                else float(confidence_threshold)
            ),
            iou_threshold=(
                self._iou if iou_threshold is None else float(iou_threshold)
            ),
        )
        return detections, round(elapsed_ms, 2)


class DetectorManager:
    """按需下载/校验/加载并缓存 CPU ONNX 检测器（线程安全）。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._detectors: dict[tuple[str, int, int], PersonDetector] = {}
        self._verified_paths: set[str] = set()

    def _ensure_model_file(self) -> Path:
        path = self.settings.model_path
        if not path.is_file() or path.stat().st_size <= 0:
            if self.settings.auto_download_model:
                download_model(self.settings)
            else:
                raise ModelError(
                    f"未找到人形检测模型：{display_model_path(self.settings)}。"
                    "请运行 python scripts/download_model.py，或设置 AUTO_DOWNLOAD_MODEL=true"
                )
        key = str(path.resolve())
        if key not in self._verified_paths:
            expected = self.settings.model_sha256.strip().lower()
            if expected:
                actual = file_sha256(path)
                if actual != expected:
                    raise ModelError(
                        "本地模型 SHA-256 校验失败，请删除后重新运行 "
                        "python scripts/download_model.py --force"
                    )
            self._verified_paths.add(key)
        return path

    def get_detector(self, *, input_size: int | None = None) -> PersonDetector:
        """按模型输入尺寸获取缓存的检测器；阈值在 detect() 调用时传入。"""
        requested_size = (
            self.settings.model_input_size if input_size is None else int(input_size)
        )
        if requested_size not in ALLOWED_MODEL_INPUT_SIZES:
            raise DetectorError(
                "input_size 仅支持 " + " / ".join(map(str, sorted(ALLOWED_MODEL_INPUT_SIZES)))
            )
        with self._lock:
            model_path = self._ensure_model_file()
            key = (
                str(model_path.resolve()),
                requested_size,
                int(self.settings.ort_intra_op_threads),
            )
            detector = self._detectors.get(key)
            if detector is None:
                detector = PersonDetector.from_file(
                    model_path,
                    input_size=requested_size,
                    confidence_threshold=self.settings.confidence_threshold,
                    iou_threshold=self.settings.iou_threshold,
                    intra_op_threads=self.settings.ort_intra_op_threads,
                )
                self._detectors[key] = detector
            return detector
