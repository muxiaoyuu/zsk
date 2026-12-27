# Exercises four-lane diagnostics and administrator ACL with real SQLite and fake services.

import sys
from pathlib import Path

from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import TestIndexes, TestModels

from app.errors import DependencyError
from app.models import User

ENDPOINT = f"{support.API}/admin/retrieval-tests"


class DebugIndexes(TestIndexes):
    """Provide lane-specific fixture scores, even for an ID that SQL must suppress."""

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = []

    def recall(self, lane, scope, top_k, scores):
        self.calls.append((lane, scope, top_k))
        ordered = sorted(self.chunks.values(), key=lambda row: scores.get(row.title, 0), reverse=True)
        return [{"chunk_id": row.chunk_id, "score": scores[row.title]} for row in ordered if row.title in scores]

    async def bm25(self, question, scope, *, top_k=None):
        if self.fail_read:
            raise DependencyError("keyword_search_unavailable")
        return self.recall("keyword", scope, top_k, {"private.txt": 900, "a.txt": 9, "b.txt": 5})

    async def dense(self, vector, scope, *, top_k=None):
        if self.fail_dense:
            raise DependencyError("vector_search_unavailable")
        return self.recall("vector", scope, top_k, {"private.txt": 1, "c.txt": 0.95, "b.txt": 0.88, "a.txt": 0.8})


class DebugModels(TestModels):
    """Produce a rank swap and an excluded candidate without invoking dialogue."""

    fail_rerank = False
    on_rerank = None

    async def chat(self, messages):
        raise AssertionError("Retrieval diagnostics must never generate an answer")

    async def rerank(self, question, documents):
        if self.on_rerank:
            await self.on_rerank()
        if self.fail_rerank:
            raise DependencyError("reranker_unavailable")
        self.reranked.extend(documents)
        scores = {"a.txt": 3, "b.txt": 7, "c.txt": -2}
        return {index: scores[doc.split("\n")[0]] for index, doc in enumerate(documents)}


