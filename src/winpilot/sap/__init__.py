"""SAP GUI Scripting COM automation, ALV Grid extraction, and UIA/Vision fallback hooks."""

from winpilot.sap.scripting import (
    MockSapSession,
    SapAutomationError,
    SapScriptingSession,
    SapStatusBarInfo,
    ScriptingDisabledError,
)

__all__ = [
    "MockSapSession",
    "SapAutomationError",
    "SapScriptingSession",
    "SapStatusBarInfo",
    "ScriptingDisabledError",
]
