# Checks verbatim quotation and line validation independently of the model's summary.

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app.acl import Evidence
from app.citations import Passage, verify_claims
from app.model_runtime import Claim
from app.models import Chunk

TEXT = "检查项目说明\nBATT-3A629E3F 规程：动力电池每隔 90 天检查一次。\n记录巡检结果。"
QUOTE = "BATT-3A629E3F 规程：动力电池每隔 90 天检查一次。"
SUMMARY = "动力电池每隔 90 天检查一次。"


class CitationVerification(unittest.TestCase):
    def validate(self, quote, *, text=TEXT, packed_text=None, evidence_id="battery"):
        chunk = Chunk(id="battery", text=text, line_start=41)
        evidence = {"battery": Evidence(chunk, "battery.txt"), "not-packed": Evidence(chunk, "other.txt")}
        return verify_claims(
            [Claim(claim=SUMMARY, short_quote=quote, evidence_id=evidence_id)],
            [Passage("battery", "battery.txt", text if packed_text is None else packed_text)],
            evidence,
        )

    def test_summary_can_differ_from_unique_verbatim_quote_and_preserves_line_numbers(self):
        self.assertEqual(self.validate(QUOTE + "\n记录巡检结果。"), [{
            "chunk_id": "battery", "quote": QUOTE + "\n记录巡检结果。", "line_start": 42, "line_end": 43,
        }])

    def test_invalid_missing_repeated_and_unpacked_quotes_are_rejected(self):
        self.assertFalse(self.validate("动力电池每隔 80 天检查一次。"))
        self.assertFalse(self.validate(" "))
        self.assertFalse(self.validate(QUOTE, text=TEXT + "\n" + QUOTE))
        self.assertFalse(self.validate(QUOTE, text=TEXT + "\n" + QUOTE, packed_text=TEXT))
        self.assertFalse(self.validate(QUOTE, evidence_id="not-packed"))

    def test_identical_quotes_from_multiple_chunks_are_published_once(self):
        passages = [Passage(key, key + ".txt", TEXT) for key in ("first", "second")]
        evidence = {row.evidence_id: Evidence(Chunk(id=row.evidence_id, text=TEXT, line_start=41), row.filename)
                    for row in passages}
        claims = [Claim(claim=SUMMARY, short_quote=QUOTE, evidence_id=row.evidence_id) for row in passages]
        self.assertEqual([row["chunk_id"] for row in verify_claims(claims, passages, evidence)], ["first"])
