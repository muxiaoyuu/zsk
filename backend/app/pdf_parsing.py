# Extracts physical PDF page blocks with native text or offline CPU OCR and source coordinates.

import math
import re
import struct
import zlib
from base64 import urlsafe_b64encode
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest
from importlib.metadata import distribution
from io import BytesIO
from threading import Lock
from unicodedata import category

import pypdfium2 as pdfium
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .parsing import InvalidDocument, Section
from .settings import Settings

# PDFium is not thread-safe, even for separate documents within the same process.
_pdf_lock = Lock()
_cid = re.compile(r"\(cid:\d+\)", re.IGNORECASE)
# Third-party readers report malformed streams through several built-in exceptions.
_pdf_errors = (
    PyPdfError, pdfium.PdfiumError, ValueError, KeyError, TypeError, IndexError,
    OverflowError, RecursionError, EOFError, OSError, struct.error, zlib.error,
)


@dataclass(frozen=True)
class Block:
    text: str
    bbox: list[float] | None
    confidence: float | None = None


@lru_cache(maxsize=1)
def _ocr_engine(threads: int):
    """Open only the ONNX models and embedded recognition dictionary in the locked wheel."""
    import rapidocr

    wheel_files = {str(entry): entry for entry in distribution("rapidocr").files or ()}
    params = {
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Global.log_level": "warning",
        # Bound the long side, including for panoramic scans.
        "Det.limit_type": "max",
        "Det.limit_side_len": 2000,
    }
    for role, filename in (
        ("Det", "PP-OCRv6_det_small.onnx"),
        ("Cls", "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
        ("Rec", "PP-OCRv6_rec_small.onnx"),
    ):
        entry = wheel_files.get(f"rapidocr/models/{filename}")
        if entry is None or entry.hash is None or not entry.locate().is_file():
            raise InvalidDocument("ocr_models_unavailable")
        # A substituted recognition model may cause RapidOCR to fetch a dictionary.
        # The locked wheel's own model includes its dictionary in ONNX metadata.
        with entry.locate().open("rb") as model:
            digest = file_digest(model, entry.hash.mode).digest()
        if urlsafe_b64encode(digest).decode().rstrip("=") != entry.hash.value:
            raise InvalidDocument("ocr_models_unavailable")
        params[f"{role}.model_path"] = str(entry.locate())
    return rapidocr.RapidOCR(params=params)


def _ocr_blocks(page: pdfium.PdfPage, settings: Settings) -> list[Block] | None:
    """Render one displayed page at bounded resolution and keep RapidOCR's real detection boxes."""
    width, height = page.get_size()
    if not (math.isfinite(width) and math.isfinite(height) and min(width, height) > 0):
        raise InvalidDocument("pdf_render_limit")
    scale = min(settings.pdf_ocr_dpi / 72, math.isqrt(settings.pdf_ocr_max_pixels) / max(width, height))
    if min(width, height) * scale < 1:
        raise InvalidDocument("pdf_render_limit")
    with closing(page.render(scale=scale, limit_image_cache=True)) as bitmap:
        image = bitmap.to_numpy()
        if int(image.min()) == 255:
            return None
        return recognize_blocks(image, settings, "pdf_ocr_failed")


def recognize_blocks(image, settings: Settings, error_code: str) -> list[Block]:
    """Recognize text with the shared offline RapidOCR engine and normalized coordinates."""
    try:
        result = _ocr_engine(settings.pdf_ocr_threads)(image)
    except InvalidDocument:
        raise
    except Exception as exc:
        raise InvalidDocument(error_code) from exc
    if not result.txts:
        return []
    h, w = image.shape[:2]
    blocks = []
    for text, quad, score in zip(result.txts, result.boxes, result.scores, strict=True):
        bbox = [float(quad[:, 0].min()) / w, float(quad[:, 1].min()) / h,
                float(quad[:, 0].max()) / w, float(quad[:, 1].max()) / h]
        if text.strip():
            blocks.append(Block(text.strip(), [max(0.0, min(1.0, value)) for value in bbox], float(score)))
    return blocks


def _readable(text: str) -> bool:
    """Treat unmapped CIDs, private-use characters and decoding artifacts as reasons to OCR."""
    return bool(text.strip()) and not _cid.search(text) and not any(
        ch == "\ufffd" or (category(ch) in {"Cc", "Co", "Cs"} and ch not in "\t\r\n")
        for ch in text
    )


def _native_blocks(text: str, textpage: pdfium.PdfTextPage) -> list[Block]:
    """Map native lines back to real PDF text rectangles in displayed, top-left coordinates."""
    # A virtual square viewport maps crop boxes and page rotation without allocating an image.
    viewport = 100_000
    transform = pdfium.PdfPosConv(textpage.page, (0, 0, viewport, viewport, 0))

    def display_box(rectangles) -> list[float] | None:
        points = []
        for left, bottom, right, top in rectangles:
            points.extend((transform.to_bitmap(left, bottom), transform.to_bitmap(right, top)))
        if not points:
            return None
        x, y = zip(*points)
        return [max(0.0, min(1.0, n / viewport)) for n in (min(x), min(y), max(x), max(y))]

    blocks = []
    cursor = 0
    spans_columns = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        with closing(textpage.search(line, index=cursor, match_case=True)) as search:
            match = search.get_next()
        bbox = None
        if match:
            first_char, char_count = match
            cursor = first_char + char_count
            rectangles = [textpage.get_rect(i) for i in range(textpage.count_rects(*match))]
            bbox = display_box(rectangles)
            left_to_right = sorted(rectangles)
            spans_columns |= any(
                right[0] - left[2] > max(left[3] - left[1], right[3] - right[1])
                for left, right in zip(left_to_right, left_to_right[1:])
            )
        blocks.append(Block(line, bbox))
    # Some PDFs paint right-to-left across multiple columns in one native text line.
    # Only replace that order if the actual positioned rectangles recover all its glyphs.
    if spans_columns or any(b.bbox is None for b in blocks):
        positioned = []
        for index in range(textpage.count_rects()):
            rectangle = textpage.get_rect(index)
            content = textpage.get_text_bounded(*rectangle).strip()
            if content:
                positioned.append(Block(content, display_box([rectangle])))
        if Counter(ch for b in positioned for ch in b.text if not ch.isspace()) == Counter(
            ch for ch in text if not ch.isspace()
        ):
            return positioned
    return blocks


def _reading_order(blocks: list[Block]) -> list[Block]:
    """Read separated columns left to right and each column from top to bottom."""
    if len(blocks) < 2 or any(block.bbox is None for block in blocks):
        return blocks
    columns: list[list[Block]] = []
    right = -1.0
    for block in sorted(blocks, key=lambda item: item.bbox[0]):
        if block.bbox[0] > right:
            columns.append([])
        columns[-1].append(block)
        right = max(right, block.bbox[2])
    # Indented, non-overlapping paragraphs down a single page are still one column.
    if any(
        max(block.bbox[3] for block in left) <= min(block.bbox[1] for block in right_column)
        or max(block.bbox[3] for block in right_column) <= min(block.bbox[1] for block in left)
        for left, right_column in zip(columns, columns[1:])
    ):
        columns = [blocks]
    return [block for column in columns for block in sorted(column, key=lambda b: (b.bbox[1], b.bbox[0]))]


def _page_blocks(native_page, page: pdfium.PdfPage, settings: Settings) -> list[Block]:
    """Prefer the native text layer, retry problematic glyph mappings, and OCR difficult pages."""
    with closing(page.get_textpage()) as textpage:
        try:
            text = native_page.extract_text()
        except _pdf_errors:
            text = ""
        if not _readable(text):
            text = textpage.get_text_bounded()
        readable = _readable(text)
        if readable:
            sparse = sum(not ch.isspace() for ch in text) < settings.pdf_ocr_min_chars
            if not sparse or not any(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])):
                return _native_blocks(text, textpage)
        elif not any(page.get_objects()):
            return []
        blocks = _ocr_blocks(page, settings)
        if blocks:
            return blocks
        if readable:
            return _native_blocks(text, textpage)
        if blocks is None:
            return []
        raise InvalidDocument("pdf_no_readable_text")


