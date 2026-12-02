"""Visual UI grounding adapters for YOLO, Florence-2, and Microsoft OmniParser."""

from __future__ import annotations

import base64
import io
import json
import re
import urllib.request
from typing import Any

from PIL import Image

from winpilot.models import ElementSource, Rect, UIElement

_FLORENCE_LOC_PATTERN = re.compile(
    r"([^<]+?)<loc_(\d+)><loc_(\d+)><loc_(\d+)><loc_(\d+)>"
)


def decode_florence_location_tokens(
    raw_text: str,
    image_width: int,
    image_height: int,
    *,
    source: ElementSource = ElementSource.FLORENCE2,
    default_role: str = "VisualElement",
) -> list[UIElement]:
    """Decode Florence-2 `<loc_x1><loc_y1><loc_x2><loc_y2>` quantized (0..999) predictions."""
    elements: list[UIElement] = []
    for idx, match in enumerate(_FLORENCE_LOC_PATTERN.finditer(raw_text)):
        label = match.group(1).strip()
        # Strip leftover task delimiters or stray tags
        label = re.sub(r"<[^>]+>", "", label).strip()
        x1 = int(match.group(2)) / 999.0
        y1 = int(match.group(3)) / 999.0
        x2 = int(match.group(4)) / 999.0
        y2 = int(match.group(5)) / 999.0
        rect = Rect.from_normalized(
            (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)),
            image_width,
            image_height,
        ).clamp(image_width, image_height)
        if rect.width <= 1 or rect.height <= 1:
            continue
        elements.append(
            UIElement(
                element_id=f"florence_{idx}",
                source=source,
                role=default_role,
                label=label or f"region_{idx}",
                text=label,
                rect=rect,
                confidence=0.9,
                interactable=True,
            )
        )
    return elements


def apply_nms(elements: list[UIElement], iou_threshold: float = 0.55) -> list[UIElement]:
    """Suppress duplicate overlapping bounding boxes via Non-Maximum Suppression."""
    ordered = sorted(elements, key=lambda e: e.confidence, reverse=True)
    kept: list[UIElement] = []
    for candidate in ordered:
        if any(candidate.rect.iou(existing.rect) >= iou_threshold for existing in kept):
            continue
        kept.append(candidate)
    return kept


