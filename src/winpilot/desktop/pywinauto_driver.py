"""Windows UI Automation (UIA) inspector and action driver via pywinauto and Win32."""

from __future__ import annotations

import re
import sys
from typing import Any

from winpilot.models import ElementSource, Rect, UIElement

try:
    from pywinauto import Desktop as PywinautoDesktop  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional / Windows-only runtime
    PywinautoDesktop = None

if sys.platform == "win32":
    try:
        import win32gui  # type: ignore[import-untyped]
        import win32process  # type: ignore[import-untyped]
    except Exception:  # pragma: no cover
        win32gui = None
        win32process = None
else:  # pragma: no cover
    win32gui = None
    win32process = None


def list_top_windows() -> list[dict[str, Any]]:
    """Enumerate visible top-level Win32 windows with geometry and process metadata."""
    if win32gui is None:
        return []

    windows: list[dict[str, Any]] = []

    def _callback(hwnd: int, _: Any) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right <= left or bottom <= top:
            return
        pid = None
        if win32process is not None:
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                pid = None
        windows.append(
            {
                "hwnd": hwnd,
                "title": title,
                "class_name": win32gui.GetClassName(hwnd),
                "pid": pid,
                "rect": Rect(left=left, top=top, right=right, bottom=bottom),
            }
        )

    win32gui.EnumWindows(_callback, None)
    return windows


