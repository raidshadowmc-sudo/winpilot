"""Tests for SAP GUI Scripting, UIA/Vision fallback, PyAutoGUI driver, and WorkflowRunner."""

from PIL import Image

from winpilot.desktop.pyautogui_driver import PyAutoGUIDriver, bezier_trajectory
from winpilot.desktop.pywinauto_driver import MockUIADriver
from winpilot.models import ElementSource, OCRBlock, Rect, UIElement, WorkflowSpec, WorkflowStep
from winpilot.runner import WorkflowRunner, load_workflow_file
from winpilot.sap.scripting import MockSapComponent, MockSapSession
from winpilot.vision.ocr import MockOCRBackend


def _build_sap_fixture() -> MockSapSession:
    mock_sap = MockSapSession(tcode="FB50")
    mock_sap.register(
        MockSapComponent(
            Id="wnd[0]/usr/ctxtBKPF-BLDAT",
            Type="GuiCTextField",
            Tooltip="Document Date",
            ScreenLeft=120,
            ScreenTop=150,
            Width=160,
            Height=28,
        )
    )
    mock_sap.register(
        MockSapComponent(
            Id="wnd[0]/tbar[0]/btn[11]",
            Type="GuiButton",
            Tooltip="Post",
            Text="Post",
            ScreenLeft=420,
            ScreenTop=40,
            Width=90,
            Height=28,
        )
    )
    mock_sap.register(
        MockSapComponent(
            Id="wnd[0]/usr/cntlGRID1/shellcont/shell",
            Type="GuiGridView",
            RowCount=2,
            ColumnOrder=["BELNR", "WRBTR", "WAERS"],
            grid_rows=[
                {"BELNR": "1900000042", "WRBTR": "1450.00", "WAERS": "USD"},
                {"BELNR": "1900000043", "WRBTR": "920.50", "WAERS": "EUR"},
            ],
            ScreenLeft=40,
            ScreenTop=240,
            Width=600,
            Height=260,
        )
    )
    return mock_sap


def test_sap_com_workflow_and_alv_grid(tmp_path) -> None:
    mock_sap = _build_sap_fixture()
    driver = PyAutoGUIDriver(dry_run=True)
    ocr = MockOCRBackend([OCRBlock(text="FB50 Document Entry", rect=Rect(left=10, top=10, right=200, bottom=30))])

    runner = WorkflowRunner(
        input_driver=driver,
        uia_driver=MockUIADriver(),
        sap_session=mock_sap.as_client(),
        ocr_backend=ocr,
        screenshot_override=Image.new("RGB", (800, 600), color=(18, 22, 28)),
        artifact_dir=tmp_path / "artifacts",
    )

    spec = WorkflowSpec(
        name="SAP FB50 Posting",
        dry_run=True,
        save_som_artifacts=True,
        steps=[
            WorkflowStep(name="Open FB50", action="sap_tcode", target="FB50"),
            WorkflowStep(name="Set Date", action="sap_set", target="wnd[0]/usr/ctxtBKPF-BLDAT", value="02.12.2026"),
            WorkflowStep(name="Post Doc", action="sap_press", target="wnd[0]/tbar[0]/btn[11]"),
            WorkflowStep(name="Check Status", action="sap_assert_status", value="FB50"),
            WorkflowStep(name="Read ALV", action="sap_read_grid", target="wnd[0]/usr/cntlGRID1/shellcont/shell"),
            WorkflowStep(name="Check OCR", action="ocr_assert", value="Document Entry"),
        ],
    )

    report = runner.run(spec)
    assert report.success is True
    assert mock_sap.FindById("wnd[0]/usr/ctxtBKPF-BLDAT").Text == "02.12.2026"
    assert mock_sap.FindById("wnd[0]/tbar[0]/btn[11]").pressed_count == 1
    assert report.results[4].output[0]["BELNR"] == "1900000042"
    assert len(report.artifacts) == 6


def test_sap_disabled_triggers_vision_fallback() -> None:
    mock_sap = _build_sap_fixture()
    mock_sap.scripting_enabled = False  # Simulate RZ11 sapgui/user_scripting=FALSE
    driver = PyAutoGUIDriver(dry_run=True)

    vision_elems = [
        UIElement(
            element_id="omni_doc_date",
            source=ElementSource.OMNIPARSER,
            role="Input",
            label="Document Date",
            rect=Rect(left=120, top=150, right=280, bottom=178),
            confidence=0.95,
        ),
        UIElement(
            element_id="florence_post",
            source=ElementSource.FLORENCE2,
            role="Button",
            label="Post",
            rect=Rect(left=420, top=40, right=510, bottom=68),
            confidence=0.91,
        ),
    ]

    runner = WorkflowRunner(
        input_driver=driver,
        uia_driver=MockUIADriver(),
        sap_session=mock_sap.as_client(),
        vision_elements_provider=vision_elems,
        screenshot_override=Image.new("RGB", (800, 600)),
    )

    spec = WorkflowSpec(
        name="Vision Fallback Flow",
        steps=[
            WorkflowStep(
                name="Fallback Set Date",
                action="sap_set",
                target="wnd[0]/usr/ctxtBKPF-BLDAT",
                value="02.12.2026",
                params={"vision_query": "Document Date"},
            ),
            WorkflowStep(
                name="Fallback Press Post",
                action="sap_press",
                target="wnd[0]/tbar[0]/btn[11]",
                params={"vision_query": "Post"},
            ),
        ],
    )

    report = runner.run(spec)
    assert report.success is True
    assert report.results[0].strategy_used == "vision_fallback:omniparser"
    assert report.results[1].strategy_used == "vision_fallback:florence2"
    assert [e.kind for e in driver.events] == ["click", "type_text", "click"]
    assert driver.events[0].params["x"] == 200 and driver.events[0].params["y"] == 164
    assert driver.events[1].params["text"] == "02.12.2026"


def test_bezier_and_workflow_file_loader(tmp_path) -> None:
    path = bezier_trajectory((10, 10), (310, 210), steps=8)
    assert len(path) == 8
    assert path[-1] == (310, 210)

    wf = tmp_path / "demo.json"
    wf.write_text(
        '{"name": "Hotkey Test", "dry_run": true, "steps": [{"name": "Save", "action": "hotkey", "params": {"keys": ["ctrl", "s"]}}]}',
        encoding="utf-8",
    )
    loaded = load_workflow_file(wf)
    assert loaded.name == "Hotkey Test"
    report = WorkflowRunner().run(loaded)
    assert report.success is True
    assert report.results[0].strategy_used == "pyautogui_hotkey"
