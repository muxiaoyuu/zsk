# Exercises M1 API authorization, durable ingestion, and verified SSE using isolated stores.

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import update

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from app.auth import password_hasher
from app.errors import DependencyError
from app.main import create_app
from app.model_runtime import Claim
from app.models import Department, IngestJob, User
from app.settings import Settings, get_settings
from app.worker import Worker

FACT = "动力电池每隔 90 天检查一次。"
PRIVATE_FACT = "行政部门门禁工单编号为 ADMIN-2398。"
PASSWORD = "scope-test-password"


class TestIndexes:
    """Deliberately return cross-department IDs to test SQL defense in depth."""

    def __init__(self, _) -> None:
        self.chunks = {}
        self.fail_read = False
        self.fail_dense = False
        self.fail_write = False

    async def close(self) -> None:
        pass

    async def ensure_indexes(self, scope=None) -> None:
        if self.fail_write:
            raise DependencyError("keyword_index_unavailable")

    async def write(self, batch) -> None:
        self.chunks.update({row.chunk_id: row for row in batch})

    async def bm25(self, *_):
        if self.fail_read:
            raise DependencyError("keyword_search_unavailable")
        return [{"chunk_id": item, "score": 4.0} for item in self.chunks]

    async def dense(self, *_):
        if self.fail_dense:
            raise DependencyError("vector_search_unavailable")
        return await self.bm25(None, None)


class TestModels:
    """Return deterministic model responses without assuming local containers are running."""

    def __init__(self, _) -> None:
        self.reranked = []

    async def close(self) -> None:
        pass

    async def embed(self, inputs):
        return [[1.0] * 1024 for _ in inputs]

    async def rerank(self, question, documents):
        self.reranked.extend(documents)
        return {index: 3.0 for index in range(len(documents))}

    async def chat(self, messages):
        payload = json.loads(messages[-1]["content"])
        if "火星" in payload["question"]:
            return [Claim(claim="编造的答案", short_quote="编造的答案", evidence_id=payload["sources"][0]["evidence_id"])]
        return [
            Claim(claim=FACT, short_quote=FACT, evidence_id=source["evidence_id"])
            for source in payload["sources"] if FACT in source["text"]
        ]


def read_events(text: str) -> dict[str, list[dict]]:
    """Parse the server's SSE event type and payload without a live browser dependency."""
    results = {}
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        if lines and lines[0].startswith("id:"):
            results.setdefault(lines[1][7:], []).append(json.loads(lines[2][6:]))
    return results


class BackendAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        env = {
            "KB_DATABASE_PATH": str(root / "db.sqlite3"),
            "KB_CHECKPOINT_PATH": str(root / "graph.sqlite3"),
            "KB_ORIGINALS_DIR": str(root / "originals"),
            "KB_SWAGGER_DIR": str(root / "swagger"),
            "KB_TENANT_ID": "test",
            "KB_KB_ID": "test",
            "KB_INDEX_GENERATION": "1",
            "KB_CONFIG_REV": "1",
            "KB_ES_URL": "http://127.0.0.1:1",
            "KB_ES_INDEX": "kb-test",
            "KB_MILVUS_URL": "http://127.0.0.1:1",
            "KB_MILVUS_COLLECTION": "kb_test",
            "KB_OLLAMA_URL": "http://127.0.0.1:1",
            "KB_EMBED_URL": "http://127.0.0.1:2",
            "KB_RERANK_URL": "http://127.0.0.1:3",
            "KB_CHAT_MODEL": "qwen3:4b-q4_K_M",
            "KB_EMBED_MODEL": "bge-m3:latest",
            "KB_RERANK_MODEL": "bge-reranker-v2-m3",
            "KB_QUERY_TIMEOUT": "0.3",
            "KB_EMBED_TIMEOUT": "0.3",
        }
        get_settings.cache_clear()
        self.addCleanup(get_settings.cache_clear)
        clean_environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("KB_")}
        with patch.dict(os.environ, {**clean_environment, **env}, clear=True):
            command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")
            self.settings = Settings(_env_file=None)
        self.client = self.enterContext(TestClient(create_app(
            self.settings, indexes_factory=TestIndexes, models_factory=TestModels
        )))
        self.services = self.client.app.state.services
        self.worker = Worker(self.settings, self.services.db, self.services.indexes, self.services.models)
        self.client.portal.call(self.seed_accounts)

    async def seed_accounts(self) -> None:
        """Create two real account rows in separate departments."""
        async with self.services.db.sessions.begin() as session:
            for name in ("vehicle-reviewer", "office-reviewer"):
                dept = str(uuid4())
                session.add(Department(id=dept, tenant_id=self.settings.tenant_id, name=name))
                await session.flush()
                session.add(User(
                    id=str(uuid4()), tenant_id=self.settings.tenant_id, department_id=dept, username=name,
                    password_hash=password_hasher.hash(PASSWORD), active=True,
                ))

    def login(self, username: str) -> dict:
        response = self.client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def upload(self, headers: dict, filename: str, text: str, key: str | None = None) -> dict:
        extra = {"Idempotency-Key": key} if key else {}
        response = self.client.post(
            "/api/v1/documents", headers={**headers, **extra}, files={"file": (filename, text.encode("utf-8"))}
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def test_department_acl_verified_answer_and_no_evidence(self) -> None:
        self.assertEqual(self.client.get("/documents").status_code, 401)
        self.assertEqual(self.client.post("/chat", json={"question": "检查频率？"}).status_code, 401)
        first = self.login("vehicle-reviewer")
        second = self.login("office-reviewer")
        initial = self.upload(first, "保养.md", f"# 电池保养\n\n{FACT}", "vehicle-first")
        self.assertEqual(initial["vector_status"], "pending")
        repeat = self.upload(first, "保养.md", f"# 电池保养\n\n{FACT}", "vehicle-first")
        self.assertEqual(repeat["id"], initial["id"])
        self.upload(second, "office.txt", PRIVATE_FACT)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertTrue(self.client.portal.call(self.worker.run_once))

        docs = self.client.get("/api/v1/documents", headers=first).json()["items"]
        self.assertEqual([doc["id"] for doc in docs], [initial["id"]])
        self.assertEqual([docs[0][name] for name in ("parse_status", "chunk_status", "vector_status")],
                         ["succeeded"] * 3)
        response = self.client.post("/api/v1/chat", headers=first, json={"question": "动力电池多久检查一次？"})
        self.assertEqual(response.status_code, 200, response.text)
        events = read_events(response.text)
        self.assertEqual(events["done"][0]["outcome"], "answered")
        self.assertEqual(events["delta"][0]["text"], FACT)
        citation = events["citations"][0]["items"][0]
        self.assertEqual((citation["filename"], citation["line_start"], citation["heading"]), ("保养.md", 3, "电池保养"))
        self.assertNotIn(PRIVATE_FACT, " ".join(self.services.models.reranked))
        self.assertEqual(self.client.get(citation["source_url"], headers=first).json()["quote"], FACT)
        self.assertEqual(self.client.get(citation["source_url"], headers=second).status_code, 404)
        session = events["done"][0]["session_id"]
        self.assertEqual(self.client.post("/chat", headers=second, json={
            "session_id": session, "question": "动力电池多久检查一次？",
        }).status_code, 404)
        no_evidence = read_events(self.client.post("/chat", headers=first, json={
            "session_id": session, "question": "火星的气温是多少？",
        }).text)
        self.assertEqual(no_evidence["done"][0]["outcome"], "no_evidence")
        self.assertEqual(no_evidence["delta"][0]["text"], "知识库中未找到相关内容")
        self.assertNotIn("citations", no_evidence)

    def test_outage_reports_error_and_the_job_retries(self) -> None:
        first = self.login("vehicle-reviewer")
        self.upload(first, "sample.txt", FACT)
        self.services.indexes.fail_write = True
        self.services.indexes.fail_read = True
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        doc = self.client.get("/documents", headers=first).json()["items"][0]
        self.assertEqual((doc["parse_status"], doc["chunk_status"], doc["vector_status"]),
                         ("succeeded", "succeeded", "failed"))
        self.assertEqual(doc["error_code"], "keyword_index_unavailable")
        events = read_events(self.client.post("/chat", headers=first, json={"question": "动力电池？"}).text)
        self.assertEqual(events["error"][0]["outcome"], "retrieval_unavailable")
        self.assertNotIn("delta", events)
        self.services.indexes.fail_write = False

        async def job_due():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(IngestJob).values(next_at=0))

        self.client.portal.call(job_due)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.assertEqual(self.client.get("/documents", headers=first).json()["items"][0]["vector_status"], "succeeded")

    def test_one_failed_lane_can_answer_with_verified_evidence(self) -> None:
        first = self.login("vehicle-reviewer")
        self.upload(first, "sample.txt", FACT)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        self.services.indexes.fail_dense = True
        events = read_events(self.client.post("/chat", headers=first, json={"question": "动力电池？"}).text)
        self.assertEqual(events["delta"][0]["text"], FACT)
        self.assertTrue(events["done"][0]["degraded"])


if __name__ == "__main__":
    unittest.main()