def parse_pdf(data: bytes, settings: Settings) -> list[Section]:
    """Parse each original physical page and keep OCR/native blocks separately citable."""
    sections = []
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise InvalidDocument("encrypted_pdf")
        with _pdf_lock, pdfium.PdfDocument(data) as pdf:
            if len(pdf) > settings.pdf_max_pages:
                raise InvalidDocument("pdf_too_many_pages")
            if len(reader.pages) != len(pdf):
                raise InvalidDocument("invalid_pdf")
            for index in range(len(pdf)):
                with closing(pdf[index]) as page:
                    blocks = _page_blocks(reader.pages[index], page, settings)
                label = pdf.get_page_label(index) or None
                for line, block in enumerate(_reading_order(blocks), 1):
                    locator = {
                        "page_no": index + 1, "page_label": label, "block_id": f"p{index+1}-b{line}",
                        "source_type": "pdf_text" if block.confidence is None else "pdf_ocr",
                    }
                    if block.bbox is not None:
                        locator["bbox"] = block.bbox
                    if block.confidence is not None:
                        locator["ocr_confidence"] = block.confidence
                    sections.append(Section(block.text, None, line, locator))
    except InvalidDocument:
        raise
    except _pdf_errors as exc:
        raise InvalidDocument("invalid_pdf") from exc
    if not sections:
        raise InvalidDocument("pdf_no_readable_text")
    return sections
