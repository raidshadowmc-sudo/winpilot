"""Hybrid ScreenGraph fusion and Set-of-Mark (SoM) overlay rendering."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from winpilot.models import (
    SOURCE_PRIORITY,
    ElementSource,
    OCRBlock,
    ScreenGraph,
    UIElement,
)

_SOURCE_COLORS: dict[ElementSource, tuple[int, int, int]] = {
    ElementSource.SAP_GUI: (14, 165, 233),
    ElementSource.UIA: (34, 197, 94),
    ElementSource.WIN32: (20, 184, 166),
    ElementSource.OMNIPARSER: (168, 85, 247),
    ElementSource.FLORENCE2: (249, 115, 22),
    ElementSource.YOLO: (234, 179, 8),
    ElementSource.OCR: (59, 130, 246),
}


class ScreenFusionEngine:
    """Combines deterministic UIA/SAP trees with Vision boxes and OCR blocks."""

    def __init__(self, *, dedupe_iou: float = 0.6, ocr_attach_iou: float = 0.25) -> None:
        self.dedupe_iou = dedupe_iou
        self.ocr_attach_iou = ocr_attach_iou

    def fuse(
        self,
        *,
        width: int,
        height: int,
        window_title: str = "",
        accessibility_elements: list[UIElement] | None = None,
        vision_elements: list[UIElement] | None = None,
        ocr_blocks: list[OCRBlock] | None = None,
    ) -> ScreenGraph:
        """Merge accessibility nodes, vision boxes, and OCR blocks into one ScreenGraph."""
        all_candidates = list(accessibility_elements or []) + list(vision_elements or [])
        ocr_list = list(ocr_blocks or [])

        # Prioritize deterministic trees (SAP/UIA) before visual detectors (OmniParser/Florence/YOLO)
        all_candidates.sort(
            key=lambda e: (SOURCE_PRIORITY.get(e.source, 0), e.confidence),
            reverse=True,
        )

        fused: list[UIElement] = []
        matched_ocr_indices: set[int] = set()

        for candidate in all_candidates:
            duplicate = next(
                (existing for existing in fused if existing.rect.iou(candidate.rect) >= self.dedupe_iou),
                None,
            )
            if duplicate is not None:
                # Enrich existing deterministic element if visual node had missing text
                if not duplicate.text and candidate.text:
                    duplicate.text = candidate.text
                if not duplicate.label and candidate.label:
                    duplicate.label = candidate.label
                continue

            elem = candidate.model_copy(deep=True)
            attached_words: list[str] = []
            for idx, block in enumerate(ocr_list):
                cx, cy = block.rect.center
                if elem.rect.contains_point(cx, cy) or elem.rect.iou(block.rect) >= self.ocr_attach_iou:
                    attached_words.append(block.text)
                    matched_ocr_indices.add(idx)

            if attached_words and not elem.text:
                elem.text = " ".join(attached_words)
            if not elem.label and elem.text:
                elem.label = elem.text

            fused.append(elem)

        # Promote standalone clickable-looking OCR lines not covered by UIA/Vision
        for idx, block in enumerate(ocr_list):
            if idx in matched_ocr_indices:
                continue
            fused.append(
                UIElement(
                    element_id=f"ocr_{idx}",
                    source=ElementSource.OCR,
                    role="Text",
                    label=block.text,
                    text=block.text,
                    rect=block.rect,
                    confidence=block.confidence,
                    interactable=True,
                )
            )

        for som_idx, elem in enumerate(fused, start=1):
            elem.som_index = som_idx

        return ScreenGraph(
            width=width,
            height=height,
            window_title=window_title,
            elements=fused,
            ocr_blocks=ocr_list,
        )


def render_som_overlay(image: Image.Image, graph: ScreenGraph) -> Image.Image:
    """Draw numbered Set-of-Mark (SoM) bounding boxes onto a screenshot copy."""
    base = image.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    font = ImageFont.load_default()

    for elem in graph.elements:
        color = _SOURCE_COLORS.get(elem.source, (255, 255, 255))
        r = elem.rect
        draw.rectangle(
            [r.left, r.top, r.right, r.bottom],
            outline=(*color, 235),
            fill=(*color, 34),
            width=2,
        )

    for elem in graph.elements:
        color = _SOURCE_COLORS.get(elem.source, (255, 255, 255))
        r = elem.rect
        tag = f"#{elem.som_index}" if elem.som_index is not None else elem.element_id
        tag_w = max(24, len(tag) * 7 + 8)
        tag_top = max(0, r.top - 15)
        draw.rectangle(
            [r.left, tag_top, min(base.width, r.left + tag_w), tag_top + 14],
            fill=(*color, 235),
        )
        draw.text((r.left + 4, tag_top + 2), tag, fill=(255, 255, 255, 255), font=font)

    return Image.alpha_composite(base, overlay).convert("RGB")
