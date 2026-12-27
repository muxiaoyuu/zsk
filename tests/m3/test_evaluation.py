# Exercises admin evaluation, immutable reports and metric boundaries with isolated data and adapters.

import sys
from pathlib import Path
from time import monotonic, sleep

from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
from m1_support import API, OFFICE_ACCOUNT, VEHICLE_ACCOUNT, IsolatedBackendCase
from test_backend_api import FACT, PRIVATE_FACT, TestIndexes, TestModels

from app.eval_metrics import recall_at_10, summarize_results
from app.models import Document, KnowledgeBase, User

DEBUG = f"{API}/admin/retrieval-tests"
SETS = f"{API}/admin/eval-sets"
CASES = f"{API}/admin/eval-cases"
RUNS = f"{API}/admin/eval-runs"
QUESTION = "动力电池多久检查一次？"


class EvaluationIndexes(TestIndexes):
    """Return untrusted ranked IDs in their original order, including an out-of-scope decoy."""

    async def bm25(self, question, scope, *, top_k=None):
        rows = await super().bm25(question, scope)
        for row in rows:
            if self.chunks[row["chunk_id"]].title == "外部门.txt":
                row["score"] = 9.0
        return sorted(rows, key=lambda row: row["score"], reverse=True)[:top_k]

    async def dense(self, vector, scope, *, top_k=None):
        rows = await super().dense(vector, scope)
        return rows[:top_k]


class EvaluationModels(TestModels):
    """Track generation to prove retrieval-only evaluation does not invoke chat."""

    def __init__(self, settings):
        super().__init__(settings)
        self.questions = []
        self.before_chat = None

    async def chat(self, messages):
        self.questions.append(messages[-1]["content"])
        if self.before_chat is not None:
            await self.before_chat()
        return await super().chat(messages)


