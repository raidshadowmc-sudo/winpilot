"""winpilot: Hybrid Windows UIA, Vision Grounding, and SAP GUI Automation."""

from winpilot.models import (
    ElementSource,
    ExecutionReport,
    OCRBlock,
    Rect,
    ScreenGraph,
    StepResult,
    UIElement,
    WorkflowSpec,
    WorkflowStep,
)
from winpilot.runner import WorkflowRunner

__version__ = "0.1.0"

__all__ = [
    "ElementSource",
    "ExecutionReport",
    "OCRBlock",
    "Rect",
    "ScreenGraph",
    "StepResult",
    "UIElement",
    "WorkflowRunner",
    "WorkflowSpec",
    "WorkflowStep",
    "__version__",
]
