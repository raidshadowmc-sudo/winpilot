"""Command-line interface for winpilot desktop/vision/SAP inspection and workflows."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
from PIL import Image

from winpilot.desktop.pyautogui_driver import PyAutoGUIDriver, enable_dpi_awareness
from winpilot.desktop.pywinauto_driver import WindowsUIADriver, list_top_windows
from winpilot.runner import WorkflowRunner, load_workflow_file
from winpilot.sap.scripting import SapScriptingSession, ScriptingDisabledError
from winpilot.vision.fusion import ScreenFusionEngine, render_som_overlay
from winpilot.vision.ocr import WindowsWinRTOCRBackend


@click.group()
def main() -> None:
    """winpilot: Hybrid Windows UIA, Vision Grounding (OCR/YOLO/Florence/OmniParser), and SAP GUI."""


@main.command()
def doctor() -> None:
    """Inspect available Windows UIA, PyAutoGUI, OCR, Vision, and SAP COM dependencies."""
    checks: dict[str, str] = {"platform": sys.platform, "dpi": enable_dpi_awareness()}
    for mod in ("pywinauto", "pyautogui", "pytesseract", "ultralytics", "transformers", "win32com.client"):
        try:
            __import__(mod)
            checks[mod] = "available"
        except Exception as exc:
            checks[mod] = f"missing ({type(exc).__name__})"

    if sys.platform == "win32":
        try:
            SapScriptingSession.attach()
            checks["sap_gui_com"] = "connected"
        except ScriptingDisabledError as exc:
            checks["sap_gui_com"] = f"not attached ({exc})"
        except Exception as exc:
            checks["sap_gui_com"] = f"unavailable ({exc})"
    click.echo(json.dumps(checks, indent=2))


@main.command()
def windows() -> None:
    """List visible top-level Win32 windows with bounds and PID."""
    items = [
        {
            "hwnd": w["hwnd"],
            "title": w["title"],
            "class_name": w["class_name"],
            "pid": w["pid"],
            "rect": w["rect"].model_dump(),
        }
        for w in list_top_windows()
    ]
    click.echo(json.dumps(items, indent=2, ensure_ascii=False))


@main.command("inspect-window")
@click.argument("title_pattern")
@click.option("--depth", default=4, show_default=True, help="Maximum UIA tree depth.")
def inspect_window(title_pattern: str, depth: int) -> None:
    """Dump Windows UI Automation tree elements for a matching window title regex."""
    driver = WindowsUIADriver(max_depth=depth)
    elements = driver.inspect_window(title_pattern, depth=depth)
    click.echo(json.dumps([e.model_dump() for e in elements], indent=2, ensure_ascii=False))


@main.command()
@click.argument("image_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--language", default="en-US", show_default=True)
def ocr(image_path: Path, language: str) -> None:
    """Run Windows WinRT OCR on a screenshot PNG/JPG and emit word bounding boxes."""
    img = Image.open(image_path)
    blocks = WindowsWinRTOCRBackend().recognize(img, language=language)
    click.echo(json.dumps([b.model_dump() for b in blocks], indent=2, ensure_ascii=False))


@main.command()
@click.argument("image_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", type=click.Path(dir_okay=False, path_type=Path), required=True)
@click.option("--window", default="", help="Optional window title regex to fuse UIA elements.")
def som(image_path: Path, out: Path, window: str) -> None:
    """Fuse OCR (+ optional UIA tree) onto an image and save a Set-of-Mark PNG overlay."""
    img = Image.open(image_path)
    accessibility = WindowsUIADriver().inspect_window(window) if window else []
    ocr_blocks = WindowsWinRTOCRBackend().recognize(img) if sys.platform == "win32" else []
    graph = ScreenFusionEngine().fuse(
        width=img.width,
        height=img.height,
        window_title=window,
        accessibility_elements=accessibility,
        ocr_blocks=ocr_blocks,
    )
    rendered = render_som_overlay(img, graph)
    out.parent.mkdir(parents=True, exist_ok=True)
    rendered.save(out)
    click.echo(f"Saved SoM overlay with {len(graph.elements)} grounded elements to {out}")


@main.command()
@click.argument("workflow_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--dry-run", is_flag=True, help="Record PyAutoGUI actions without moving the mouse.")
def run(workflow_path: Path, dry_run: bool) -> None:
    """Run a YAML or JSON hybrid automation workflow."""
    spec = load_workflow_file(workflow_path)
    if dry_run:
        spec.dry_run = True
    runner = WorkflowRunner(input_driver=PyAutoGUIDriver(dry_run=spec.dry_run))
    report = runner.run(spec)
    click.echo(report.model_dump_json(indent=2))
    if not report.success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
