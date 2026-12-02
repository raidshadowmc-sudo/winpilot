"""End-to-end hybrid SAP + Vision Grounding demo using winpilot."""

from PIL import Image, ImageDraw

from winpilot import ElementSource, Rect, UIElement, WorkflowRunner, WorkflowSpec, WorkflowStep
from winpilot.desktop import PyAutoGUIDriver
from winpilot.models import OCRBlock
from winpilot.sap import MockSapComponent, MockSapSession
from winpilot.vision import MockOCRBackend


def main() -> None:
    sap = MockSapSession(tcode="SE16N")
    sap.register(
        MockSapComponent(
            Id="wnd[0]/usr/ctxtGD-TAB",
            Type="GuiCTextField",
            Tooltip="Table Name",
            ScreenLeft=150,
            ScreenTop=120,
            Width=180,
            Height=28,
        )
    )
    sap.register(
        MockSapComponent(
            Id="wnd[0]/tbar[1]/btn[8]",
            Type="GuiButton",
            Tooltip="Execute",
            Text="Execute (F8)",
            ScreenLeft=40,
            ScreenTop=70,
            Width=110,
            Height=28,
        )
    )

    screenshot = Image.new("RGB", (900, 540), color=(20, 24, 30))
    draw = ImageDraw.Draw(screenshot)
    draw.rectangle([150, 120, 330, 148], outline=(56, 189, 248), width=2)
    draw.text((158, 127), "BKPF", fill=(226, 232, 240))

    runner = WorkflowRunner(
        input_driver=PyAutoGUIDriver(dry_run=True),
        sap_session=sap.as_client(),
        ocr_backend=MockOCRBackend(
            [OCRBlock(text="General Table Display", rect=Rect(left=20, top=15, right=210, bottom=38))]
        ),
        vision_elements_provider=[
            UIElement(
                element_id="omni_export",
                source=ElementSource.OMNIPARSER,
                role="Icon",
                label="Export Spreadsheet",
                rect=Rect(left=420, top=70, right=470, bottom=100),
                confidence=0.93,
            )
        ],
        screenshot_override=screenshot,
    )

    spec = WorkflowSpec(
        name="SAP SE16N Hybrid Inspection",
        save_som_artifacts=True,
        steps=[
            WorkflowStep(name="Set Table BKPF", action="sap_set", target="wnd[0]/usr/ctxtGD-TAB", value="BKPF"),
            WorkflowStep(name="Execute Query", action="sap_press", target="wnd[0]/tbar[1]/btn[8]"),
            WorkflowStep(name="Export via OmniParser", action="vision_click", target="Export Spreadsheet"),
        ],
    )
    report = runner.run(spec)
    print(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