class WindowsUIADriver:
    """Walks Windows UI Automation trees and performs pattern-backed actions."""

    def __init__(self, *, max_depth: int = 5, max_elements: int = 250) -> None:
        self.max_depth = max_depth
        self.max_elements = max_elements

    def _require_pywinauto(self) -> Any:
        if PywinautoDesktop is None:
            raise RuntimeError(
                "pywinauto is not installed. Install with `pip install winpilot[desktop]` on Windows."
            )
        return PywinautoDesktop(backend="uia")

    def inspect_window(self, title_pattern: str, *, depth: int | None = None) -> list[UIElement]:
        """Collect UIElement nodes from the first UIA window matching `title_pattern`."""
        max_d = depth if depth is not None else self.max_depth

        if PywinautoDesktop is not None:
            return self._inspect_via_pywinauto(title_pattern, max_d)
        return self._inspect_via_win32_fallback(title_pattern)

    def _inspect_via_pywinauto(self, title_pattern: str, max_depth: int) -> list[UIElement]:
        desktop = self._require_pywinauto()
        regex = re.compile(title_pattern, re.IGNORECASE)
        target_win = None
        for win in desktop.windows():
            try:
                text = win.window_text() or ""
            except Exception:
                continue
            if regex.search(text):
                target_win = win
                break

        if target_win is None:
            return []

        collected: list[UIElement] = []
        queue: list[tuple[Any, int]] = [(target_win, 0)]

        while queue and len(collected) < self.max_elements:
            ctrl, level = queue.pop(0)
            try:
                info = ctrl.element_info
                r = info.rectangle
                if r.right > r.left and r.bottom > r.top:
                    rect = Rect(left=r.left, top=r.top, right=r.right, bottom=r.bottom)
                    role = str(getattr(info, "control_type", "Control") or "Control")
                    name = str(getattr(info, "name", "") or "")
                    auto_id = getattr(info, "automation_id", None) or None
                    cls_name = getattr(info, "class_name", None) or None
                    enabled = bool(ctrl.is_enabled()) if hasattr(ctrl, "is_enabled") else True

                    collected.append(
                        UIElement(
                            element_id=f"uia_{len(collected)}",
                            source=ElementSource.UIA,
                            role=role,
                            label=name,
                            text=name,
                            rect=rect,
                            confidence=1.0,
                            interactable=role.lower()
                            in {
                                "button",
                                "edit",
                                "combobox",
                                "checkbox",
                                "radiobutton",
                                "menuitem",
                                "tabitem",
                                "hyperlink",
                                "listitem",
                            },
                            enabled=enabled,
                            automation_id=auto_id,
                            class_name=cls_name,
                        )
                    )
                if level < max_depth:
                    for child in ctrl.children():
                        queue.append((child, level + 1))
            except Exception:
                continue

        return collected

    def _inspect_via_win32_fallback(self, title_pattern: str) -> list[UIElement]:
        if win32gui is None:
            return []
        regex = re.compile(title_pattern, re.IGNORECASE)
        matches = [w for w in list_top_windows() if regex.search(w["title"])]
        if not matches:
            return []

        parent = matches[0]
        elements: list[UIElement] = [
            UIElement(
                element_id="win32_0",
                source=ElementSource.WIN32,
                role="Window",
                label=parent["title"],
                text=parent["title"],
                rect=parent["rect"],
                class_name=parent["class_name"],
                interactable=True,
                metadata={"hwnd": parent["hwnd"], "pid": parent["pid"]},
            )
        ]

        def _child_cb(hwnd: int, _: Any) -> None:
            if len(elements) >= self.max_elements or not win32gui.IsWindowVisible(hwnd):
                return
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if right <= left or bottom <= top:
                return
            cls = win32gui.GetClassName(hwnd)
            txt = win32gui.GetWindowText(hwnd) or ""
            elements.append(
                UIElement(
                    element_id=f"win32_{len(elements)}",
                    source=ElementSource.WIN32,
                    role=cls,
                    label=txt,
                    text=txt,
                    rect=Rect(left=left, top=top, right=right, bottom=bottom),
                    class_name=cls,
                    interactable=True,
                    metadata={"hwnd": hwnd},
                )
            )

        win32gui.EnumChildWindows(parent["hwnd"], _child_cb, None)
        return elements

    def click_control(self, title_pattern: str, control_query: str) -> UIElement:
        """Find a matching UIA control and invoke/click it via pywinauto."""
        desktop = self._require_pywinauto()
        win = desktop.window(title_re=title_pattern)
        ctrl = win.child_window(title_re=control_query)
        info = ctrl.element_info
        r = info.rectangle
        ctrl.click_input()
        return UIElement(
            element_id="uia_action",
            source=ElementSource.UIA,
            role=str(getattr(info, "control_type", "Control")),
            label=str(getattr(info, "name", "")),
            rect=Rect(left=r.left, top=r.top, right=r.right, bottom=r.bottom),
            automation_id=getattr(info, "automation_id", None) or None,
        )

    def set_text(self, title_pattern: str, control_query: str, value: str) -> UIElement:
        """Type or set text on a UIA Edit control via pywinauto."""
        desktop = self._require_pywinauto()
        win = desktop.window(title_re=title_pattern)
        ctrl = win.child_window(title_re=control_query)
        info = ctrl.element_info
        r = info.rectangle
        ctrl.set_edit_text(value)
        return UIElement(
            element_id="uia_action",
            source=ElementSource.UIA,
            role=str(getattr(info, "control_type", "Edit")),
            label=str(getattr(info, "name", "")),
            text=value,
            rect=Rect(left=r.left, top=r.top, right=r.right, bottom=r.bottom),
            automation_id=getattr(info, "automation_id", None) or None,
        )


class MockUIADriver:
    """In-memory deterministic UIA backend for offline testing and CI verification."""

    def __init__(self, fixture_elements: list[UIElement] | None = None) -> None:
        self.fixture_elements = fixture_elements or []
        self.actions: list[tuple[str, str, str | None]] = []

    def inspect_window(self, title_pattern: str, *, depth: int | None = None) -> list[UIElement]:
        del title_pattern, depth
        return list(self.fixture_elements)

    def click_control(self, title_pattern: str, control_query: str) -> UIElement:
        del title_pattern
        q = control_query.lower()
        for elem in self.fixture_elements:
            if q in elem.searchable_text().lower():
                self.actions.append(("click", elem.element_id, None))
                return elem
        raise LookupError(f"Mock UIA control not found: {control_query}")

    def set_text(self, title_pattern: str, control_query: str, value: str) -> UIElement:
        del title_pattern
        q = control_query.lower()
        for elem in self.fixture_elements:
            if q in elem.searchable_text().lower():
                elem.text = value
                self.actions.append(("set_text", elem.element_id, value))
                return elem
        raise LookupError(f"Mock UIA Edit control not found: {control_query}")
