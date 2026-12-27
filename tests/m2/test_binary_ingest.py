# Exercises binary uploads, the real worker and source readback with isolated search and chat.

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import TestModels

from app.chunking import split_sections
from app.model_runtime import Claim
from app.parsing import Section
from app.source_locations import source_location

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ELECTRONIC = "Electronic records are kept for 30 days."
PAPER = "纸质档案保留 90 天。"
OFFICE = "巡检记录由设备部归档。"
TIRE = "前轮胎压应保持在 240 kPa。"


class FixtureModel(TestModels):
    """Select a known fixture quotation from the actual passages seen by the graph."""

    async def chat(self, messages):
        prompt = json.loads(messages[-1]["content"])
        quote = prompt["question"]
        return [Claim(claim=quote, short_quote=quote, evidence_id=source["evidence_id"])
                for source in prompt["sources"] if quote in source["text"]]


class BinaryIngest(support.IsolatedBackendCase):
    models_factory = FixtureModel

    def test_uploaded_documents_return_the_exact_native_ocr_and_word_locations(self) -> None:
        """Compare authenticated SSE and source readback to locations marked in the two files."""
        owner = self.login()
        other = self.login(support.OFFICE_ACCOUNT)
        for filename in ("archive-policy.pdf", "inspection.docx"):
            response = self.client.post(f"{support.API}/documents", headers=owner, files={
                "file": (filename, (FIXTURES / filename).read_bytes()),
            })
            self.assertEqual(response.status_code, 202, response.text)
            self.assertTrue(self.client.portal.call(self.worker.run_once))
            row = self.client.portal.call(self.read_document, response.json()["id"])
            self.assertEqual((row.parse_status, row.chunk_status, row.vector_status),
                             ("succeeded", "succeeded", "succeeded"), row.error_code)

        gold = [
            (ELECTRONIC, "archive-policy.pdf", "pdf_text", 1, {"page_no": 1, "block_id": "p1-b1"}),
            (PAPER, "archive-policy.pdf", "pdf_ocr", 2, {"page_no": 2, "block_id": "p2-b2"}),
            (OFFICE, "inspection.docx", "docx_paragraph", 2, {"paragraph_id": "p2"}),
            (TIRE, "inspection.docx", "docx_cell", 4, {"table": 1, "row": 1, "column": 2}),
        ]
        for quote, filename, kind, line, anchor in gold:
            with self.subTest(quote=quote):
                frames = support.ordered_events(self.client.post(
                    f"{support.API}/chat", headers=owner, json={"question": quote},
                ))
                self.assertEqual(frames[-1].data["outcome"], "answered")
                (citation,) = next(frame.data["items"] for frame in frames if frame.name == "citations")
                self.assertEqual((citation["filename"], citation["quote"]), (filename, quote))
                self.assertEqual((citation["line_start"], citation["line_end"]), (line, line))
                location = citation["locator"]
                self.assertEqual(location["source_type"], kind)
                self.assertEqual({key: location[key] for key in anchor}, anchor)
                if filename.endswith(".docx"):
                    self.assertEqual(citation["heading"], "车辆巡检")
                    self.assertNotIn("page_no", location)
                source = self.client.get(citation["source_url"], headers=owner)
                self.assertEqual(source.status_code, 200)
                for key in ("filename", "quote", "heading", "line_start", "line_end", "locator"):
                    self.assertEqual(source.json()[key], citation[key])
                self.assertEqual(self.client.get(citation["source_url"], headers=other).status_code, 404)

    def test_bad_signature_and_corrupt_container_have_distinct_visible_failures(self) -> None:
        """An invalid signature fails at upload; a broken Word package fails the parse stage."""
        owner = self.login()
        for filename, code in (("fake.pdf", "invalid_pdf_file"), ("fake.docx", "invalid_docx_file")):
            response = self.client.post(f"{support.API}/documents", headers=owner,
                                        files={"file": (filename, b"plain text")})
            self.assertEqual((response.status_code, response.json()["detail"]), (422, code))
        upload = self.client.post(f"{support.API}/documents", headers=owner,
                                  files={"file": ("broken.docx", b"PK\x03\x04broken")})
        self.assertEqual(upload.status_code, 202)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        (row,) = self.client.get(f"{support.API}/documents", headers=owner).json()["items"]
        self.assertEqual([row[key] for key in ("parse_status", "chunk_status", "vector_status", "error_code")],
                         ["failed", "pending", "pending", "invalid_docx"])


class PDFChunkMapping(unittest.TestCase):
    def test_overlapping_chunks_keep_exact_blocks_for_multiline_quotes(self) -> None:
        """Check a partial multi-line quote against its page and original block boxes."""
        lines = [Section(f"record number {i:02}", None, i, {
            "source_type": "pdf_text", "page_no": 7, "page_label": "vii",
            "block_id": f"b{i}", "bbox": [0.1, i / 20, 0.9, (i + 1) / 20],
        }) for i in range(1, 13)]
        chunks = split_sections(lines, size=64, overlap=16, max_chunks=10)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            for line in range(chunk.line_start, chunk.line_end + 1):
                self.assertEqual(source_location(chunk.locator, line, line), lines[line - 1].locator)
        first = chunks[0]
        location = source_location(first.locator, 2, 3)
        self.assertEqual(location["page_no"], 7)
        self.assertEqual([block["block_id"] for block in location["blocks"]], ["b2", "b3"])
        self.assertEqual(location["bbox"], [0.1, 0.1, 0.9, 0.2])
