# Covers token limits, semantic fallback, authorized sample ranges and short product follow-ups.

import math
import sys
from pathlib import Path

from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
from m1_support import API, VEHICLE_ACCOUNT, IsolatedBackendCase, ordered_events
from test_backend_api import TestModels

from app.chunk_plan import build_chunk_plan
from app.chunk_profile import ChunkParameters
from app.chunk_tokens import local_tokenizer
from app.errors import DependencyError
from app.model_runtime import Claim
from app.models import User
from app.parsing import Section


class FixtureModels(TestModels):
    unavailable = False

    async def embed(self, texts):
        if self.unavailable:
            raise DependencyError("embedding_unavailable")
        return [
            [1.0, 0.0] if "电池" in value else [0.0, 1.0]
            for value in texts
        ]

    async def chat(self, messages):
        import json

        payload = json.loads(messages[-1]["content"])
        if "5吨" not in payload["question"]:
            return []
        for source in payload["sources"]:
            if "变速箱挡位：8挡。" in source["text"]:
                return [Claim(claim="8挡", short_quote="变速箱挡位：8挡。", evidence_id=source["evidence_id"])]
        return []


class TokenChunksAndFollowups(IsolatedBackendCase):
    models_factory = FixtureModels

    def setUp(self):
        super().setUp()
        self.owner = self.login()
        async def promote():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(User).where(User.username == VEHICLE_ACCOUNT).values(is_admin=True))
        self.client.portal.call(promote)

    def params(self, rule, size=64, overlap=8):
        return ChunkParameters(rule=rule, tokenizer="cl100k_base_v1", size_tokens=size, overlap_tokens=overlap)

    def test_pinned_tokenizer_limits_chinese_chunks_and_preserves_lines(self):
        source = "参数标题\n" + "\n".join(f"第{i}项进入发动机和变速箱的合成资料，包含🙂。" for i in range(20))
        sections = [Section(source, "参数", 10)]
        for rule in ("recursive", "headings", "paragraphs"):
            result = self.client.portal.call(build_chunk_plan, sections, self.params(rule), self.settings, self.services.models)
            self.assertGreater(len(result.rows), 1)
            for row in result.rows:
                self.assertIn(row.text, source)
                self.assertEqual(row.token_count, len(local_tokenizer().encode_ordinary(row.text)))
                self.assertTrue(math.isfinite(row.token_count) and row.token_count <= 64)
                self.assertGreaterEqual(row.line_start, 10)
                self.assertLessEqual(row.line_end, 30)

    def test_semantic_profile_cuts_topic_change_and_marks_fallback(self):
        source = Section("电池定期维护。电池充电。吊钩检查磨损。吊钩检查开口。", None, 1)
        params = self.params("semantic", overlap=0)
        result = self.client.portal.call(build_chunk_plan, [source], params, self.settings, self.services.models)
        self.assertEqual([row.text for row in result.rows], ["电池定期维护。电池充电。", "吊钩检查磨损。吊钩检查开口。"])
        self.services.models.unavailable = True
        fallback = self.client.portal.call(build_chunk_plan, [source], params, self.settings, self.services.models)
        self.assertEqual(fallback.warning, "chunk_semantic_unavailable")
        self.assertEqual([row.text for row in fallback.rows], [source.text])

    def test_saved_document_preview_uses_authorization_and_selected_lines(self):
        doc = self.upload(self.owner, "sample.md", "# 标题\n\n第一行。\n第二行。\n第三行。")
        response = self.client.post(f"{API}/admin/kb/chunk-previews", headers=self.owner, json={
            "document_id": doc["id"], "start": 4, "end": 4, "parameters": self.params("paragraphs").model_dump(),
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"][0]["excerpt"], "第二行。\n")
        self.assertEqual(response.json()["items"][0]["line_start"], 4)

    def test_short_followup_reuses_authorized_topic_and_standalone_clarifies(self):
        self.upload(self.owner, "crane.txt", "5吨汽车吊。变速箱挡位：8挡。")
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        standalone = self.client.post(f"{API}/chat", headers=self.owner, json={"question": "挡位"})
        self.assertEqual(ordered_events(standalone)[-1].data["outcome"], "clarify")
        first = self.client.post(f"{API}/chat", headers=self.owner, json={"question": "5吨汽车吊什么配置？"})
        original_session = first.headers["X-Session-ID"]
        second = self.client.post(f"{API}/chat", headers=self.owner, json={"question": "挡位", "session_id": original_session})
        events = ordered_events(second)
        self.assertEqual(events[-1].data["outcome"], "answered")
        self.assertEqual([event.data["text"] for event in events if event.name == "delta"], ["变速箱挡位：8挡。"])
