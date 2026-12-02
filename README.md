# winpilot

**Hybrid Windows UI Automation, PyAutoGUI / pywinauto, Vision Grounding (OCR, YOLO, Florence-2, OmniParser), and SAP GUI Scripting Framework.**

`winpilot` resolves the biggest fragility in enterprise desktop RPA: pure coordinate bots break on DPI shifts, while pure accessibility scripts fail when `sapgui/user_scripting` is restricted, Citrix/RDP frames appear, or custom owner-drawn controls hide text. `winpilot` builds a unified **Hybrid ScreenGraph** from native accessibility trees (`SAP GUI COM`, `Windows UIA`) and visual detectors (`OmniParser`, `Florence-2`, `YOLO`, `Windows WinRT OCR` / `Tesseract`), falling back gracefully across execution strategies.

---

## Architecture

```mermaid
flowchart LR
    A[Screenshot + DPI Calibration] --> B[Windows WinRT / Tesseract OCR]
    A --> C[OmniParser / Florence-2 / YOLO]
    D[Windows UIA / pywinauto] --> F[ScreenFusionEngine]
    E[SAP GUI Scripting COM] --> F
    B --> F
    C --> F
    F --> G[Unified ScreenGraph + SoM Overlay]
    G --> H{WorkflowRunner Strategy}
    H -->|Primary| I[SAP COM / UIA Pattern]
    H -->|Fallback| J[PyAutoGUI Bezier + Vision Click]
```

## Implemented Capabilities

- **Windows UI Automation (`pywinauto` + Win32)**: DPI-aware window enumeration (`EnumWindows` / `Per-Monitor V2`), recursive UIA control tree inspection (`automation_id`, `control_type`, `bounding_rectangle`), and pattern actions (`click_control`, `set_text`) with `MockUIADriver` for CI.
- **PyAutoGUI + Win32 Input Driver**: Failsafe corner guard, quadratic-Bezier pointer smoothing, DPI coordinate calibration, ROI screenshots via Pillow `ImageGrab`, and `--dry-run` event logging.
- **SAP GUI Scripting (`SapScriptingSession`)**: COM attachment via `GetObject("SAPGUI")` / `GetScriptingEngine`, `/n` transaction launch, `FindById`, `GuiGridView` ALV grid table extraction to Python dicts, `wnd[0]/sbar` (`MessageType` / `MessageId`) validation, and automatic Vision/UIA fallback on `ScriptingDisabledError`.
- **Vision Grounding & OCR**:
  - **Microsoft OmniParser** adapter (`parsed_content_list` normalized & pixel decoding + HTTP `/parse/` client).
  - **Microsoft Florence-2** adapter (`<OD>`, `<OCR_WITH_REGION>`, `<CAPTION_TO_PHRASE_GROUNDING>`, and quantized `<loc_0..999>` token decoder).
  - **YOLO** widget detector adapter (`ultralytics` inference + Non-Maximum Suppression).
  - **OCR** (`WindowsWinRTOCRBackend` using built-in Windows 10/11 `Windows.Media.Ocr` + `TesseractOCRBackend` with 2x LANCZOS upscaling & contrast enhancement).
- **Hybrid ScreenGraph & Set-of-Mark (SoM)**: IoU deduplication prioritizing `SAP_GUI > UIA > OMNIPARSER > FLORENCE2 > YOLO > OCR`, automatic OCR label attachment to unlabeled icon bounding boxes, and numbered `#1 #2 #3` SoM PNG artifact generation.

---

## Installation

```bash
pip install -e .

# Include pywinauto + pyautogui desktop backends (Windows):
pip install -e ".[desktop]"

# Include YOLO / Florence-2 / Tesseract vision backends:
pip install -e ".[vision]"
```

## CLI Quickstart

```bash
# Check installed desktop, OCR, vision, and SAP COM bindings
winpilot doctor

# List live visible Win32 windows with bounds and PID
winpilot windows

# Dump Windows UI Automation tree for a window title regex
winpilot inspect-window "Notepad|SAP" --depth 4

# Extract word bounding boxes via built-in Windows 11 WinRT OCR
winpilot ocr screenshot.png

# Generate a numbered Set-of-Mark (SoM) overlay PNG
winpilot som screenshot.png --window "Calculator" --out artifacts/som.png

# Execute a declarative YAML workflow in dry-run mode
winpilot run examples/sap_fb50_journal_entry.yaml --dry-run
```

## Python Quickstart (Hybrid SAP + Vision Fallback)

```python
from winpilot import WorkflowRunner, WorkflowSpec, WorkflowStep
from winpilot.desktop import PyAutoGUIDriver
from winpilot.sap import MockSapSession

sap = MockSapSession(tcode="FB50")
runner = WorkflowRunner(
    input_driver=PyAutoGUIDriver(dry_run=True),
    sap_session=sap.as_client(),
)

spec = WorkflowSpec(
    name="SAP FB50 Posting",
    steps=[
        WorkflowStep(name="Open FB50", action="sap_tcode", target="FB50"),
        WorkflowStep(
            name="Fill Document Date",
            action="sap_set",
            target="wnd[0]/usr/ctxtBKPF-BLDAT",
            value="02.12.2026",
            params={"vision_query": "Document Date"},
        ),
    ],
)
report = runner.run(spec)
print(report.model_dump_json(indent=2))
```

## Running Tests

```bash
pip install -e ".[dev]"
pytest -v
```

## License

MIT
