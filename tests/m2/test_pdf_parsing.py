# Verifies native extraction and real offline OCR against a generated mixed PDF.

import sys
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.parsing import InvalidDocument
from app.pdf_parsing import _ocr_engine, parse_pdf
from app.settings import Settings


def _native_writer(operators: bytes) -> PdfWriter:
    """Write a text layer with known coordinates and a standard PDF built-in font."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=440, height=200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data(operators)
    page.replace_contents(stream)
    return writer


def mixed_pdf() -> bytes:
    """Create an in-memory native page and an image-only page, with distinct PDF labels."""
    writer = _native_writer(b"BT /F1 12 Tf 15 160 Td (The native record is stored for ninety days.) Tj ET")
    raster = Image.new("RGB", (850, 250), "white")
    ImageDraw.Draw(raster).text(
        (45, 70), "Scan archive 90 days", fill="black", font=ImageFont.load_default(size=56),
    )
    image_pdf = BytesIO()
    raster.save(image_pdf, format="PDF", resolution=132)
    writer.append(PdfReader(image_pdf))
    writer.set_page_label(0, 0, prefix="Front")
    writer.set_page_label(1, 1, prefix="B")
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


class PDFParsingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings.model_construct()

    def test_mixed_pdf_keeps_physical_pages_labels_and_real_ocr_boxes_offline(self) -> None:
        """Read native text and recognize the second page with the installed CPU weights."""
        _ocr_engine.cache_clear()
        with patch("rapidocr.utils.download_file.DownloadFile.run", side_effect=AssertionError("download")):
            sections = parse_pdf(mixed_pdf(), self.settings)
        self.assertEqual([s.locator["source_type"] for s in sections], ["pdf_text", "pdf_ocr"])
        native, scan = sections
        self.assertEqual(native.text, "The native record is stored for ninety days.")
        self.assertEqual((native.locator["page_no"], native.locator["page_label"]), (1, "Front"))
        self.assertEqual(scan.text.casefold().replace(" ", ""), "scanarchive90days")
        self.assertEqual((scan.locator["page_no"], scan.locator["page_label"]), (2, "B"))
        self.assertEqual((native.line_start, scan.line_start), (1, 1))
        self.assertGreater(scan.locator["ocr_confidence"], 0.5)
        for section in sections:
            left, top, right, bottom = section.locator["bbox"]
            self.assertTrue(0 <= left < right <= 1 and 0 <= top < bottom <= 1)

    def test_pdf_page_limit_rejects_before_ocr(self) -> None:
        with self.assertRaisesRegex(InvalidDocument, "^pdf_too_many_pages$"):
            parse_pdf(mixed_pdf(), self.settings.model_copy(update={"pdf_max_pages": 1}))

    def test_two_columns_use_physical_layout_and_rotated_coordinates(self) -> None:
        writer = _native_writer(
            b"BT /F1 12 Tf 215 160 Td (Right first.) Tj ET BT /F1 12 Tf 15 160 Td (Left first.) Tj ET "
            b"BT /F1 12 Tf 215 130 Td (Right second.) Tj ET BT /F1 12 Tf 15 130 Td (Left second.) Tj ET"
        )
        output = BytesIO()
        writer.write(output)
        sections = parse_pdf(output.getvalue(), self.settings)
        self.assertEqual([s.text for s in sections], ["Left first.", "Left second.", "Right first.", "Right second."])
        self.assertEqual([s.line_start for s in sections], [1, 2, 3, 4])
        self.assertLess(sections[1].locator["bbox"][2], sections[2].locator["bbox"][0])
        writer.pages[0].rotate(90)
        output = BytesIO()
        writer.write(output)
        rotated = next(s for s in parse_pdf(output.getvalue(), self.settings) if s.text == "Left first.")
        left, top, right, bottom = sections[0].locator["bbox"]
        for expected, actual in zip((1 - bottom, left, 1 - top, right), rotated.locator["bbox"], strict=True):
            self.assertAlmostEqual(expected, actual, places=3)

    def test_scan_failure_cannot_publish_only_the_native_page(self) -> None:
        for output, code in [(RuntimeError("bad inference"), "pdf_ocr_failed"),
                             (SimpleNamespace(txts=None), "pdf_no_readable_text")]:
            with self.subTest(code=code), patch("app.pdf_parsing._ocr_engine") as factory:
                if isinstance(output, Exception):
                    factory.return_value.side_effect = output
                else:
                    factory.return_value.return_value = output
                with self.assertRaisesRegex(InvalidDocument, f"^{code}$"):
                    parse_pdf(mixed_pdf(), self.settings)

    def test_encrypted_and_blank_pdf_report_parse_errors(self) -> None:
        with self.assertRaisesRegex(InvalidDocument, "^invalid_pdf$"):
            parse_pdf(b"%PDF-1.7\ntruncated", self.settings)
        writer = PdfWriter()
        writer.add_blank_page(width=320, height=200)
        for encrypted, expected in [(False, "pdf_no_readable_text"), (True, "encrypted_pdf")]:
            if encrypted:
                writer.encrypt("example")
            result = BytesIO()
            writer.write(result)
            with self.subTest(error=expected), self.assertRaisesRegex(InvalidDocument, f"^{expected}$"):
                parse_pdf(result.getvalue(), self.settings)
