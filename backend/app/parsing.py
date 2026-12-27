# Dispatches supported uploads and preserves normalized source coordinates.

import re
from dataclasses import dataclass
from io import StringIO

from .settings import Settings

FORMATS = {
    ".txt": "txt", ".md": "markdown", ".markdown": "markdown", ".pdf": "pdf", ".docx": "docx",
    ".xlsx": "xlsx", ".pptx": "pptx", ".png": "image", ".jpg": "image", ".jpeg": "image",
}
LEGACY_FORMATS = {".doc", ".wps", ".xls", ".ppt"}
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class InvalidDocument(ValueError):
    """The source cannot be processed as the declared document format."""


@dataclass(frozen=True, slots=True)
class Section:
    text: str
    heading: str | None
    line_start: int
    locator: dict | None = None


def parse_document(data: bytes, kind: str, settings: Settings) -> list[Section]:
    """Produce sections with one physical page block or Word paragraph per source anchor."""
    if kind == "pdf":
        from .pdf_parsing import parse_pdf

        return parse_pdf(data, settings)
    if kind == "docx":
        from .docx_parsing import parse_docx

        return parse_docx(data, settings)
    if kind in ("xlsx", "pptx"):
        from .office_parsing import parse_pptx, parse_xlsx

        return (parse_xlsx if kind == "xlsx" else parse_pptx)(data, settings)
    if kind == "image":
        from .image_parsing import parse_image

        return parse_image(data, settings)
    return parse_sections(decode_document(data), kind)


def decode_document(data: bytes) -> str:
    """Decode BOM-tagged Unicode, UTF-8 or GB18030 and normalize line endings."""
    if data.startswith(b"%PDF-"):
        raise InvalidDocument("unsupported_format")
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeError:
            continue
        if text.strip() and not CONTROL.search(text):
            return text.replace("\r\n", "\n").replace("\r", "\n")
    raise InvalidDocument("invalid_or_empty_text")


def parse_sections(text: str, kind: str) -> list[Section]:
    """Group Markdown by heading hierarchy and keep text within fenced code unchanged."""
    if kind == "txt":
        return [Section(text, None, 1)]
    if kind != "markdown":
        raise InvalidDocument("unsupported_format")

    sections: list[Section] = []
    headings: list[tuple[int, str]] = []
    lines: list[str] = []
    start_line = 1
    fence: str | None = None
    for number, line in enumerate(StringIO(text), 1):
        fence_match = FENCE.match(line)
        if fence_match:
            marker, suffix = fence_match.groups()
            if fence is None:
                fence = marker
            elif marker.startswith(fence) and not suffix.strip():
                fence = None
        elif fence is None and (heading_match := HEADING.match(line)):
            if lines:
                sections.append(Section("".join(lines), " / ".join(title for _, title in headings) or None, start_line))
            level = len(heading_match[1])
            headings = [(depth, title) for depth, title in headings if depth < level]
            headings.append((level, re.sub(r"[ \t]+#+\s*$", "", heading_match[2]).strip()))
            lines = []
            start_line = number
        lines.append(line)
    if lines:
        sections.append(Section("".join(lines), " / ".join(title for _, title in headings) or None, start_line))
    return sections
