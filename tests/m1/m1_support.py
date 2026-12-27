# Supplies temporary database, fake services, and ordered SSE readers for M1 tests.

import json
import os
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from test_backend_api import BACKEND, PASSWORD, TestIndexes, TestModels

from app.auth import password_hasher
from app.main import create_app
from app.models import Chunk, Department, Document, User
from app.settings import Settings
from app.worker import Worker

API = "/api/v1"
VEHICLE_ACCOUNT = "vehicle-reviewer"
OFFICE_ACCOUNT = "office-reviewer"


def isolated_settings(root: Path) -> Settings:
    """Load test paths and endpoints from an isolated set of KB environment variables."""
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("KB_")}
    environment.update({
        "KB_DATABASE_PATH": str(root / "db.sqlite3"),
        "KB_CHECKPOINT_PATH": str(root / "graph.sqlite3"),
        "KB_ORIGINALS_DIR": str(root / "originals"),
        "KB_SWAGGER_DIR": str(root / "swagger"),
        "KB_FRONTEND_DIR": str(root / "frontend"),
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
    })
    with patch.dict(os.environ, environment, clear=True):
        return Settings(_env_file=None)


@dataclass(frozen=True)
class EventFrame:
    id: int
    name: str
    data: dict


def ordered_events(response: Response) -> list[EventFrame]:
    """Decode SSE frames in arrival order while ignoring comment heartbeats."""
    response.raise_for_status()
    if not response.headers["content-type"].startswith("text/event-stream"):
        raise AssertionError("Expected an SSE response")
    result = []
    for block in response.text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        data = []
        for line in block.splitlines():
            key, _, value = line.partition(":")
            if key == "data":
                data.append(value.removeprefix(" "))
            elif key in {"id", "event"}:
                fields[key] = value.strip()
        if data:
            result.append(EventFrame(int(fields["id"]), fields["event"], json.loads("\n".join(data))))
    return result


class IsolatedBackendCase(unittest.TestCase):
    """Exercise the real API and migrations while replacing external adapters."""

    indexes_factory = TestIndexes
    models_factory = TestModels

    def setUp(self) -> None:
        with_store = tempfile.TemporaryDirectory(prefix="kb-m1-test-")
        self.addCleanup(with_store.cleanup)
        self.settings = isolated_settings(Path(with_store.name))
        with patch("app.settings.get_settings", return_value=self.settings):
            command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")

        self.client = self.enterContext(TestClient(create_app(
            self.settings, indexes_factory=self.indexes_factory, models_factory=self.models_factory,
        )))
        self.services = self.client.app.state.services
        self.worker = Worker(self.settings, self.services.db, self.services.indexes, self.services.models)
        self.client.portal.call(self._seed_accounts)

    async def _seed_accounts(self) -> None:
        """Provision independent departments without production credentials."""
        hashed_password = password_hasher.hash(PASSWORD)
        async with self.services.db.sessions.begin() as session:
            for account in (VEHICLE_ACCOUNT, OFFICE_ACCOUNT):
                department_id = str(uuid4())
                session.add(Department(id=department_id, tenant_id=self.settings.tenant_id, name=account))
                await session.flush()
                session.add(User(
                    id=str(uuid4()), tenant_id=self.settings.tenant_id, department_id=department_id,
                    username=account, password_hash=hashed_password, active=True,
                ))

    def login(self, account: str = VEHICLE_ACCOUNT) -> dict[str, str]:
        """Use the normal account-password API to obtain an authenticated test header."""
        response = self.client.post(f"{API}/auth/login", json={"username": account, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def upload(self, headers: dict[str, str], filename: str, source: str) -> dict:
        """Upload one source through the public API and return its queued metadata."""
        result = self.client.post(
            f"{API}/documents", headers=headers, files={"file": (filename, source.encode("utf-8"))},
        )
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()

    async def read_document(self, doc_id: str) -> Document:
        """Read a committed stage snapshot using a fresh database session."""
        async with self.services.db.sessions() as session:
            return (await session.scalars(select(Document).where(Document.id == doc_id))).one()

    async def read_chunks(self, doc_id: str) -> list[Chunk]:
        """Read the persisted source anchors in their original order."""
        async with self.services.db.sessions() as session:
            return list((await session.scalars(
                select(Chunk).where(Chunk.document_id == doc_id).order_by(Chunk.ordinal)
            )).all())
