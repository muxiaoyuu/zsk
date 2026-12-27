# Reads Word body paragraphs and tables in source order and assigns logical locations.

import zlib
from collections.abc import Iterator
from io import BytesIO
from itertools import count
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.document import Document as WordDocument
from docx.exceptions import PythonDocxError
from docx.opc.exceptions import OpcError
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from lxml.etree import LxmlError

from .parsing import InvalidDocument, Section
from .settings import Settings


def _heading_level(paragraph: Paragraph) -> int | None:
    """Read the effective Word outline level, including inherited and localized styles."""
    element = paragraph._p
    style = paragraph.style
    seen = set()
    while True:
        values = element.xpath("w:pPr/w:outlineLvl/@w:val")
        if values:
            level = int(values[0])
            return level if 0 <= level <= 8 else None
        if style is None or style.style_id in seen:
            return None
        seen.add(style.style_id)
        element, style = style.element, style.base_style


def _paragraphs(
    container: WordDocument | _Cell,
    table_numbers: Iterator[int],
    cell_location: dict[str, int] | None = None,
) -> Iterator[tuple[Paragraph, dict[str, int] | None]]:
    """Visit each original table cell once, including cells of nested tables."""
    for block in container.iter_inner_content():
        if isinstance(block, Paragraph):
            yield block, cell_location
        elif isinstance(block, Table):
            table_number = next(table_numbers)
            for row_number, row in enumerate(block.rows, 1):
                column = 1 + row.grid_cols_before
                # row.cells repeats horizontally and vertically merged cells.
                for cell_xml in row._tr.tc_lst:
                    if cell_xml.vMerge != "continue":
                        location = {"table": table_number, "row": row_number, "column": column}
                        yield from _paragraphs(_Cell(cell_xml, block), table_numbers, location)
                    column += cell_xml.grid_span


def parse_docx(data: bytes, settings: Settings) -> list[Section]:
    """Bound package expansion and anchor readable Word content to paragraphs and cells."""
    stream = BytesIO(data)
    sections: list[Section] = []
    headings: list[tuple[int, str]] = []
    line = 1
    try:
        with ZipFile(stream) as archive:
            parts = archive.infolist()
            if sum(part.file_size for part in parts) > settings.docx_max_expanded_bytes:
                raise InvalidDocument("docx_expansion_limit")
            if any(part.flag_bits & 1 for part in parts):
                raise InvalidDocument("invalid_docx")
        stream.seek(0)
        document = Document(stream)
        for number, (paragraph, cell) in enumerate(_paragraphs(document, count(1)), 1):
            text = paragraph.text
            start = line
            line += 1 + text.count("\n")
            if not text.strip():
                continue
            if cell is None and (level := _heading_level(paragraph)) is not None:
                headings = [(depth, title) for depth, title in headings if depth < level]
                headings.append((level, text.strip()))
            locator = {
                "source_type": "docx_cell" if cell else "docx_paragraph",
                "paragraph_id": f"p{number}",
                **(cell or {}),
            }
            if word_id := paragraph._p.get(qn("w14:paraId")):
                locator["word_paragraph_id"] = word_id
            heading = " / ".join(title for _, title in headings) or None
            sections.append(Section(text, heading, start, locator))
            if len(sections) > settings.max_chunks:
                raise InvalidDocument("too_many_chunks")
    except InvalidDocument:
        raise
    except (
        BadZipFile, zlib.error, EOFError, OpcError, PythonDocxError, LxmlError,
        KeyError, IndexError, AttributeError, TypeError, ValueError, RuntimeError, OSError,
    ) as exc:
        raise InvalidDocument("invalid_docx") from exc
    if not sections:
        raise InvalidDocument("invalid_or_empty_text")
    return sections
