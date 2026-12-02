"""Hybrid workflow runner orchestrating SAP GUI, Windows UIA, Vision Grounding, and PyAutoGUI."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from PIL import Image

from winpilot.desktop.pyautogui_driver import PyAutoGUIDriver
from winpilot.desktop.pywinauto_driver import MockUIADriver, WindowsUIADriver
from winpilot.models import (
    ExecutionReport,
    OCRBlock,
    ScreenGraph,
    StepResult,
    UIElement,
    WorkflowSpec,
    WorkflowStep,
)
from winpilot.sap.scripting import SapAutomationError, SapScriptingSession
from winpilot.vision.fusion import ScreenFusionEngine, render_som_overlay
from winpilot.vision.ocr import OCRBackend


class WorkflowRunner:
    """Executes declarative desktop and SAP workflows with automatic Vision/UIA fallback."""

    def __init__(
        self,
        *,
        input_driver: PyAutoGUIDriver | None = None,
        uia_driver: WindowsUIADriver | MockUIADriver | None = None,
        sap_session: SapScriptingSession | None = None,
        ocr_backend: OCRBackend | None = None,
        fusion_engine: ScreenFusionEngine | None = None,
        vision_elements_provider: list[UIElement] | None = None,
        screenshot_override: Image.Image | None = None,
        artifact_dir: str | Path = "artifacts",
    ) -> None:
        self.input_driver = input_driver or PyAutoGUIDriver(dry_run=True)
        self.uia_driver = uia_driver or WindowsUIADriver()
        self.sap_session = sap_session
        self.ocr_backend = ocr_backend
        self.fusion = fusion_engine or ScreenFusionEngine()
        self.vision_elements_provider = vision_elements_provider or []
        self.screenshot_override = screenshot_override
        self.artifact_dir = Path(artifact_dir)

    def _capture_image(self) -> Image.Image:
        if self.screenshot_override is not None:
            return self.screenshot_override.copy()
        return self.input_driver.capture()

    def build_screen_graph(self, window_title: str = "") -> ScreenGraph:
        """Build a unified ScreenGraph from SAP GUI + Windows UIA + Vision + OCR."""
        image = self._capture_image()
        accessibility_elements: list[UIElement] = []

        if self.sap_session is not None:
            try:
                accessibility_elements.extend(self.sap_session.snapshot_tree())
            except Exception:
                pass

        if window_title:
            try:
                accessibility_elements.extend(self.uia_driver.inspect_window(window_title))
            except Exception:
                pass

        ocr_blocks: list[OCRBlock] = []
        if self.ocr_backend is not None:
            try:
                ocr_blocks = self.ocr_backend.recognize(image)
            except Exception:
                ocr_blocks = []

        return self.fusion.fuse(
            width=image.width,
            height=image.height,
            window_title=window_title,
            accessibility_elements=accessibility_elements,
            vision_elements=list(self.vision_elements_provider),
            ocr_blocks=ocr_blocks,
        )

    def run(self, spec: WorkflowSpec) -> ExecutionReport:
        """Run all steps in `spec` sequentially with retries and SoM artifact logging."""
        results: list[StepResult] = []
        artifacts: list[str] = []
        all_ok = True

        for idx, step in enumerate(spec.steps, start=1):
            t0 = time.perf_counter()
            step_result: StepResult | None = None
            attempts = step.retries + 1

            for attempt in range(attempts):
                try:
                    step_result = self._execute_step(step)
                    break
                except Exception as exc:
                    if attempt == attempts - 1:
                        step_result = StepResult(
                            step_name=step.name,
                            action=step.action,
                            success=False,
                            strategy_used="failed",
                            message=str(exc),
                            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        )
                    else:
                        time.sleep(0.05)

            assert step_result is not None
            step_result.elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            results.append(step_result)

            if spec.save_som_artifacts:
                self.artifact_dir.mkdir(parents=True, exist_ok=True)
                graph = self.build_screen_graph(step.window_title or "")
                overlay = render_som_overlay(self._capture_image(), graph)
                out_path = self.artifact_dir / f"step_{idx:02d}_{step.action}_som.png"
                overlay.save(out_path)
                artifacts.append(str(out_path))

            if not step_result.success:
                all_ok = False
                break

        return ExecutionReport(
            workflow_name=spec.name,
            success=all_ok,
            results=results,
            artifacts=artifacts,
        )

    def _execute_step(self, step: WorkflowStep) -> StepResult:
        action = step.action

        if action == "sap_tcode":
            if self.sap_session is None:
                raise SapAutomationError("sap_session is not configured.")
            if not step.target:
                raise ValueError("sap_tcode requires `target` transaction code.")
            self.sap_session.start_transaction(step.target)
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="sap_com",
                message=f"Opened SAP transaction {step.target}",
            )

        if action == "sap_set":
            return self._handle_sap_set(step)

        if action == "sap_press":
            return self._handle_sap_press(step)

        if action == "sap_read_grid":
            if self.sap_session is None or not step.target:
                raise SapAutomationError("sap_read_grid requires active sap_session and target ID.")
            rows = self.sap_session.read_alv_grid(
                step.target, max_rows=int(step.params.get("max_rows", 200))
            )
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="sap_com_alv",
                message=f"Extracted {len(rows)} ALV rows",
                output=rows,
            )

        if action == "sap_assert_status":
            if self.sap_session is None:
                raise SapAutomationError("sap_assert_status requires active sap_session.")
            sbar = self.sap_session.read_statusbar()
            expected_type = str(step.params.get("expected_type", "S")).upper()
            expected_contains = (step.value or "").lower()
            if sbar.is_error or (expected_type and sbar.message_type.upper() != expected_type):
                raise AssertionError(
                    f"SAP status mismatch: got type={sbar.message_type!r} text={sbar.text!r}"
                )
            if expected_contains and expected_contains not in sbar.text.lower():
                raise AssertionError(
                    f"SAP status text {sbar.text!r} does not contain {expected_contains!r}"
                )
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="sap_statusbar",
                message=f"[{sbar.message_type}] {sbar.text}",
                output=sbar.model_dump(),
            )

        if action == "uia_click":
            if not step.target:
                raise ValueError("uia_click requires `target`.")
            elem = self.uia_driver.click_control(step.window_title or ".*", step.target)
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="uia_pattern",
                message=f"Clicked UIA control {elem.label or elem.element_id}",
            )

        if action == "uia_type":
            if not step.target:
                raise ValueError("uia_type requires `target`.")
            elem = self.uia_driver.set_text(step.window_title or ".*", step.target, step.value or "")
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="uia_value_pattern",
                message=f"Typed into UIA control {elem.label or elem.element_id}",
            )

        if action == "vision_click":
            return self._vision_click(step)

        if action == "ocr_assert":
            graph = self.build_screen_graph(step.window_title or "")
            expected = (step.value or step.target or "").lower()
            found = any(expected in b.text.lower() for b in graph.ocr_blocks) or any(
                expected in e.searchable_text().lower() for e in graph.elements
            )
            if not found:
                raise AssertionError(f"Expected text {expected!r} not detected via OCR/ScreenGraph.")
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="ocr_screen_graph",
                message=f"Verified presence of text {expected!r}",
            )

        if action == "hotkey":
            keys = step.params.get("keys") or []
            if not keys:
                raise ValueError("hotkey step requires `params.keys` list.")
            self.input_driver.hotkey(*[str(k) for k in keys])
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="pyautogui_hotkey",
                message=f"Sent hotkey {'+'.join(keys)}",
            )

        if action == "sleep":
            seconds = float(step.params.get("seconds", 0.2))
            time.sleep(seconds)
            return StepResult(
                step_name=step.name,
                action=action,
                success=True,
                strategy_used="timer",
                message=f"Slept {seconds}s",
            )

        raise ValueError(f"Unsupported action type: {action}")

    def _handle_sap_set(self, step: WorkflowStep) -> StepResult:
        if not step.target:
            raise ValueError("sap_set requires `target` SAP ID or visual query.")
        value = step.value or ""
        if self.sap_session is not None:
            try:
                self.sap_session.set_text(step.target, value)
                return StepResult(
                    step_name=step.name,
                    action=step.action,
                    success=True,
                    strategy_used="sap_com",
                    message=f"Set SAP field {step.target}",
                )
            except Exception:
                if not step.fallback_to_vision:
                    raise
        # Vision / UIA fallback when SAP scripting fails or is disabled
        fallback_query = str(step.params.get("vision_query") or step.target)
        graph = self.build_screen_graph(step.window_title or "")
        matches = graph.find(query=fallback_query, role=step.role)
        if not matches:
            raise LookupError(f"SAP scripting unavailable and fallback target {fallback_query!r} not found.")
        chosen = matches[0]
        cx, cy = self.input_driver.click_rect(chosen.rect)
        self.input_driver.type_text(value)
        return StepResult(
            step_name=step.name,
            action=step.action,
            success=True,
            strategy_used=f"vision_fallback:{chosen.source.value}",
            message=f"Set field via {chosen.source.value} click at ({cx}, {cy})",
        )

    def _handle_sap_press(self, step: WorkflowStep) -> StepResult:
        if not step.target:
            raise ValueError("sap_press requires `target` SAP ID or visual query.")
        if self.sap_session is not None:
            try:
                self.sap_session.press(step.target)
                return StepResult(
                    step_name=step.name,
                    action=step.action,
                    success=True,
                    strategy_used="sap_com",
                    message=f"Pressed SAP control {step.target}",
                )
            except Exception:
                if not step.fallback_to_vision:
                    raise
        fallback_query = str(step.params.get("vision_query") or step.target)
        res = self._vision_click(
            step.model_copy(update={"target": fallback_query, "action": "vision_click"})
        )
        return res.model_copy(
            update={"action": step.action, "strategy_used": f"vision_fallback:{res.strategy_used}"}
        )

    def _vision_click(self, step: WorkflowStep) -> StepResult:
        if not step.target:
            raise ValueError("vision_click requires `target` label query.")
        graph = self.build_screen_graph(step.window_title or "")
        matches = graph.find(query=step.target, role=step.role)
        if not matches:
            raise LookupError(f"Visual element matching {step.target!r} not found in ScreenGraph.")
        chosen = matches[0]
        cx, cy = self.input_driver.click_rect(chosen.rect)
        return StepResult(
            step_name=step.name,
            action=step.action,
            success=True,
            strategy_used=chosen.source.value,
            message=f"Clicked {chosen.label!r} ({chosen.source.value}) at ({cx}, {cy})",
        )


def load_workflow_file(path: str | Path) -> WorkflowSpec:
    """Load a YAML or JSON workflow file into a validated WorkflowSpec."""
    src = Path(path)
    raw_text = src.read_text(encoding="utf-8")
    if src.suffix.lower() == ".json":
        data: Any = json.loads(raw_text)
    else:
        try:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(raw_text)
        except ImportError:
            from ruamel.yaml import YAML  # type: ignore[import-untyped]

            data = YAML(typ="safe").load(raw_text)
    return WorkflowSpec.model_validate(data)
