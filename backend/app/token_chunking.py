# Cuts Unicode-safe excerpts by the pinned token budget and preserves their source coordinates.

import re
from array import array
from bisect import bisect_left, bisect_right
from itertools import accumulate

from .chunk_profile import ChunkParameters
from .chunk_tokens import local_tokenizer
from .chunking import BOUNDARY, TextChunk
from .parsing import InvalidDocument, Section
from .source_locations import source_location

PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n+")
LINE_BREAK = re.compile(r"\n")


def boundaries(text: str, rule: str) -> list[list[int]]:
    """Order preferred cut locations by the selected rule."""
    patterns = {
        "headings": (LINE_BREAK,),
        "paragraphs": (PARAGRAPH_BREAK, BOUNDARY),
        "heading_paragraph": (PARAGRAPH_BREAK, BOUNDARY),
    }.get(rule, (PARAGRAPH_BREAK, LINE_BREAK, BOUNDARY))
    return [[match.end() for match in pattern.finditer(text)] for pattern in patterns]


def split_token_sections(
    sections: list[Section], params: ChunkParameters, max_chunks: int, semantic_breaks: dict[int, list[int]],
) -> list[TextChunk]:
    """Measure each emitted excerpt independently and limit overlap using the same tokenizer."""
    tokenizer = local_tokenizer()
    chunks: list[TextChunk] = []
    for index, section in enumerate(sections):
        source = section.text
        characters = array("I", accumulate((len(char.encode()) for char in source), initial=0))
        token_bytes = array("I", accumulate(
            map(len, tokenizer.decode_tokens_bytes(tokenizer.encode_ordinary(source))), initial=0,
        ))
        lines = [match.end() for match in LINE_BREAK.finditer(source)]
        preferred = boundaries(source, params.rule)
        semantic = semantic_breaks.get(index, [])
        start = 0
        while start < len(source):
            start_token = bisect_right(token_bytes, characters[start]) - 1
            upper_token = min(start_token + params.size_tokens, len(token_bytes) - 1)
            end = bisect_right(characters, token_bytes[upper_token]) - 1
            beyond_overlap = min(start_token + params.overlap_tokens, upper_token)
            first_semantic = bisect_right(semantic, bisect_right(characters, token_bytes[beyond_overlap]) - 1)
            if first_semantic < len(semantic) and semantic[first_semantic] <= end:
                end = semantic[first_semantic]
            elif end < len(source):
                floor = min(start_token + max(params.overlap_tokens, params.size_tokens // 2), upper_token)
                for group in preferred:
                    prior = bisect_right(group, end) - 1
                    if prior >= 0 and characters[group[prior]] > token_bytes[floor]:
                        end = group[prior]
                        break
            count = len(tokenizer.encode_ordinary(source[start:end]))
            while count > params.size_tokens:
                end -= 1
                count = len(tokenizer.encode_ordinary(source[start:end]))
            excerpt = source[start:end]
            if excerpt.strip():
                first = section.line_start + bisect_right(lines, start)
                last = section.line_start + bisect_right(lines, end - 1)
                chunks.append(TextChunk(excerpt, section.heading, first, last,
                                        source_location(section.locator, first, last), count))
                if len(chunks) > max_chunks:
                    raise InvalidDocument("too_many_chunks")
            if end == len(source):
                break
            if params.overlap_tokens == 0:
                start = end
                continue
            end_token = bisect_right(token_bytes, characters[end]) - 1
            overlap_from = token_bytes[max(start_token, end_token - params.overlap_tokens)]
            following = max(start + 1, bisect_left(characters, overlap_from))
            while len(tokenizer.encode_ordinary(source[following:end])) > params.overlap_tokens:
                following += 1
            start = following
    if not chunks:
        raise InvalidDocument("invalid_or_empty_text")
    return chunks
