# Loads the pinned CL100K tokenizer entirely from a checked local vocabulary.

from base64 import b64decode
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .parsing import InvalidDocument

TOKENIZER_ID = "cl100k_base_v1"
VOCABULARY_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
VOCABULARY_PATH = Path(__file__).resolve().parents[1] / "assets" / "tokenizers" / "cl100k_base.tiktoken"
# CL100K pre-tokenization pattern from openai/tiktoken 0.12.0, MIT.
PATTERN = (r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+|"
           r" ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s")


@lru_cache(maxsize=1)
def local_tokenizer():
    """Verify and load the bundled ordinary-text ranks without invoking a remote loader."""
    try:
        from tiktoken import Encoding

        payload = VOCABULARY_PATH.read_bytes()
    except (OSError, ImportError) as exc:
        raise InvalidDocument("chunk_tokenizer_unavailable") from exc
    if sha256(payload).hexdigest() != VOCABULARY_SHA256:
        raise InvalidDocument("chunk_tokenizer_unavailable")
    ranks = {b64decode(token): int(rank) for line in payload.splitlines()
             for token, rank in (line.split(),)}
    return Encoding(TOKENIZER_ID, pat_str=PATTERN, mergeable_ranks=ranks, special_tokens={})