class OmniParserAdapter:
    """Adapter for Microsoft OmniParser v1/v2 REST endpoints and JSON detection outputs."""

    def __init__(self, endpoint_url: str | None = None, *, timeout_s: float = 30.0) -> None:
        self.endpoint_url = endpoint_url.rstrip("/") if endpoint_url else None
        self.timeout_s = timeout_s

    def parse_response(
        self,
        payload: dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> list[UIElement]:
        """Convert OmniParser `parsed_content_list` payload into UIElement models."""
        items = payload.get("parsed_content_list") or payload.get("elements") or []
        elements: list[UIElement] = []
        for idx, item in enumerate(items):
            bbox = item.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x1, y1, x2, y2 = (float(v) for v in bbox)
            is_normalized = max(x1, y1, x2, y2) <= 1.05
            rect = (
                Rect.from_normalized((x1, y1, x2, y2), image_width, image_height)
                if is_normalized
                else Rect(left=int(x1), top=int(y1), right=int(x2), bottom=int(y2))
            ).clamp(image_width, image_height)
            content = str(item.get("content", item.get("label", ""))).strip()
            elem_type = str(item.get("type", "icon")).capitalize()
            elements.append(
                UIElement(
                    element_id=f"omni_{idx}",
                    source=ElementSource.OMNIPARSER,
                    role=elem_type,
                    label=content,
                    text=content,
                    rect=rect,
                    confidence=float(item.get("confidence", 0.92)),
                    interactable=bool(item.get("interactivity", True)),
                    metadata={k: v for k, v in item.items() if k not in {"bbox", "content"}},
                )
            )
        return elements

    def detect(self, image: Image.Image) -> list[UIElement]:
        """Send screenshot to an OmniParser HTTP server and return parsed UIElements."""
        if not self.endpoint_url:
            raise RuntimeError("OmniParser endpoint_url is not configured.")
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        req_body = json.dumps({"base64_image": b64}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.endpoint_url}/parse/",
            data=req_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return self.parse_response(payload, image.width, image.height)


class Florence2Adapter:
    """Microsoft Florence-2 visual grounding & OCR-with-region adapter."""

    SUPPORTED_TASKS = ("<OD>", "<OCR_WITH_REGION>", "<CAPTION_TO_PHRASE_GROUNDING>")

    def __init__(self, model_id: str = "microsoft/Florence-2-base", *, device: str = "cpu") -> None:
        self.model_id = model_id
        self.device = device
        self._model: Any = None
        self._processor: Any = None

    def build_prompt(self, task: str = "<OD>", phrase: str | None = None) -> str:
        if task not in self.SUPPORTED_TASKS:
            raise ValueError(f"Unsupported Florence-2 task {task!r}. Expected one of {self.SUPPORTED_TASKS}.")
        if task == "<CAPTION_TO_PHRASE_GROUNDING>" and phrase:
            return f"{task}{phrase}"
        return task

    def _lazy_load(self) -> tuple[Any, Any]:
        if self._model is not None and self._processor is not None:
            return self._model, self._processor
        try:
            from transformers import AutoModelForCausalLM, AutoProcessor  # type: ignore[import-untyped]
        except Exception as exc:  # pragma: no cover - optional heavy runtime
            raise RuntimeError(
                "transformers is required for local Florence-2 inference. Install `winpilot[vision]`."
            ) from exc

        self._processor = AutoProcessor.from_pretrained(self.model_id, trust_remote_code=True)
        self._model = AutoModelForCausalLM.from_pretrained(self.model_id, trust_remote_code=True).to(
            self.device
        )
        return self._model, self._processor

    def detect(
        self,
        image: Image.Image,
        *,
        task: str = "<OD>",
        phrase: str | None = None,
        max_new_tokens: int = 512,
    ) -> list[UIElement]:
        """Run Florence-2 locally on an image and decode bounding boxes."""
        prompt = self.build_prompt(task=task, phrase=phrase)
        model, processor = self._lazy_load()
        inputs = processor(text=prompt, images=image.convert("RGB"), return_tensors="pt").to(self.device)
        generated_ids = model.generate(
            input_ids=inputs["input_ids"],
            pixel_values=inputs["pixel_values"],
            max_new_tokens=max_new_tokens,
            do_sample=False,
        )
        decoded = processor.batch_decode(generated_ids, skip_special_tokens=False)[0]
        return decode_florence_location_tokens(decoded, image.width, image.height)


class YOLODetectorAdapter:
    """YOLO UI icon & widget detector adapter using ultralytics .pt / .onnx weights."""

    def __init__(
        self,
        weights_path: str | None = None,
        *,
        conf_threshold: float = 0.25,
        iou_threshold: float = 0.55,
    ) -> None:
        self.weights_path = weights_path
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self._model: Any = None

    def _lazy_load(self) -> Any:
        if self._model is not None:
            return self._model
        if not self.weights_path:
            raise RuntimeError("YOLO weights_path is not configured.")
        try:
            from ultralytics import YOLO  # type: ignore[import-untyped]
        except Exception as exc:  # pragma: no cover - optional heavy runtime
            raise RuntimeError("ultralytics is required for YOLO inference. Install `winpilot[vision]`.") from exc
        self._model = YOLO(self.weights_path)
        return self._model

    def parse_detections(
        self,
        detections: list[dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> list[UIElement]:
        """Convert raw YOLO detection dicts (`xyxy`, `conf`, `cls_name`) to deduplicated UIElements."""
        elements: list[UIElement] = []
        for idx, det in enumerate(detections):
            conf = float(det.get("conf", 0.0))
            if conf < self.conf_threshold:
                continue
            x1, y1, x2, y2 = (int(round(v)) for v in det["xyxy"])
            rect = Rect(left=x1, top=y1, right=x2, bottom=y2).clamp(image_width, image_height)
            cls_name = str(det.get("cls_name", "widget"))
            elements.append(
                UIElement(
                    element_id=f"yolo_{idx}",
                    source=ElementSource.YOLO,
                    role=cls_name,
                    label=cls_name,
                    rect=rect,
                    confidence=min(1.0, max(0.0, conf)),
                    interactable=True,
                )
            )
        return apply_nms(elements, iou_threshold=self.iou_threshold)

    def detect(self, image: Image.Image) -> list[UIElement]:
        """Run YOLO inference against a PIL Image."""
        model = self._lazy_load()
        results = model.predict(image, conf=self.conf_threshold, iou=self.iou_threshold, verbose=False)
        raw: list[dict[str, Any]] = []
        for res in results:
            names = getattr(res, "names", {}) or {}
            boxes = getattr(res, "boxes", None)
            if boxes is None:
                continue
            for box in boxes:
                xyxy = box.xyxy[0].tolist()
                conf = float(box.conf[0].item())
                cls_id = int(box.cls[0].item())
                raw.append({"xyxy": xyxy, "conf": conf, "cls_name": names.get(cls_id, str(cls_id))})
        return self.parse_detections(raw, image.width, image.height)
