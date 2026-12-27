# Exercises new format anchors, scoped libraries, chunk rollback and atomic generation publication.

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import FACT, PASSWORD, TestIndexes, TestModels

from app.acl import Scope
from app.auth import password_hasher
from app.errors import DependencyError
from app.indexes import Projection, SearchIndexes, index_targets
from app.model_runtime import Claim
from app.models import Document, User

API = support.API
REBUILDS = f"{API}/admin/kb/rebuilds"
CHUNKS = f"{API}/admin/kb/chunk-settings"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXCEL_FACT = "90 天"
IMAGE_FACT = "Battery inspection: 90 days"


class GenerationIndexes(TestIndexes):
    """Exercise SQL rechecks by deliberately returning candidates from every generation and library."""

    def __init__(self, settings):
        super().__init__(settings)
        self.queries = []
        self.fail_generation = None

    async def bm25(self, question, scope, **kwargs):
        self.queries.append(scope)
        return await super().bm25()

    async def dense(self, vector, scope, **kwargs):
        self.queries.append(scope)
        return await TestIndexes.bm25(self)

    async def write(self, batch):
        await super().write(batch)
        if self.fail_generation == batch[0].scope.generation:
            raise DependencyError("vector_index_unavailable")


class KnownAnswers(TestModels):
    async def chat(self, messages):
        prompt = json.loads(messages[-1]["content"])
        fact = next((item for item in (FACT, IMAGE_FACT, EXCEL_FACT) if item in prompt["question"]), FACT)
        return [Claim(claim=fact, short_quote=fact, evidence_id=source["evidence_id"])
                for source in prompt["sources"] if fact in source["text"]]


