"""Tests for geometry, YOLO/Florence-2/OmniParser parsing, ScreenGraph fusion, and SoM rendering."""

from PIL import Image, ImageDraw

from winpilot.models import ElementSource, OCRBlock, Rect, UIElement
from winpilot.vision.fusion import ScreenFusionEngine, render_som_overlay
from winpilot.vision.grounding import (
    OmniParserAdapter,
    YOLODetectorAdapter,
    decode_florence_location_tokens,
)


def test_rect_iou_and_normalized() -> None:
    a = Rect(left=0, top=0, right=100, bottom=100)
    b = Rect(left=50, top=50, right=150, bottom=150)
    # Intersection = 50*50 = 2500; Union = 10000 + 10000 - 2500 = 17500
    assert abs(a.iou(b) - (2500 / 17500)) < 1e-6
    assert a.center == (50, 50)

    norm = Rect.from_normalized((0.1, 0.2, 0.5, 0.6), image_width=1000, image_height=500)
    assert norm == Rect(left=100, top=100, right=500, bottom=300)


def test_decode_florence_location_tokens() -> None:
    raw = (
        "Post Document button<loc_100><loc_200><loc_300><loc_260>"
        "Vendor Field<loc_500><loc_400><loc_800><loc_450>"
    )
    elements = decode_florence_location_tokens(raw, image_width=1000, image_height=1000)
    assert len(elements) == 2
    assert elements[0].source == ElementSource.FLORENCE2
    assert elements[0].label == "Post Document button"
    assert elements[0].rect == Rect(left=100, top=200, right=300, bottom=260)
    assert elements[1].label == "Vendor Field"
    assert elements[1].rect == Rect(left=501, top=400, right=801, bottom=450)
    assert elements[1].rect.center == (651, 425)


def test_omniparser_adapter_normalized_and_pixel() -> None:
    adapter = OmniParserAdapter()
    payload = {
        "parsed_content_list": [
            {"type": "icon", "bbox": [0.1, 0.2, 0.2, 0.3], "content": "Save Disk", "interactivity": True},
            {"type": "text", "bbox": [500, 500, 700, 540], "content": "Invoice #1042", "interactivity": False},
        ]
    }
    elements = adapter.parse_response(payload, image_width=1000, image_height=1000)
    assert len(elements) == 2
    assert elements[0].rect == Rect(left=100, top=200, right=200, bottom=300)
    assert elements[0].label == "Save Disk"
    assert elements[1].interactable is False
    assert elements[1].rect == Rect(left=500, top=500, right=700, bottom=540)


def test_yolo_nms_suppresses_duplicates() -> None:
    detector = YOLODetectorAdapter(conf_threshold=0.3, iou_threshold=0.5)
    detections = [
        {"xyxy": [10, 10, 110, 60], "conf": 0.91, "cls_name": "button"},
        {"xyxy": [14, 12, 112, 62], "conf": 0.72, "cls_name": "button"},
        {"xyxy": [200, 200, 320, 250], "conf": 0.88, "cls_name": "input"},
        {"xyxy": [400, 400, 450, 430], "conf": 0.15, "cls_name": "noise"},
    ]
    kept = detector.parse_detections(detections, image_width=800, image_height=600)
    assert len(kept) == 2
    assert kept[0].confidence == 0.91
    assert kept[1].label == "input"


def test_hybrid_fusion_and_som_overlay(tmp_path) -> None:
    sap_btn = UIElement(
        element_id="sap_save",
        source=ElementSource.SAP_GUI,
        role="GuiButton",
        label="",
        sap_id="wnd[0]/tbar[0]/btn[11]",
        rect=Rect(left=40, top=40, right=160, bottom=80),
        confidence=1.0,
    )
    # Duplicate vision detection overlapping the SAP button
    omni_dup = UIElement(
        element_id="omni_0",
        source=ElementSource.OMNIPARSER,
        role="Icon",
        label="Save Icon",
        rect=Rect(left=42, top=42, right=158, bottom=79),
        confidence=0.94,
    )
    # Standalone vision icon without label, enriched by OCR block
    florence_icon = UIElement(
        element_id="florence_0",
        source=ElementSource.FLORENCE2,
        role="Button",
        label="",
        rect=Rect(left=220, top=40, right=360, bottom=80),
        confidence=0.89,
    )
    ocr_blocks = [
        OCRBlock(text="Execute", rect=Rect(left=245, top=48, right=335, bottom=72), confidence=0.98),
        OCRBlock(text="Doc Header", rect=Rect(left=50, top=140, right=190, bottom=165), confidence=0.95),
    ]

    graph = ScreenFusionEngine().fuse(
        width=640,
        height=360,
        window_title="SAP FB50",
        accessibility_elements=[sap_btn],
        vision_elements=[omni_dup, florence_icon],
        ocr_blocks=ocr_blocks,
    )

    assert len(graph.elements) == 3
    # SAP button kept over duplicate OmniParser box and enriched with label
    assert graph.elements[0].source == ElementSource.SAP_GUI
    assert graph.elements[0].label == "Save Icon"
    # Florence box enriched with OCR text "Execute"
    assert graph.elements[1].text == "Execute"
    # Standalone OCR block promoted
    assert graph.elements[2].source == ElementSource.OCR
    assert graph.elements[2].text == "Doc Header"
    assert [e.som_index for e in graph.elements] == [1, 2, 3]

    img = Image.new("RGB", (640, 360), color=(24, 28, 36))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 160, 80], outline=(100, 200, 255))
    overlay = render_som_overlay(img, graph)
    out = tmp_path / "som.png"
    overlay.save(out)
    assert out.exists() and out.stat().st_size > 1000
