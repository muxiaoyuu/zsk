# Extracts OOXML spreadsheets and presentations while preserving original workbook and slide anchors.

from io import BytesIO
from zipfile import BadZipFile, ZipFile

from .parsing import InvalidDocument, Section
from .settings import Settings


def validate_package(data: bytes, part: str, settings: Settings) -> None:
    """Reject unexpected, encrypted or oversized ZIP packages before library parsing."""
    with ZipFile(BytesIO(data)) as archive:
        files = archive.infolist()
        names = {entry.filename for entry in files}
        if part not in names or len(names) != len(files) or any(entry.flag_bits & 1 for entry in files):
            raise InvalidDocument("invalid_office_file")
        if sum(entry.file_size for entry in files) > settings.docx_max_expanded_bytes:
            raise InvalidDocument("office_expansion_limit")


def parse_xlsx(data: bytes, settings: Settings) -> list[Section]:
    """Read workbook values without evaluating formulas or resolving external links."""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    result: list[Section] = []
    try:
        validate_package(data, "xl/workbook.xml", settings)
        cached = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            formulas = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
            try:
                for sheet in cached.worksheets:
                    if sheet.max_column and sheet.max_column > settings.xlsx_max_columns:
                        raise InvalidDocument("xlsx_column_limit")
                    if sheet.max_row and sheet.max_row > settings.xlsx_max_rows:
                        raise InvalidDocument("xlsx_row_limit")
                    cached_rows = sheet.iter_rows(max_row=settings.xlsx_max_rows + 1, max_col=settings.xlsx_max_columns + 1)
                    formula_rows = formulas[sheet.title].iter_rows(
                        max_row=settings.xlsx_max_rows + 1, max_col=settings.xlsx_max_columns + 1,
                    )
                    headers: dict[int, str] = {}
                    for number, (values, raw) in enumerate(zip(cached_rows, formula_rows), 1):
                        fields = []
                        columns: list[int] = []
                        cached_columns: list[str] = []
                        first_content_row = not headers
                        for col, (cell, formula) in enumerate(zip(values, raw), 1):
                            is_formula = formula.data_type == "f"
                            if cell.value is None and not is_formula:
                                continue
                            if number > settings.xlsx_max_rows or col > settings.xlsx_max_columns:
                                raise InvalidDocument("xlsx_row_limit" if number > settings.xlsx_max_rows else "xlsx_column_limit")
                            letter = get_column_letter(col)
                            value = "公式无缓存值" if cell.value is None else " ".join(str(cell.value).split())
                            if not value:
                                continue
                            label = headers.get(col, letter)
                            fields.append(f"{label}: {value}")
                            columns.append(col)
                            if is_formula and cell.value is not None:
                                cached_columns.append(letter)
                            if first_content_row and not is_formula:
                                headers[col] = value[:80]
                        if fields:
                            result.append(Section(" | ".join(fields), sheet.title, number, {
                                "source_type": "xlsx_row", "sheet": sheet.title, "row": number,
                                "column_start": get_column_letter(columns[0]), "column_end": get_column_letter(columns[-1]),
                                "formula_cache_columns": cached_columns,
                            }))
                            if len(result) > settings.max_chunks:
                                raise InvalidDocument("too_many_chunks")
                        if number >= (sheet.max_row or settings.xlsx_max_rows + 1):
                            break
            finally:
                formulas.close()
        finally:
            cached.close()
    except InvalidDocument:
        raise
    except (BadZipFile, ValueError, TypeError, KeyError, OSError, SyntaxError) as exc:
        raise InvalidDocument("invalid_xlsx") from exc
    if not result:
        raise InvalidDocument("invalid_or_empty_text")
    return result


def parse_pptx(data: bytes, settings: Settings) -> list[Section]:
    """Extract shape and table text with one-based slide numbers and per-slide line anchors."""
    from pptx import Presentation
    from pptx.exc import PythonPptxError
    from lxml.etree import LxmlError

    result: list[Section] = []
    try:
        validate_package(data, "ppt/presentation.xml", settings)
        deck = Presentation(BytesIO(data))
        if len(deck.slides) > settings.pdf_max_pages:
            raise InvalidDocument("pptx_slide_limit")

        def shapes_in_order(shapes):
            for shape in shapes:
                yield shape
                if hasattr(shape, "shapes"):
                    yield from shapes_in_order(shape.shapes)

        for number, slide in enumerate(deck.slides, 1):
            title = slide.shapes.title
            heading = title.text.strip() if title and title.has_text_frame else None
            line = 1
            for shape in shapes_in_order(slide.shapes):
                paragraphs = []
                if shape.has_text_frame:
                    paragraphs.extend((p.text, {}) for p in shape.text_frame.paragraphs)
                if shape.has_table:
                    paragraphs.extend((cell.text, {"row": row, "column": col})
                                      for row, cells in enumerate(shape.table.rows, 1)
                                      for col, cell in enumerate(cells.cells, 1) if not cell.is_spanned)
                for ordinal, (text, cell) in enumerate(paragraphs, 1):
                    normalized = text.replace("\v", "\n").replace("\r", "\n")
                    if not normalized.strip():
                        continue
                    result.append(Section(normalized, heading, line, {
                        "source_type": "pptx_text", "slide_no": number, "shape_id": shape.shape_id,
                        "paragraph": ordinal, **cell,
                    }))
                    line += 1 + normalized.count("\n")
                    if len(result) > settings.max_chunks:
                        raise InvalidDocument("too_many_chunks")
    except InvalidDocument:
        raise
    except (BadZipFile, PythonPptxError, LxmlError, ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        raise InvalidDocument("invalid_pptx") from exc
    if not result:
        raise InvalidDocument("invalid_or_empty_text")
    return result
