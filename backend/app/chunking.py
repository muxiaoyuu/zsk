# Splits normalized sections into bounded excerpts while keeping source anchors.

import re
from bisect import bisect_right
from dataclasses import dataclass

from .parsing import InvalidDocument, Section
from .source_locations import join_page_lines, source_location

BOUNDARY = re.compile(r"\n\n|\n|[。！？；.!?;][ \t]*")


@dataclass(frozen=True, slots=True)
class TextChunk:
    text: str
    heading: str | None
    line_start: int
    line_end: int
    locator: dict | None = None
    token_count: int | None = None


def split_sections(
    sections: list[Section], size: int, overlap: int, max_chunks: int, *, rule: str = "recursive",
) -> list[TextChunk]:
    """Use a conservative UTF-8 byte budget and prefer paragraph and sentence splits."""
    chunks: list[TextChunk] = []
    for section in join_page_lines(sections):
        offsets = [0]
        for character in section.text:
            offsets.append(offsets[-1] + len(character.encode("utf-8")))
        line_starts = [match.end() for match in re.finditer("\n", section.text)]
        boundaries = [match.end() for match in BOUNDARY.finditer(section.text)]
        paragraphs = [match.end() for match in re.finditer(r"\n[ \t]*\n+", section.text)] if rule == "heading_paragraph" else []
        start = 0
        while start < len(section.text):
            end = bisect_right(offsets, offsets[start] + size) - 1
            if end < len(section.text):
                para_index = bisect_right(paragraphs, end) - 1
                if para_index >= 0 and offsets[paragraphs[para_index]] - offsets[start] > overlap:
                    end = paragraphs[para_index]
                else:
                    boundary_index = bisect_right(boundaries, end) - 1
                    if boundary_index >= 0 and offsets[boundaries[boundary_index]] - offsets[start] > max(overlap, size // 2):
                        end = boundaries[boundary_index]
            excerpt = section.text[start:end]
            if excerpt.strip():
                first = section.line_start + bisect_right(line_starts, start)
                last = section.line_start + bisect_right(line_starts, end - 1)
                chunks.append(TextChunk(
                    excerpt, section.heading, first, last, source_location(section.locator, first, last),
                ))
                if len(chunks) > max_chunks:
                    raise InvalidDocument("too_many_chunks")
            if end == len(section.text):
                break
            start = max(start + 1, bisect_right(offsets, offsets[end] - overlap) - 1)
    if not chunks:
        raise InvalidDocument("invalid_or_empty_text")
    return chunks
