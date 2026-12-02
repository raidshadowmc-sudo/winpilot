"""PyAutoGUI and Win32 DPI-aware mouse/keyboard/capture driver."""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from PIL import Image, ImageGrab

from winpilot.models import Rect

try:
    import pyautogui  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional runtime dependency
    pyautogui = None


class FailsafeTriggered(RuntimeError):
    """Raised when the cursor hits the top-left screen corner while failsafe is armed."""


def enable_dpi_awareness() -> str:
    """Enable Per-Monitor V2 DPI awareness on Windows so UIA and capture align 1:1."""
    if sys.platform != "win32":
        return "non-windows"
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return "per_monitor_v2"
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness(2)
        return "per_monitor_v1"
    except Exception:
        return "unchanged"


def bezier_trajectory(
    start: tuple[int, int],
    end: tuple[int, int],
    steps: int = 12,
    arc_offset: int = 18,
) -> list[tuple[int, int]]:
    """Compute a smooth quadratic Bezier pointer path between two coordinates."""
    if steps <= 1 or start == end:
        return [end]
    x0, y0 = start
    x2, y2 = end
    cx = (x0 + x2) // 2
    cy = min(y0, y2) - arc_offset if abs(x2 - x0) > 40 else (y0 + y2) // 2

    points: list[tuple[int, int]] = []
    for i in range(1, steps + 1):
        t = i / steps
        inv = 1.0 - t
        px = int(round(inv * inv * x0 + 2 * inv * t * cx + t * t * x2))
        py = int(round(inv * inv * y0 + 2 * inv * t * cy + t * t * y2))
        points.append((px, py))
    return points


@dataclass
class InputEvent:
    """Recorded low-level input action for audit logs and dry-run verification."""

    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


class PyAutoGUIDriver:
    """Wrapper over PyAutoGUI with Win32 ctypes fallback, DPI calibration, and dry-run audit."""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        failsafe: bool = True,
        pause_s: float = 0.05,
        dpi_scale: float = 1.0,
    ) -> None:
        self.dry_run = dry_run
        self.failsafe = failsafe
        self.pause_s = pause_s
        self.dpi_scale = dpi_scale
        self.events: list[InputEvent] = []
        self._cursor: tuple[int, int] = (0, 0)

        if not dry_run:
            enable_dpi_awareness()
            if pyautogui is not None:
                pyautogui.FAILSAFE = failsafe
                pyautogui.PAUSE = pause_s

    def _record(self, kind: str, **params: Any) -> None:
        self.events.append(InputEvent(kind=kind, params=params))

    def _get_cursor_pos(self) -> tuple[int, int]:
        if self.dry_run:
            return self._cursor
        if pyautogui is not None:
            pos = pyautogui.position()
            return int(pos.x), int(pos.y)
        if sys.platform == "win32":
            pt = ctypes.wintypes.POINT() if hasattr(ctypes, "wintypes") else None
            if pt is None:
                import ctypes.wintypes

                pt = ctypes.wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            return int(pt.x), int(pt.y)
        return self._cursor

    def _check_failsafe(self) -> None:
        if not self.failsafe or self.dry_run:
            return
        x, y = self._get_cursor_pos()
        if x <= 2 and y <= 2:
            raise FailsafeTriggered("Cursor entered top-left (<=2, <=2) failsafe corner.")

    def _scale_point(self, x: int, y: int) -> tuple[int, int]:
        if self.dpi_scale == 1.0:
            return x, y
        return int(round(x / self.dpi_scale)), int(round(y / self.dpi_scale))

    def move_to(self, x: int, y: int, *, duration_s: float = 0.15, steps: int = 10) -> None:
        tx, ty = self._scale_point(x, y)
        self._record("move_to", x=tx, y=ty, duration_s=duration_s)
        if self.dry_run:
            self._cursor = (tx, ty)
            return

        self._check_failsafe()
        start = self._get_cursor_pos()
        path = bezier_trajectory(start, (tx, ty), steps=max(1, steps))
        step_sleep = duration_s / len(path) if duration_s > 0 else 0.0

        for px, py in path:
            if pyautogui is not None:
                pyautogui.moveTo(px, py)
            elif sys.platform == "win32":
                ctypes.windll.user32.SetCursorPos(px, py)
            if step_sleep > 0:
                time.sleep(step_sleep)
        self._cursor = (tx, ty)

    def click(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        clicks: int = 1,
        duration_s: float = 0.12,
    ) -> None:
        tx, ty = self._scale_point(x, y)
        self._record("click", x=tx, y=ty, button=button, clicks=clicks)
        if self.dry_run:
            self._cursor = (tx, ty)
            return

        self.move_to(x, y, duration_s=duration_s)
        self._check_failsafe()
        if pyautogui is not None:
            pyautogui.click(x=tx, y=ty, clicks=clicks, button=button)
        elif sys.platform == "win32":
            down_flag, up_flag = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
            user32 = ctypes.windll.user32
            for _ in range(clicks):
                user32.mouse_event(down_flag, 0, 0, 0, 0)
                user32.mouse_event(up_flag, 0, 0, 0, 0)
                if clicks > 1:
                    time.sleep(0.05)

    def click_rect(self, rect: Rect, *, clicks: int = 1, button: str = "left") -> tuple[int, int]:
        cx, cy = rect.center
        self.click(cx, cy, clicks=clicks, button=button)
        return cx, cy

    def type_text(self, text: str, *, interval_s: float = 0.015, press_enter: bool = False) -> None:
        self._record("type_text", text=text, press_enter=press_enter)
        if self.dry_run:
            return

        self._check_failsafe()
        if pyautogui is not None:
            pyautogui.write(text, interval=interval_s)
            if press_enter:
                pyautogui.press("enter")
        elif sys.platform == "win32":
            import win32api  # type: ignore[import-untyped]
            import win32con  # type: ignore[import-untyped]

            for ch in text:
                vk = win32api.VkKeyScan(ch)
                code = vk & 0xFF
                shift = bool(vk & 0x100)
                if shift:
                    win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
                win32api.keybd_event(code, 0, 0, 0)
                win32api.keybd_event(code, 0, win32con.KEYEVENTF_KEYUP, 0)
                if shift:
                    win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
                if interval_s > 0:
                    time.sleep(interval_s)
            if press_enter:
                win32api.keybd_event(win32con.VK_RETURN, 0, 0, 0)
                win32api.keybd_event(win32con.VK_RETURN, 0, win32con.KEYEVENTF_KEYUP, 0)

    def hotkey(self, *keys: str) -> None:
        self._record("hotkey", keys=list(keys))
        if self.dry_run:
            return

        self._check_failsafe()
        if pyautogui is not None:
            pyautogui.hotkey(*keys)
        else:
            raise RuntimeError("PyAutoGUI is required for hotkey execution when dry_run=False.")

    def capture(self, region: Rect | None = None) -> Image.Image:
        """Capture full desktop or cropped ROI screenshot via Pillow ImageGrab."""
        self._record("capture", region=region.model_dump() if region else None)
        if region is not None:
            bbox = (region.left, region.top, region.right, region.bottom)
            return ImageGrab.grab(bbox=bbox, all_screens=True)
        return ImageGrab.grab(all_screens=True)
