"""Core data models for hybrid desktop, vision, and SAP GUI automation."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class ElementSource(str, Enum):
    """Origin subsystem that discovered a UI element."""

    SAP_GUI = "sap_gui"
    UIA = "uia"
    WIN32 = "win32"
    OMNIPARSER = "omniparser"
    FLORENCE2 = "florence2"
    YOLO = "yolo"
    OCR = "ocr"


SOURCE_PRIORITY: dict[ElementSource, int] = {
    ElementSource.SAP_GUI: 100,
    ElementSource.UIA: 90,
    ElementSource.WIN32: 80,
    ElementSource.OMNIPARSER: 60,
    ElementSource.FLORENCE2: 50,
    ElementSource.YOLO: 40,
    ElementSource.OCR: 30,
}


class Rect(BaseModel):
    """Axis-aligned screen rectangle in physical pixel coordinates."""

    left: int
    top: int
    right: int
    bottom: int

    @model_validator(mode="after")
    def _validate_bounds(self) -> "Rect":
        if self.right < self.left or self.bottom < self.top:
            raise ValueError(
                f"Invalid Rect bounds: ({self.left}, {self.top}, {self.right}, {self.bottom})"
            )
        return self

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.width // 2, self.top + self.height // 2)

    def iou(self, other: "Rect") -> float:
        """Compute Intersection-over-Union with another rectangle."""
        inter_left = max(self.left, other.left)
        inter_top = max(self.top, other.top)
        inter_right = min(self.right, other.right)
        inter_bottom = min(self.bottom, other.bottom)

        if inter_right <= inter_left or inter_bottom <= inter_top:
            return 0.0

        inter_area = (inter_right - inter_left) * (inter_bottom - inter_top)
        union_area = self.area + other.area - inter_area
        return inter_area / union_area if union_area > 0 else 0.0

    def contains_point(self, x: int, y: int) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def clamp(self, max_width: int, max_height: int) -> "Rect":
        return Rect(
            left=max(0, min(self.left, max_width)),
            top=max(0, min(self.top, max_height)),
            right=max(0, min(self.right, max_width)),
            bottom=max(0, min(self.bottom, max_height)),
        )

    @classmethod
    def from_normalized(
        cls,
        coords: tuple[float, float, float, float],
        image_width: int,
        image_height: int,
    ) -> "Rect":
        """Build a Rect from normalized [0..1] xyxy coordinates."""
        x1, y1, x2, y2 = coords
        return cls(
            left=int(round(x1 * image_width)),
            top=int(round(y1 * image_height)),
            right=int(round(x2 * image_width)),
            bottom=int(round(y2 * image_height)),
        )


class OCRBlock(BaseModel):
    """Single recognized text span returned by an OCR engine."""

    text: str
    rect: Rect
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    language: str = "en"


class UIElement(BaseModel):
    """Unified UI element discovered via UIA, SAP COM, OCR, or vision models."""

    element_id: str
    source: ElementSource
    role: str = "Control"
    label: str = ""
    text: str = ""
    rect: Rect
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    interactable: bool = True
    enabled: bool = True
    automation_id: str | None = None
    class_name: str | None = None
    sap_id: str | None = None
    som_index: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def searchable_text(self) -> str:
        parts = [self.label, self.text, self.automation_id or "", self.sap_id or ""]
        return " ".join(p.strip() for p in parts if p and p.strip())


class ScreenGraph(BaseModel):
    """Fused screen representation combining accessibility trees and vision detections."""

    width: int
    height: int
    window_title: str = ""
    elements: list[UIElement] = Field(default_factory=list)
    ocr_blocks: list[OCRBlock] = Field(default_factory=list)

    def find(
        self,
        *,
        query: str | None = None,
        role: str | None = None,
        source: ElementSource | None = None,
        sap_id: str | None = None,
        automation_id: str | None = None,
        min_confidence: float = 0.0,
    ) -> list[UIElement]:
        """Filter elements using exact IDs or case-insensitive substring matching."""
        q_lower = query.lower().strip() if query else None
        role_lower = role.lower().strip() if role else None
        matches: list[UIElement] = []

        for elem in self.elements:
            if elem.confidence < min_confidence:
                continue
            if source is not None and elem.source != source:
                continue
            if sap_id is not None and elem.sap_id != sap_id:
                continue
            if automation_id is not None and elem.automation_id != automation_id:
                continue
            if role_lower is not None and role_lower not in elem.role.lower():
                continue
            if q_lower is not None and q_lower not in elem.searchable_text().lower():
                continue
            matches.append(elem)

        matches.sort(
            key=lambda e: (SOURCE_PRIORITY.get(e.source, 0), e.confidence),
            reverse=True,
        )
        return matches


ActionType = Literal[
    "sap_tcode",
    "sap_set",
    "sap_press",
    "sap_read_grid",
    "sap_assert_status",
    "uia_click",
    "uia_type",
    "vision_click",
    "ocr_assert",
    "hotkey",
    "sleep",
]


class WorkflowStep(BaseModel):
    """Declarative step executed by WorkflowRunner."""

    name: str
    action: ActionType
    target: str | None = None
    value: str | None = None
    role: str | None = None
    window_title: str | None = None
    timeout_s: float = Field(default=5.0, gt=0.0)
    retries: int = Field(default=1, ge=0, le=5)
    fallback_to_vision: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class WorkflowSpec(BaseModel):
    """Top-level workflow specification loaded from YAML/JSON or Python."""

    name: str
    description: str = ""
    dry_run: bool = False
    save_som_artifacts: bool = False
    steps: list[WorkflowStep]


class StepResult(BaseModel):
    """Outcome record for a single workflow step."""

    step_name: str
    action: str
    success: bool
    strategy_used: str
    message: str = ""
    output: Any = None
    elapsed_ms: float = 0.0


class ExecutionReport(BaseModel):
    """Full execution trace for an automated desktop/SAP workflow."""

    workflow_name: str
    success: bool
    results: list[StepResult] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
