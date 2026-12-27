# Checks durable ingest transitions, source anchors, and citation accuracy on gold fixtures.

import json
from unittest.mock import patch

import m1_support as support
from test_backend_api import FACT, TestModels

from app.chunking import split_sections
from app.model_runtime import Claim
from app.parsing import decode_document, parse_sections

TIRE_FACT = "前轮胎压应保持在 240 kPa。"
FORGED_FACT = "动力电池每隔 10 天检查一次。"
MANUAL = f"# 车型手册\r\n\r\n## 电池保养\r\n\r\n{FACT}\r\n~~~text\r\n# 示例中的井号\r\n~~~\r\n"
TIRES = f"轮胎说明\n{TIRE_FACT}\n"


class CitationModel(TestModels):
    """Return fixture excerpts plus a deliberately unsupported numeric claim."""

    async def chat(self, messages):
        payload = json.loads(messages[-1]["content"])
        claims = []
        for source in payload["sources"]:
            for quote in (FACT, TIRE_FACT):
                if quote in source["text"]:
                    claims.append(Claim(claim=quote, short_quote=quote, evidence_id=source["evidence_id"]))
        if claims:
            claims.append(Claim(claim=FORGED_FACT, short_quote=FORGED_FACT, evidence_id=claims[0].evidence_id))
        return claims


class IngestAndCitations(support.IsolatedBackendCase):
    models_factory = CitationModel

    def test_ingest_status_transitions_are_committed_before_vector_publish(self) -> None:
        """Observe the worker's committed SQL states instead of sleeping between polls."""
        headers = self.login()
        uploaded = self.upload(headers, "manual.md", MANUAL)
        fields = ("parse_status", "chunk_status", "vector_status")
        self.assertEqual(tuple(uploaded[field] for field in fields), ("pending", "pending", "pending"))
        snapshots = []
        update = self.worker.update_document

        async def record_update(lease, **values):
            await update(lease, **values)
            if values:
                document = await self.read_document(uploaded["id"])
                snapshots.append(tuple(getattr(document, field) for field in fields))

        with patch.object(self.worker, "update_document", side_effect=record_update):
            self.assertTrue(self.client.portal.call(self.worker.run_once))

        self.assertEqual(snapshots, [
            ("running", "pending", "pending"),
            ("succeeded", "running", "pending"),
            ("succeeded", "succeeded", "running"),
        ])
        response = self.client.get(f"{support.API}/documents", headers=headers)
        self.assertEqual(response.status_code, 200)
        (final,) = response.json()["items"]
        self.assertEqual(tuple(final[field] for field in fields), ("succeeded", "succeeded", "succeeded"))
        self.assertIsNone(final["error_code"])
        stored = self.client.portal.call(self.read_chunks, uploaded["id"])
        self.assertEqual(final["chunk_count"], len(stored))
        self.assertEqual({chunk.id for chunk in stored}, self.services.indexes.chunks.keys())
        self.assertFalse(self.client.portal.call(self.worker.run_once))

    def test_chunk_anchors_preserve_markdown_headings_crlf_and_fences(self) -> None:
        """Verify anchors against the original fixture's source lines and heading path."""
        normalized = decode_document(MANUAL.encode("utf-8"))
        sections = parse_sections(normalized, "markdown")
        chunks = split_sections(sections, size=64, overlap=12, max_chunks=20)
        fact_chunks = [chunk for chunk in chunks if FACT in chunk.text]
        self.assertTrue(fact_chunks)
        for chunk in fact_chunks:
            self.assertEqual(chunk.heading, "车型手册 / 电池保养")
            self.assertLessEqual(chunk.line_start, 5)
            self.assertGreaterEqual(chunk.line_end, 5)
            source_lines = normalized.splitlines()[chunk.line_start - 1:chunk.line_end]
            self.assertIn(FACT, source_lines)
        fenced_chunks = [chunk for chunk in chunks if "# 示例中的井号" in chunk.text]
        self.assertTrue(fenced_chunks)
        self.assertTrue(all(chunk.heading == "车型手册 / 电池保养" for chunk in fenced_chunks))

    def test_citation_accuracy_requires_matching_location_and_supported_claim(self) -> None:
        """Count only citations with the expected location and verbatim support."""
        headers = self.login()
        self.upload(headers, "manual.md", MANUAL)
        self.upload(headers, "tires.txt", TIRES)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        response = self.client.post(
            f"{support.API}/chat", headers=headers, json={"question": "电池检查周期和前轮胎压是多少？"},
        )
        frames = support.ordered_events(response)
        self.assertEqual(frames[-1].data["outcome"], "answered")
        expected = {
            FACT: ("manual.md", "车型手册 / 电池保养", 5, 5),
            TIRE_FACT: ("tires.txt", None, 2, 2),
        }
        citations = [item for frame in frames if frame.name == "citations" for item in frame.data["items"]]
        answers = [frame.data for frame in frames if frame.name == "delta"]
        self.assertEqual({answer["text"] for answer in answers}, expected.keys())
        self.assertNotIn(FORGED_FACT, response.text)
        self.assertEqual({citation["quote"] for citation in citations}, expected.keys())
        self.assertEqual(len(citations), 2)
        citation_by_id = {citation["id"]: citation for citation in citations}
        for answer in answers:
            (citation_id,) = answer["citation_ids"]
            self.assertEqual(citation_by_id[citation_id]["quote"], answer["text"])

        correct = 0
        fields = ("filename", "heading", "line_start", "line_end")
        for citation in citations:
            with self.subTest(citation=citation["filename"]):
                original = self.client.get(citation["source_url"], headers=headers)
                self.assertEqual(original.status_code, 200, original.text)
                payload = original.json()
                location = tuple(payload[field] for field in fields)
                streamed_location = tuple(citation[field] for field in fields)
                if payload["quote"] == citation["quote"] and location == streamed_location == expected[citation["quote"]]:
                    correct += 1
        self.assertEqual(correct / len(citations), 1.0)
