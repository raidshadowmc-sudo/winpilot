"""SAP GUI Scripting COM client, tree snapshotter, and deterministic test double."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from winpilot.models import ElementSource, Rect, UIElement


class SapAutomationError(RuntimeError):
    """Base error raised during SAP GUI automation."""


class ScriptingDisabledError(SapAutomationError):
    """Raised when SAP GUI Scripting is disabled on client or application server."""


class SapStatusBarInfo(BaseModel):
    """Parsed `wnd[0]/sbar` status bar state."""

    message_type: str = ""
    text: str = ""
    message_id: str = ""
    message_number: str = ""

    @property
    def is_error(self) -> bool:
        return self.message_type.upper() in {"E", "A"}

    @property
    def is_success(self) -> bool:
        return self.message_type.upper() in {"S", "I", ""}


VKEY_ENTER = 0
VKEY_BACK = 3
VKEY_EXECUTE = 8
VKEY_SAVE = 11
VKEY_CANCEL = 12


class SapScriptingSession:
    """Native SAP GUI Scripting COM wrapper (`SapROTWrapper -> GetScriptingEngine`)."""

    def __init__(self, session_com: Any = None) -> None:
        self._session = session_com

    @classmethod
    def attach(
        cls,
        *,
        connection_index: int = 0,
        session_index: int = 0,
        transaction_filter: str | None = None,
    ) -> "SapScriptingSession":
        """Attach to a running SAP Logon GUI session over Windows COM."""
        if sys.platform != "win32":
            raise ScriptingDisabledError("SAP GUI COM scripting is only supported on Windows.")
        try:
            import win32com.client  # type: ignore[import-untyped]
        except Exception as exc:
            raise ScriptingDisabledError("pywin32 is required to access SAP GUI COM objects.") from exc

        try:
            sap_gui_auto = win32com.client.GetObject("SAPGUI")
        except Exception as exc:
            raise ScriptingDisabledError(
                "SAPGUI COM object is unavailable. Start SAP Logon first."
            ) from exc

        try:
            application = sap_gui_auto.GetScriptingEngine
        except Exception as exc:
            raise ScriptingDisabledError(
                "SAP GUI Scripting engine is disabled (check RZ11 sapgui/user_scripting)."
            ) from exc

        if application.Children.Count <= connection_index:
            raise SapAutomationError(f"SAP connection index {connection_index} not open.")

        if transaction_filter:
            target_tcode = transaction_filter.upper().lstrip("/N")
            for c_idx in range(application.Children.Count):
                conn = application.Children(c_idx)
                for s_idx in range(conn.Children.Count):
                    sess = conn.Children(s_idx)
                    if str(sess.Info.Transaction).upper() == target_tcode:
                        return cls(sess)
            raise SapAutomationError(f"No open SAP session running transaction {transaction_filter}.")

        connection = application.Children(connection_index)
        if connection.Children.Count <= session_index:
            raise SapAutomationError(f"SAP session index {session_index} not open.")
        return cls(connection.Children(session_index))

    def _require_session(self) -> Any:
        if self._session is None:
            raise SapAutomationError("No SAP GUI session attached.")
        return self._session

    def find(self, sap_id: str) -> Any:
        """Resolve an SAP GUI element by full component ID (e.g. `wnd[0]/usr/ctxtBKPF-BLDAT`)."""
        session = self._require_session()
        try:
            return session.FindById(sap_id)
        except Exception as exc:
            raise SapAutomationError(f"SAP element not found: {sap_id}") from exc

    def start_transaction(self, tcode: str) -> None:
        session = self._require_session()
        normalized = tcode.strip()
        if normalized.startswith("/"):
            okcd = session.FindById("wnd[0]/tbar[0]/okcd")
            okcd.text = normalized
            session.FindById("wnd[0]").sendVKey(VKEY_ENTER)
        else:
            session.StartTransaction(normalized)

    def set_text(self, sap_id: str, value: str) -> None:
        elem = self.find(sap_id)
        elem.text = value

    def press(self, sap_id: str) -> None:
        elem = self.find(sap_id)
        if hasattr(elem, "press"):
            elem.press()
        elif hasattr(elem, "select"):
            elem.select()
        else:
            raise SapAutomationError(f"SAP element {sap_id} does not support press() or select().")

    def send_vkey(self, vkey: int = VKEY_ENTER, window_id: str = "wnd[0]") -> None:
        self.find(window_id).sendVKey(vkey)

    def read_statusbar(self) -> SapStatusBarInfo:
        sbar = self.find("wnd[0]/sbar")
        return SapStatusBarInfo(
            message_type=str(getattr(sbar, "MessageType", "") or ""),
            text=str(getattr(sbar, "Text", "") or ""),
            message_id=str(getattr(sbar, "MessageId", "") or ""),
            message_number=str(getattr(sbar, "MessageNumber", "") or ""),
        )

    def read_alv_grid(self, sap_id: str, *, max_rows: int = 500) -> list[dict[str, str]]:
        """Extract rows from a `GuiGridView` ALV control into column-keyed dicts."""
        grid = self.find(sap_id)
        row_count = min(int(getattr(grid, "RowCount", 0)), max_rows)
        col_order = list(getattr(grid, "ColumnOrder", []))
        rows: list[dict[str, str]] = []
        for row_idx in range(row_count):
            record: dict[str, str] = {}
            for col_name in col_order:
                record[str(col_name)] = str(grid.GetCellValue(row_idx, col_name))
            rows.append(record)
        return rows

    def snapshot_tree(self, root_id: str = "wnd[0]", *, max_elements: int = 300) -> list[UIElement]:
        """Traverse live SAP GUI containers and convert controls to UIElement nodes."""
        root = self.find(root_id)
        collected: list[UIElement] = []
        queue: list[Any] = [root]

        while queue and len(collected) < max_elements:
            node = queue.pop(0)
            try:
                sap_id = str(getattr(node, "Id", "") or "")
                role = str(getattr(node, "Type", "GuiComponent") or "GuiComponent")
                text = str(getattr(node, "Text", "") or "")
                tooltip = str(getattr(node, "Tooltip", "") or "")
                left = int(getattr(node, "ScreenLeft", 0))
                top = int(getattr(node, "ScreenTop", 0))
                width = int(getattr(node, "Width", 0))
                height = int(getattr(node, "Height", 0))

                if width > 0 and height > 0:
                    collected.append(
                        UIElement(
                            element_id=f"sap_{len(collected)}",
                            source=ElementSource.SAP_GUI,
                            role=role,
                            label=tooltip or text or sap_id.rsplit("/", 1)[-1],
                            text=text,
                            rect=Rect(left=left, top=top, right=left + width, bottom=top + height),
                            confidence=1.0,
                            sap_id=sap_id,
                            interactable=bool(getattr(node, "Changeable", True)),
                        )
                    )

                children = getattr(node, "Children", None)
                if children is not None and hasattr(children, "Count"):
                    for idx in range(int(children.Count)):
                        queue.append(children(idx))
            except Exception:
                continue

        return collected


@dataclass
class _MockNodeCollection:
    items: list[Any] = field(default_factory=list)

    @property
    def Count(self) -> int:
        return len(self.items)

    def __call__(self, index: int) -> Any:
        return self.items[index]


@dataclass
class MockSapComponent:
    """In-memory mock mimicking SAP GUI Scripting COM component properties and methods."""

    Id: str
    Type: str
    Text: str = ""
    Tooltip: str = ""
    ScreenLeft: int = 100
    ScreenTop: int = 100
    Width: int = 180
    Height: int = 28
    Changeable: bool = True
    MessageType: str = ""
    MessageId: str = ""
    MessageNumber: str = ""
    RowCount: int = 0
    ColumnOrder: list[str] = field(default_factory=list)
    grid_rows: list[dict[str, str]] = field(default_factory=list)
    pressed_count: int = 0
    vkeys_received: list[int] = field(default_factory=list)
    Children: _MockNodeCollection = field(default_factory=_MockNodeCollection)

    @property
    def text(self) -> str:
        return self.Text

    @text.setter
    def text(self, value: str) -> None:
        self.Text = value

    def press(self) -> None:
        self.pressed_count += 1

    def select(self) -> None:
        self.pressed_count += 1

    def sendVKey(self, vkey: int) -> None:
        self.vkeys_received.append(vkey)

    def GetCellValue(self, row: int, col: str) -> str:
        return str(self.grid_rows[row].get(col, ""))


class MockSapSession:
    """Deterministic SAP GUI Scripting session for CI, tests, and local replay demos."""

    def __init__(self, *, tcode: str = "SESSION_MANAGER") -> None:
        self.current_tcode = tcode
        self.components: dict[str, MockSapComponent] = {
            "wnd[0]": MockSapComponent(
                Id="wnd[0]",
                Type="GuiMainWindow",
                Text="SAP Easy Access",
                ScreenLeft=0,
                ScreenTop=0,
                Width=1280,
                Height=800,
            ),
            "wnd[0]/tbar[0]/okcd": MockSapComponent(
                Id="wnd[0]/tbar[0]/okcd",
                Type="GuiOkCodeField",
                ScreenLeft=45,
                ScreenTop=42,
                Width=140,
                Height=24,
            ),
            "wnd[0]/sbar": MockSapComponent(
                Id="wnd[0]/sbar",
                Type="GuiStatusbar",
                MessageType="S",
                Text="Ready",
                ScreenLeft=0,
                ScreenTop=770,
                Width=1280,
                Height=30,
            ),
        }
        self.components["wnd[0]"].Children = _MockNodeCollection(
            [self.components["wnd[0]/tbar[0]/okcd"], self.components["wnd[0]/sbar"]]
        )
        self.scripting_enabled = True

    def register(self, component: MockSapComponent) -> None:
        self.components[component.Id] = component
        self.components["wnd[0]"].Children.items.append(component)

    def as_client(self) -> SapScriptingSession:
        return SapScriptingSession(self)

    def StartTransaction(self, tcode: str) -> None:
        if not self.scripting_enabled:
            raise ScriptingDisabledError("SAP GUI Scripting disabled on server.")
        self.current_tcode = tcode.upper().lstrip("/N")
        self.components["wnd[0]"].Text = f"SAP GUI - {self.current_tcode}"
        sbar = self.components["wnd[0]/sbar"]
        sbar.MessageType = "S"
        sbar.Text = f"Transaction {self.current_tcode} opened"

    def FindById(self, sap_id: str) -> MockSapComponent:
        if not self.scripting_enabled:
            raise ScriptingDisabledError("SAP GUI Scripting disabled on server.")
        if sap_id not in self.components:
            raise KeyError(sap_id)
        return self.components[sap_id]