class EvaluationTests(IsolatedBackendCase):
    indexes_factory = EvaluationIndexes
    models_factory = EvaluationModels

    def setUp(self) -> None:
        super().setUp()
        self.owner = self.login()
        self.other = self.login(OFFICE_ACCOUNT)
        self.client.portal.call(self.grant_admin, VEHICLE_ACCOUNT)
        self.client.portal.call(self.grant_admin, OFFICE_ACCOUNT)

    async def grant_admin(self, username: str, enabled: bool = True) -> None:
        """Change a live admin role while preserving the test session."""
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).filter_by(username=username).values(is_admin=enabled))

    async def unpublish(self, document_id: str) -> None:
        """Simulate an index/source revocation after the report meets current ACL."""
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(Document).filter_by(id=document_id).values(vector_status="failed"))

    def fixtures(self) -> tuple[str, str, str]:
        """Ingest real isolated documents through the API and worker."""
        doc = self.upload(self.owner, "电池保养.txt", FACT)["id"]
        private = self.upload(self.other, "外部门.txt", PRIVATE_FACT)["id"]
        for _ in range(2):
            self.assertTrue(self.client.portal.call(self.worker.run_once))
        chunk = self.client.portal.call(self.read_chunks, doc)[0].id
        return doc, chunk, private

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def create_set(self, name="电池回归", cases=None):
        if cases is None:
            return self.checked(self.client.post(SETS, headers=self.owner, json={"name": name}), 201)
        return self.checked(self.client.post(f"{SETS}/import", headers=self.owner, json={"name": name, "cases": cases}), 201)

    def queue(self, dataset, **params):
        url = f"{SETS}/{dataset['id']}/runs"
        return self.checked(self.client.post(url, headers=self.owner, json=params), 202)

    def completed(self, run):
        url = f"{RUNS}/{run['id']}"
        latest = None
        deadline = monotonic() + 10
        while monotonic() < deadline:
            latest = self.checked(self.client.get(url, headers=self.owner))
            if latest["run"]["status"] not in ("queued", "running"):
                return latest
            sleep(0.05)
        self.fail(f"Evaluation did not finish: {latest}")

    def test_recall_at_10_retains_rank_cutoff_and_metric_denominators(self):
        self.assertEqual(recall_at_10(["a"] * 9 + ["x", "b"], {"a", "b"}), 0.5)
        self.assertIsNone(recall_at_10(["a"], set()))
        base = dict(recall_at_10=None, chunk_recall_at_10=None, correct_abstain=None, error_code=None,
                    citations_supported=0, citations_checked=0, unauthorized_hits=0)
        metrics = summarize_results([
            {**base, "recall_at_10": 0.5, "citations_supported": 1, "citations_checked": 2, "unauthorized_hits": 1},
            {**base, "correct_abstain": True}, {**base, "correct_abstain": False},
            {**base, "error_code": "embedding_unavailable"},
        ])
        self.assertEqual((metrics["recall_at_10"], metrics["citation_accuracy"], metrics["correct_abstain_rate"]), (0.5,) * 3)
        self.assertEqual((metrics["recall_cases"], metrics["abstain_cases"], metrics["unscored_errors"]), (1, 2, 1))
        self.assertEqual(metrics["unauthorized_hits"], 1)

    def test_saved_four_lane_history_converts_only_selected_visible_evidence(self):
        doc, chunk, private = self.fixtures()
        data = {"question": QUESTION, "top_k": 5, "rrf_k": 10}
        transient = self.checked(self.client.post(DEBUG, headers=self.owner, json=data))
        self.assertIsNone(transient["history_id"])
        self.assertEqual(self.checked(self.client.get(DEBUG, headers=self.owner)), [])
        saved = self.checked(self.client.post(f"{DEBUG}?save=true", headers=self.owner, json=data))
        history = f"{DEBUG}/{saved['history_id']}"
        previous = self.checked(self.client.get(history, headers=self.owner))
        self.assertEqual(previous["report"], saved)
        self.assertEqual(previous["generation"], 1)
        self.assertEqual(previous["report"]["options"]["rrf_k"], 10)
        self.assertEqual(self.checked(self.client.get(DEBUG, headers=self.owner))[0]["id"], saved["history_id"])
        self.assertEqual(self.checked(self.client.get(DEBUG, headers=self.other)), [])
        self.assertEqual(self.client.get(history, headers=self.other).status_code, 404)
        self.assertNotIn(private, str(previous))
        dataset = self.create_set()
        transfer = f"{SETS}/{dataset['id']}/cases/from-debug"
        result = self.checked(self.client.post(transfer, headers=self.owner, json={
            "history_id": saved["history_id"], "expected_doc_ids": [doc], "expected_chunk_ids": [chunk],
        }), 201)
        self.assertEqual((result["question"], result["source_debug_id"]), (QUESTION, saved["history_id"]))
        invalid = self.client.post(transfer, headers=self.owner, json={
            "history_id": saved["history_id"], "expected_doc_ids": [private],
        })
        self.assertEqual(invalid.json(), {"detail": "eval_gold_not_in_debug"})
        library = self.checked(self.client.post(f"{API}/admin/kbs", headers=self.owner, json={"name": "另一个库"}), 201)
        other_scope = {**self.owner, "X-KB-ID": library["id"]}
        self.assertEqual(self.client.get(history, headers=other_scope).status_code, 404)
        self.assertEqual(self.client.get(f"{SETS}/{dataset['id']}", headers=other_scope).status_code, 404)
        self.client.portal.call(self.unpublish, doc)
        self.assertEqual(self.client.get(history, headers=self.owner).json(), {"detail": "evaluation_evidence_changed"})
        self.client.portal.call(self.grant_admin, VEHICLE_ACCOUNT, False)
        self.assertEqual(self.client.get(SETS, headers=self.owner).status_code, 403)
        self.assertEqual(self.client.get(RUNS, headers=self.owner).status_code, 403)

    def test_dataset_import_is_atomic_and_dataset_and_cases_can_be_edited(self):
        doc, _, private = self.fixtures()
        missed = {"question": "无金标题", "expected_abstain": True}
        response = self.client.post(f"{SETS}/import", headers=self.owner, json={
            "name": "无效题集", "cases": [missed, {"question": "外部门问题", "expected_doc_ids": [private]}],
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.checked(self.client.get(SETS, headers=self.owner)), [])
        dataset = self.create_set(cases=[missed, {"question": QUESTION, "expected_doc_ids": [doc], "tags": ["保养"]}])
        url = f"{SETS}/{dataset['id']}"
        self.assertEqual(self.checked(self.client.get(SETS, headers=self.owner))[0]["case_count"], 2)
        self.assertEqual(self.checked(self.client.get(SETS, headers=self.other)), [])
        self.assertEqual(self.client.get(url, headers=self.other).status_code, 404)
        self.assertEqual(self.checked(self.client.patch(url, headers=self.owner, json={"name": "新版"}))["revision"], 2)
        item = self.checked(self.client.get(url, headers=self.owner))["cases"][0]
        case_url = f"{CASES}/{item['id']}"
        self.assertEqual(self.client.patch(case_url, headers=self.other, json=missed).status_code, 404)
        self.checked(self.client.patch(case_url, headers=self.owner, json={**missed, "category": "反例"}))
        self.assertEqual(self.client.delete(case_url, headers=self.owner).status_code, 204)
        new = self.checked(self.client.get(url, headers=self.owner))
        self.assertEqual((new["name"], new["revision"], new["case_count"]), ("新版", 4, 1))
        self.assertEqual(self.client.delete(url, headers=self.owner).status_code, 204)
        self.assertEqual(self.client.get(url, headers=self.owner).status_code, 404)

    def test_qa_report_freezes_metrics_ranks_and_authorized_export(self):
        doc, chunk, private = self.fixtures()
        dataset = self.create_set(cases=[
            {"question": QUESTION, "expected_doc_ids": [doc], "expected_chunk_ids": [chunk], "tags": ["电池"]},
            {"question": "火星的交通规则？", "expected_abstain": True},
        ])
        run = self.queue(dataset, mode="qa", search_mode="hybrid", top_k=9, rrf_k=10, rerank_enabled=True)
        report = self.completed(run)
        self.assertEqual(report["run"]["status"], "completed", report)
        snapshot = report["snapshot"]
        self.assertEqual((snapshot["set_revision"], snapshot["generation"], snapshot["kb_id"]), (1, 1, "test"))
        self.assertEqual(snapshot["models"]["chat"], self.settings.chat_model)
        self.assertEqual((snapshot["parameters"]["recall_top_k"], snapshot["parameters"]["rrf_k"]), (9, 10))
        self.assertEqual(len(snapshot["corpus_sha256"]), 64)
        metrics = report["metrics"]
        for field in ("recall_at_10", "chunk_recall_at_10", "citation_accuracy", "correct_abstain_rate"):
            self.assertEqual(metrics[field], 1)
        self.assertEqual(metrics["unauthorized_hits"], 2)
        positive = next(row for row in report["results"] if row["question"] == QUESTION)
        raw = positive["rankings"]["keyword"]
        self.assertEqual([(hit["rank"], hit["chunk_id"]) for hit in raw], [(1, None), (2, chunk)])
        self.assertEqual(positive["rankings"]["rerank"][0]["document_id"], doc)
        self.assertNotIn(private, str(report))
        self.assertNotIn("外部门.txt", str(report))
        self.assertNotIn(PRIVATE_FACT, " ".join(self.services.models.reranked))
        endpoint = f"{RUNS}/{run['id']}"
        self.assertEqual(self.client.get(endpoint, headers=self.other).status_code, 404)
        self.assertEqual(self.client.get(f"{endpoint}/export", headers=self.other).status_code, 404)
        self.checked(self.client.patch(f"{SETS}/{dataset['id']}", headers=self.owner, json={"name": "改名后"}))
        self.assertEqual(self.client.delete(f"{SETS}/{dataset['id']}", headers=self.owner).status_code, 204)
        exported = self.client.get(f"{endpoint}/export?format=json", headers=self.owner)
        self.assertEqual(self.checked(exported), report)
        markdown = self.client.get(f"{endpoint}/export?format=markdown", headers=self.owner)
        self.assertEqual(markdown.status_code, 200, markdown.text)
        self.assertIn(f"evaluation-{run['id']}.md", markdown.headers["content-disposition"])
        for key in (run["id"], QUESTION, "Recall@10", "冻结用例", '"电池"'):
            self.assertIn(key, markdown.text)
        self.assertEqual(self.checked(self.client.get(RUNS, headers=self.owner))[0]["id"], run["id"])
        self.client.portal.call(self.unpublish, doc)
        self.assertEqual(self.client.get(f"{endpoint}/export", headers=self.owner).status_code, 409)

    def test_retrieval_only_and_dependency_failure_are_not_qa_scores(self):
        doc, _, _ = self.fixtures()
        dataset = self.create_set(cases=[
            {"question": QUESTION, "expected_doc_ids": [doc]},
            {"question": "未知问题", "expected_abstain": True},
        ])
        params = {"mode": "retrieval", "search_mode": "keyword", "rerank_enabled": False}
        url = f"{SETS}/{dataset['id']}/runs"
        headers = {**self.owner, "Idempotency-Key": "one-run"}
        original = self.checked(self.client.post(url, headers=headers, json=params), 202)
        self.assertEqual(self.checked(self.client.post(url, headers=headers, json=params), 202)["id"], original["id"])
        conflict = self.client.post(url, headers=headers, json={**params, "top_k": 10})
        self.assertEqual((conflict.status_code, conflict.json()["detail"]), (409, "idempotency_key_body_mismatch"))
        retrieval = self.completed(original)
        self.assertEqual(retrieval["run"]["status"], "completed")
        self.assertEqual(self.services.models.questions, [])
        self.assertEqual(retrieval["metrics"]["recall_at_10"], 1)
        self.assertIsNone(retrieval["metrics"]["correct_abstain_rate"])
        self.assertIsNone(retrieval["metrics"]["citation_accuracy"])
        self.services.indexes.fail_read = True
        report = self.completed(self.queue(dataset, mode="qa"))
        self.assertEqual(report["run"]["status"], "failed")
        self.assertEqual(report["metrics"]["unscored_errors"], 2)
        self.assertIsNone(report["metrics"]["recall_at_10"])
        self.assertIsNone(report["metrics"]["correct_abstain_rate"])
        self.assertTrue(all(row["error_code"] == "retrieval_unavailable" for row in report["results"]))

    def test_corpus_change_interrupts_run_without_publishing_mixed_results(self):
        doc, _, _ = self.fixtures()
        dataset = self.create_set(cases=[{"question": QUESTION, "expected_doc_ids": [doc]}])

        async def move_generation():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(KnowledgeBase).values(active_generation=2))

        self.services.models.before_chat = move_generation
        report = self.completed(self.queue(dataset, mode="qa"))
        self.assertEqual(report["run"]["error_code"], "eval_corpus_changed")
        self.assertEqual(report["snapshot"]["generation"], 1)
        self.assertEqual(report["results"], [])
        self.assertIsNone(report["metrics"])
