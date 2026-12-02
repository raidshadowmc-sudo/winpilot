"""Image preprocessing and pluggable OCR engines (Windows WinRT OCR & Tesseract)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageEnhance, ImageOps

from winpilot.models import OCRBlock, Rect

try:
    import pytesseract  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional runtime dependency
    pytesseract = None


def preprocess_for_ocr(image: Image.Image, *, upscale: float = 2.0, contrast: float = 1.6) -> Image.Image:
    """Enhance small desktop UI fonts for higher OCR recall."""
    gray = ImageOps.grayscale(image)
    if contrast != 1.0:
        gray = ImageEnhance.Contrast(gray).enhance(contrast)
    if upscale != 1.0:
        new_size = (max(1, int(round(gray.width * upscale))), max(1, int(round(gray.height * upscale))))
        gray = gray.resize(new_size, Image.Resampling.LANCZOS)
    return gray


class OCRBackend(Protocol):
    """Protocol implemented by all OCR providers."""

    def recognize(self, image: Image.Image, *, language: str = "en") -> list[OCRBlock]:
        ...


class TesseractOCRBackend:
    """Tesseract OCR adapter using pytesseract word-level bounding boxes."""

    def __init__(self, *, tesseract_cmd: str | None = None, psm: int = 6) -> None:
        if tesseract_cmd and pytesseract is not None:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        self.psm = psm

    def recognize(self, image: Image.Image, *, language: str = "en") -> list[OCRBlock]:
        if pytesseract is None:
            raise RuntimeError("pytesseract is not installed. Install `winpilot[vision]`.")
        lang_map = {"en": "eng", "ru": "rus", "de": "deu"}
        tess_lang = lang_map.get(language.lower(), language)
        scale = 2.0
        prepped = preprocess_for_ocr(image, upscale=scale)
        data = pytesseract.image_to_data(
            prepped,
            lang=tess_lang,
            config=f"--psm {self.psm}",
            output_type=pytesseract.Output.DICT,
        )
        blocks: list[OCRBlock] = []
        count = len(data.get("text", []))
        for idx in range(count):
            text = (data["text"][idx] or "").strip()
            if not text:
                continue
            conf_raw = float(data["conf"][idx])
            if conf_raw < 0:
                continue
            left = int(round(data["left"][idx] / scale))
            top = int(round(data["top"][idx] / scale))
            width = int(round(data["width"][idx] / scale))
            height = int(round(data["height"][idx] / scale))
            blocks.append(
                OCRBlock(
                    text=text,
                    rect=Rect(
                        left=max(0, left),
                        top=max(0, top),
                        right=max(0, left + width),
                        bottom=max(0, top + height),
                    ),
                    confidence=min(1.0, max(0.0, conf_raw / 100.0)),
                    language=language,
                )
            )
        return blocks


_WINRT_OCR_PS = r"""
param([string]$ImgPath, [string]$LangTag)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-Async($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$file = Await-Async ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await-Async ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await-Async ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await-Async ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$lang = [Windows.Globalization.Language]::new($LangTag)
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
$result = Await-Async ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

$words = foreach ($line in $result.Lines) {
    foreach ($w in $line.Words) {
        [PSCustomObject]@{
            text = $w.Text
            left = [int][Math]::Round($w.BoundingRect.X)
            top = [int][Math]::Round($w.BoundingRect.Y)
            width = [int][Math]::Round($w.BoundingRect.Width)
            height = [int][Math]::Round($w.BoundingRect.Height)
        }
    }
}
@($words) | ConvertTo-Json -Compress
"""


class WindowsWinRTOCRBackend:
    """Zero-dependency Windows 10/11 OCR via built-in Windows.Media.Ocr API."""

    def recognize(self, image: Image.Image, *, language: str = "en-US") -> list[OCRBlock]:
        if sys.platform != "win32":
            raise RuntimeError("WindowsWinRTOCRBackend requires Windows 10/11.")

        scale = 2.0
        prepped = preprocess_for_ocr(image, upscale=scale, contrast=1.35).convert("RGB")
        tmp_img: str | None = None
        tmp_ps1: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp_img = tf.name
            with tempfile.NamedTemporaryFile(
                suffix=".ps1", mode="w", encoding="utf-8", delete=False
            ) as pf:
                pf.write(_WINRT_OCR_PS)
                tmp_ps1 = pf.name
            prepped.save(tmp_img, format="PNG")

            lang_tag = "en-US" if language.lower() in {"en", "eng"} else language
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    tmp_ps1,
                    "-ImgPath",
                    tmp_img,
                    "-LangTag",
                    lang_tag,
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Windows OCR failed: {proc.stderr.strip()}")
            raw = proc.stdout.strip()
            if not raw or raw == "null":
                return []
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed = [parsed]
            blocks: list[OCRBlock] = []
            for item in parsed:
                text = str(item.get("text", "")).strip()
                if not text:
                    continue
                left = int(round(item["left"] / scale))
                top = int(round(item["top"] / scale))
                w = int(round(item["width"] / scale))
                h = int(round(item["height"] / scale))
                blocks.append(
                    OCRBlock(
                        text=text,
                        rect=Rect(
                            left=max(0, left),
                            top=max(0, top),
                            right=max(1, left + w),
                            bottom=max(1, top + h),
                        ),
                        confidence=0.95,
                        language=language,
                    )
                )
            return blocks
        finally:
            if tmp_img and os.path.exists(tmp_img):
                Path(tmp_img).unlink(missing_ok=True)
            if tmp_ps1 and os.path.exists(tmp_ps1):
                Path(tmp_ps1).unlink(missing_ok=True)


class MockOCRBackend:
    """Deterministic OCR provider for unit tests and replay fixtures."""

    def __init__(self, blocks: list[OCRBlock] | None = None) -> None:
        self.blocks = blocks or []

    def recognize(self, image: Image.Image, *, language: str = "en") -> list[OCRBlock]:
        del image, language
        return list(self.blocks)
