# Keeps PDF reading order and maps chunk or quotation lines back to original page blocks.

from collections.abc import Iterator
from itertools import groupby

from .parsing import Section


def _pdf_page(section: Section) -> tuple | None:
    locator = section.locator
    if locator and locator["source_type"] in ("pdf_text", "pdf_ocr"):
        return locator["page_no"], locator["source_type"]
    return None


def join_page_lines(sections: list[Section]) -> Iterator[Section]:
    """Let the existing splitter pack adjacent PDF lines without crossing a physical page."""
    for page, group in groupby(sections, key=_pdf_page):
        if page is None:
            yield from group
            continue
        lines = list(group)
        first = lines[0]
        yield Section(
            "\n".join(line.text for line in lines), first.heading, first.line_start,
            {"line_start": first.line_start, "blocks": [line.locator for line in lines]},
        )


def source_location(locator: dict | None, first: int, last: int) -> dict | None:
    """Select the exact page blocks intersecting the requested inclusive source lines."""
    if not locator or "blocks" not in locator:
        return locator
    offset = locator["line_start"]
    blocks = locator["blocks"][first - offset:last - offset + 1]
    if len(blocks) == 1:
        return blocks[0]
    result = {
        "source_type": blocks[0]["source_type"], "page_no": blocks[0]["page_no"],
        "page_label": blocks[0]["page_label"], "line_start": first, "blocks": blocks,
    }
    if all("bbox" in block for block in blocks):
        boxes = [block["bbox"] for block in blocks]
        result["bbox"] = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                          max(b[2] for b in boxes), max(b[3] for b in boxes)]
    if "ocr_confidence" in blocks[0]:
        result["ocr_confidence"] = min(block["ocr_confidence"] for block in blocks)
    return result