class RetrievalDebug(support.IsolatedBackendCase):
    indexes_factory = DebugIndexes
    models_factory = DebugModels

    async def change_admin(self, enabled: bool) -> None:
        """Change the current account role starting from the real migration default."""
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).where(User.username == support.VEHICLE_ACCOUNT).values(is_admin=enabled))

    def setUp(self) -> None:
        super().setUp()
        self.owner = self.login()
        self.other = self.login(support.OFFICE_ACCOUNT)

    def upload_fixtures(self) -> None:
        for headers, name in ((self.owner, "a.txt"), (self.owner, "b.txt"), (self.owner, "c.txt"),
                              (self.other, "private.txt")):
            self.upload(headers, name, f"设备检修资料 {name}")
        for _ in range(4):
            self.assertTrue(self.client.portal.call(self.worker.run_once))

    def run_debug(self, **overrides):
        return self.client.post(ENDPOINT, headers=self.owner, json={"question": "检修流程？", **overrides})

    def test_requires_live_admin_role_even_for_an_already_issued_token(self) -> None:
        self.assertEqual(self.client.post(ENDPOINT, json={"question": "检修流程？"}).status_code, 401)
        self.assertEqual(self.client.get(f"{support.API}/auth/me", headers=self.owner).json(), {"is_admin": False})
        self.assertEqual(self.run_debug().status_code, 403)
        self.assertEqual(self.services.indexes.calls, [])
        self.client.portal.call(self.change_admin, True)
        self.assertEqual(self.client.get(f"{support.API}/auth/me", headers=self.owner).json(), {"is_admin": True})
        self.assertEqual(self.run_debug().status_code, 200)
        self.client.portal.call(self.change_admin, False)
        self.assertEqual(self.run_debug().json(), {"detail": "admin_required"})

    def test_all_lanes_use_acl_and_report_rank_movement(self) -> None:
        self.upload_fixtures()
        self.client.portal.call(self.change_admin, True)
        response = self.run_debug(top_k=3, rrf_k=10, rerank_enabled=True)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        report = response.json()
        lanes = report["lanes"]
        for lane, expected in {"keyword": ["a", "b"], "vector": ["c", "b", "a"],
                               "hybrid": ["a", "b", "c"], "rerank": ["b", "a"]}.items():
            self.assertEqual(lanes[lane]["status"], "ok")
            self.assertGreaterEqual(lanes[lane]["elapsed_ms"], 0)
            items = lanes[lane]["items"]
            self.assertEqual([item["document"] for item in items], [f"{name}.txt" for name in expected])
            self.assertEqual([item["rank"] for item in items], list(range(1, len(expected) + 1)))
            self.assertTrue(all(item["text"].startswith("设备检修资料") for item in items))
        self.assertAlmostEqual(lanes["hybrid"]["items"][0]["score"], 0.5 / 11 + 0.5 / 13)
        self.assertEqual(lanes["rerank"]["items"][0]["score"], 7)
        self.assertEqual(
            [(item["before_rank"], item["after_rank"], item["delta"], item["status"])
             for item in report["rank_changes"]],
            [(1, 2, -1, "ranked"), (2, 1, 1, "ranked"), (3, None, None, "below_threshold")],
        )
        self.assertNotIn("private.txt", response.text)
        self.assertNotIn("private.txt", " ".join(self.services.models.reranked))
        self.assertEqual({(lane, top_k) for lane, _, top_k in self.services.indexes.calls},
                         {("keyword", 3), ("vector", 3)})

    def test_override_only_changes_this_request_and_can_skip_rerank(self) -> None:
        self.upload_fixtures()
        self.client.portal.call(self.change_admin, True)
        for mode, first in (("keyword", "a.txt"), ("vector", "c.txt")):
            response = self.run_debug(top_k=1, search_mode=mode, rerank_enabled=False)
            self.assertEqual(response.status_code, 200, response.text)
            report = response.json()
            self.assertEqual(report["options"]["search_mode"], mode)
            self.assertTrue(report["lanes"]["keyword"]["items"])
            self.assertTrue(report["lanes"]["vector"]["items"])
            self.assertEqual(report["lanes"]["hybrid"]["items"][0]["document"], first)
            self.assertEqual(len(report["lanes"]["hybrid"]["items"]), 1)
            self.assertEqual(report["lanes"]["rerank"]["status"], "skipped")
            self.assertEqual(report["rank_changes"], [])
        self.assertEqual(self.services.models.reranked, [])
        default = self.run_debug().json()["options"]
        self.assertEqual((default["top_k"], default["search_mode"], default["rerank_enabled"]), (30, "hybrid", True))
        self.assertEqual(self.run_debug(top_k=101).status_code, 422)
        self.assertEqual(self.run_debug(department_id="other").status_code, 422)

    def test_partial_and_total_failures_keep_distinct_lane_status(self) -> None:
        self.upload_fixtures()
        self.client.portal.call(self.change_admin, True)
        self.services.indexes.fail_read = True
        self.services.models.fail_rerank = True
        response = self.run_debug()
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertTrue(report["degraded"])
        self.assertEqual(report["lanes"]["keyword"]["error_code"], "keyword_search_unavailable")
        self.assertEqual(report["lanes"]["hybrid"]["status"], "degraded")
        self.assertAlmostEqual(report["lanes"]["hybrid"]["items"][0]["score"], 1 / 61)
        self.assertEqual(report["lanes"]["rerank"]["error_code"], "reranker_unavailable")
        self.assertEqual(report["lanes"]["rerank"]["items"], [])
        self.services.indexes.fail_dense = True
        response = self.run_debug()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "retrieval_unavailable")
        self.assertEqual(response.json()["lanes"]["vector"]["error_code"], "vector_search_unavailable")

    def test_admin_revocation_during_rerank_discards_pending_results(self) -> None:
        self.upload_fixtures()
        self.client.portal.call(self.change_admin, True)

        async def revoke():
            await self.change_admin(False)

        self.services.models.on_rerank = revoke
        response = self.run_debug()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "admin_required"})