class LibrariesAndRebuild(support.IsolatedBackendCase):
    indexes_factory = GenerationIndexes
    models_factory = KnownAnswers

    def setUp(self):
        super().setUp()
        self.owner = self.login()
        self.other = self.login(support.OFFICE_ACCOUNT)
        self.client.portal.call(self.promote)

    async def promote(self):
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).where(User.username == support.VEHICLE_ACCOUNT).values(is_admin=True))

    async def seed_member(self):
        async with self.services.db.sessions.begin() as session:
            owner = await session.scalar(select(User).where(User.username == support.VEHICLE_ACCOUNT))
            session.add(User(id=str(uuid4()), tenant_id=owner.tenant_id, department_id=owner.department_id,
                             username="department-member", password_hash=password_hasher.hash(PASSWORD), active=True))

    def library(self, name="巡检测试库"):
        response = self.client.post(f"{API}/admin/kbs", headers=self.owner, json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def upload_bytes(self, filename, blob, headers=None):
        response = self.client.post(f"{API}/documents", headers=headers or self.owner,
                                    files={"file": (filename, blob)})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def ask(self, query=FACT, headers=None):
        return support.ordered_events(self.client.post(f"{API}/chat", headers=headers or self.owner,
                                                      json={"question": query}))

    def test_new_formats_publish_and_cite_their_real_anchors(self):
        gold = (
            ("inspection.xlsx", EXCEL_FACT, "xlsx_row", {"sheet": "巡检记录", "row": 2, "column_end": "B"}),
            ("inspection.pptx", FACT, "pptx_text", {"slide_no": 2}),
            ("inspection.png", IMAGE_FACT, "image_ocr", {"frame": 1}),
        )
        for name, query, source_type, expected in gold:
            with self.subTest(name=name):
                kb_id = self.library(name)
                headers = {**self.owner, "X-KB-ID": kb_id}
                upload = self.upload_bytes(name, (FIXTURES / name).read_bytes(), headers)
                self.assertTrue(self.client.portal.call(self.worker.run_once))
                document = self.client.portal.call(self.read_document, upload["id"])
                self.assertEqual((document.parse_status, document.chunk_status, document.vector_status),
                                 ("succeeded", "succeeded", "succeeded"), document.error_code)
                frames = self.ask(query, headers)
                self.assertEqual(frames[-1].data["outcome"], "answered")
                (citation,) = next(frame.data["items"] for frame in frames if frame.name == "citations")
                self.assertEqual((citation["filename"], citation["quote"]), (name, query))
                source = self.client.get(citation["source_url"], headers=headers).json()
                self.assertEqual(source["locator"]["source_type"], source_type)
                self.assertEqual({key: source["locator"][key] for key in expected}, expected)
                if source_type == "image_ocr":
                    x0, y0, x1, y1 = source["locator"]["bbox"]
                    self.assertTrue(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)

    def test_legacy_files_are_rejected_with_conversion_guidance_code(self):
        for extension in ("doc", "wps", "ppt", "xls"):
            response = self.client.post(f"{API}/documents", headers=self.owner,
                                        files={"file": (f"old.{extension}", b"old format")})
            self.assertEqual((response.status_code, response.json()["detail"]), (415, "legacy_format_unsupported"))

    def test_library_crud_filters_documents_sessions_retrieval_citations_and_exports(self):
        self.assertEqual(self.client.post(f"{API}/admin/kbs", headers=self.other, json={"name": "越权"}).status_code, 403)
        kb_id = self.library()
        scope = {**self.owner, "X-KB-ID": kb_id}
        self.assertEqual(self.client.patch(f"{API}/admin/kbs/{kb_id}", headers=self.owner, json={"name": "已重命名"})
                         .json()["name"], "已重命名")
        self.assertNotIn(kb_id, [row["id"] for row in self.client.get(f"{API}/kbs", headers=self.other).json()])
        self.assertEqual(self.client.get(f"{API}/documents", headers={**self.other, "X-KB-ID": kb_id}).status_code, 404)
        self.client.portal.call(self.seed_member)
        member = self.login("department-member")
        self.assertIn(kb_id, [row["id"] for row in self.client.get(f"{API}/kbs", headers=member).json()])
        self.assertEqual(self.client.patch(f"{API}/admin/kbs/{kb_id}", headers=member, json={"name": "越权"}).status_code, 403)
        self.upload(self.owner, "default.txt", FACT)
        created = self.upload_bytes("private.txt", FACT.encode(), scope)
        for _ in range(2):
            self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertEqual(self.client.get(f"{API}/documents", headers=scope).json()["items"][0]["id"], created["id"])
        self.assertEqual([row["filename"] for row in self.client.get(f"{API}/documents", headers=self.owner).json()["items"]],
                         ["default.txt"])
        private = self.ask(headers=scope)
        default = self.ask()
        for frames, name in ((private, "private.txt"), (default, "default.txt")):
            (citation,) = next(frame.data["items"] for frame in frames if frame.name == "citations")
            self.assertEqual(citation["filename"], name)
        private_source = next(frame.data["items"][0]["source_url"] for frame in private if frame.name == "citations")
        private_done = private[-1].data
        session_id = private_done["session_id"]
        self.assertEqual(self.client.get(private_source, headers=self.owner).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/sessions/{session_id}/messages", headers=self.owner).status_code, 404)
        self.assertEqual(self.client.post(f"{API}/chat", headers=self.owner,
                                          json={"question": FACT, "session_id": session_id}).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/runs/{private_done['run_id']}/events", headers=self.owner).status_code, 404)
        export = self.client.post(f"{API}/sessions/{session_id}/exports", headers=scope, json={"format": "json"}).json()
        self.assertEqual(self.client.get(export["download_url"], headers=self.owner).status_code, 404)
        trace = self.client.post(f"{API}/admin/retrieval-tests", headers=scope, json={"question": FACT}).json()
        self.assertEqual({hit["document"] for lane in trace["lanes"].values() for hit in lane["items"]}, {"private.txt"})
        self.assertEqual(self.client.delete(f"{API}/admin/kbs/{kb_id}", headers=self.owner).status_code, 204)
        self.assertEqual(self.client.get(private_source, headers=scope).status_code, 404)
        self.assertEqual(self.client.get(export["download_url"], headers=scope).status_code, 404)

    def test_heading_paragraph_preview_and_rollback_record_new_versions(self):
        saved = self.client.put(CHUNKS, headers=self.owner, json={
            "revision": 0, "rule": "heading_paragraph", "size_tokens": 64, "overlap_tokens": 0,
        }).json()
        self.assertEqual(saved["rule"], "heading_paragraph")
        preview = self.client.post(f"{API}/admin/kb/chunk-previews", headers=self.owner, json={
            "text": "# 道路\n短段。\n\n" + "道路巡检记录。" * 10 + "\n\n## 器材\n备用。",
            "format": "markdown",
        }).json()
        self.assertEqual(preview["parameters"]["rule"], "heading_paragraph")
        self.assertEqual(preview["items"][0]["excerpt"].strip(), "# 道路\n短段。")
        self.assertEqual(preview["items"][-1]["heading"], "道路 / 器材")
        rollback = self.client.post(f"{API}/admin/kb/chunk-rollbacks", headers=self.owner,
                                    json={"revision": saved["revision"], "target_revision": 0}).json()
        self.assertEqual((rollback["revision"], rollback["size_tokens"]), (2, self.settings.chunk_size_tokens))
        versions = self.client.get(f"{API}/admin/kb/chunk-versions", headers=self.owner).json()
        self.assertEqual([item["revision"] for item in versions], [2, 1, 0])
        self.assertEqual(versions[0]["restored_from"], 0)

    def test_shadow_failure_preserves_live_generation_then_success_switches_atomically(self):
        items = [self.upload(self.owner, name, FACT) for name in ("a.txt", "b.txt")]
        self.assertEqual(self.client.post(REBUILDS, headers=self.owner).json()["detail"], "rebuild_ingest_pending")
        for _ in items:
            self.assertTrue(self.client.portal.call(self.worker.run_once))
        previous = self.ask()
        source_url = next(frame.data["items"][0]["source_url"] for frame in previous if frame.name == "citations")
        old_ids = {row.chunk_id for row in self.services.indexes.chunks.values()}
        self.client.put(CHUNKS, headers=self.owner, json={
            "revision": 0, "rule": "heading_paragraph", "size_tokens": 128, "overlap_tokens": 12,
        }).raise_for_status()
        failed = self.client.post(REBUILDS, headers=self.owner).json()
        self.services.indexes.fail_generation = failed["generation"]
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertEqual(self.client.get(REBUILDS, headers=self.owner).json()[0]["error_code"], "vector_index_unavailable")
        self.assertEqual(self.client.get(f"{API}/kbs", headers=self.owner).json()[0]["active_generation"], 1)
        self.services.indexes.fail_generation = None
        ready = self.client.post(REBUILDS, headers=self.owner).json()
        self.assertEqual((ready["profile_revision"], ready["generation"]), (1, 3))
        denied = self.client.post(f"{API}/documents", headers=self.owner, files={"file": ("race.txt", b"race")})
        self.assertEqual(denied.json()["detail"], "rebuild_in_progress")
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        interim = self.client.get(REBUILDS, headers=self.owner).json()[0]
        self.assertEqual((interim["completed"], interim["status"]), (1, "queued"))
        in_progress = self.ask()
        current_citations = next(frame.data["items"] for frame in in_progress if frame.name == "citations")
        self.assertTrue(all(item["chunk_id"] in old_ids for item in current_citations))
        self.assertEqual({self.client.portal.call(self.read_document, item["id"]).generation for item in items}, {1})
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        published = self.client.get(REBUILDS, headers=self.owner).json()[0]
        self.assertEqual((published["status"], published["completed"]), ("succeeded", 2))
        self.assertEqual({self.client.portal.call(self.read_document, item["id"]).generation for item in items}, {3})
        self.assertEqual(self.client.get(f"{API}/kbs", headers=self.owner).json()[0]["active_generation"], 3)
        after = self.ask()
        new_citations = next(frame.data["items"] for frame in after if frame.name == "citations")
        self.assertTrue(all(item["chunk_id"] not in old_ids for item in new_citations))
        self.assertTrue(all(self.services.indexes.chunks[item["chunk_id"]].scope.generation == 3 for item in new_citations))
        self.assertEqual(self.client.get(source_url, headers=self.owner).status_code, 200)

    def test_adapter_uses_distinct_physical_targets_for_shadow_and_library(self):
        """Assert the real ES/Milvus adapter passes distinct index names without contacting services."""
        baseline = Scope(self.settings.tenant_id, self.settings.kb_id, "dept", self.settings.index_generation)
        shadow = Scope(baseline.tenant_id, baseline.kb_id, "dept", baseline.generation + 1)
        private = Scope(baseline.tenant_id, "new-library", "dept", baseline.generation)
        self.assertEqual(index_targets(self.settings, baseline), (self.settings.es_index, self.settings.milvus_collection))
        self.assertEqual(len({index_targets(self.settings, scope) for scope in (baseline, shadow, private)}), 3)

        async def record_targets():
            adapter = SearchIndexes(self.settings)
            adapter.es.indices.exists = AsyncMock(return_value=True)
            milvus = AsyncMock()
            milvus.has_collection.return_value = True
            milvus.get.return_value = [{"chunk_pk": f"{shadow.generation}:chunk"}]
            adapter._milvus = milvus
            with patch("app.indexes.async_bulk", new_callable=AsyncMock) as bulk:
                try:
                    await adapter.ensure_indexes(shadow)
                    await adapter.write([Projection("chunk", "document", shadow, "name", "", FACT, [1.0] * 1024)])
                    es, dense = index_targets(self.settings, shadow)
                    self.assertEqual(adapter.es.indices.exists.call_args.kwargs["index"], es)
                    self.assertEqual(bulk.call_args.args[1][0]["_index"], es)
                    self.assertEqual(milvus.upsert.call_args.args[0], dense)
                    self.assertEqual(milvus.get.call_args.args[0], dense)
                finally:
                    await adapter.close()

        self.client.portal.call(record_targets)
