# Tests the two chat protocols, hot switching and local-only embedding/rerank with mock transport.

import json
import secrets
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import HttpUrl, SecretStr
from sqlalchemy import select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import FACT, TestModels

from app.errors import DependencyError
from app.model_connections import approved_url
from app.model_runtime import ModelRuntime, ModelTarget
from app.models import ConfigAudit, ModelConnection, User

MODELS = f"{support.API}/admin/model-connections"
URL = "https://api.deepseek.com"
MODEL = "deepseek-flash"


class MockChatModels(TestModels):
    """Keep local index fixtures and run the real chat/probe adapters against HTTP mock responses."""

    def __init__(self, settings):
        super().__init__(settings)
        self.runtime = ModelRuntime(settings)
        self.requests = []
        self.response = None

    async def install_mock(self):
        await self.runtime.close()
        self.runtime.client = httpx.AsyncClient(
            transport=httpx.MockTransport(self.respond), trust_env=False, follow_redirects=False,
        )

    def respond(self, request):
        self.requests.append(request)
        if self.response is not None:
            return self.response(request)
        data = json.loads(request.content)
        latest = data["messages"][-1]["content"]
        sources = json.loads(latest)["sources"] if latest.startswith('{"question"') else []
        claims = [{"claim": "每 90 天检查", "short_quote": FACT, "evidence_id": sources[0]["evidence_id"]}] if sources else []
        content = json.dumps({"claims": claims})
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(200, json={"message": {"content": content}})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 23, "completion_tokens": 9},
        })

    async def chat(self, messages, **options):
        return await self.runtime.chat(messages, **options)

    async def probe(self, purpose, target):
        return await self.runtime.probe(purpose, target)

    async def close(self):
        await self.runtime.close()


class ChatProtocols(support.IsolatedBackendCase):
    models_factory = MockChatModels

    def setUp(self):
        super().setUp()
        self.admin = self.login()
        self.settings.model_connection_allowlist = [HttpUrl(URL)]
        self.settings.model_fernet_keys = {"v1": SecretStr(Fernet.generate_key().decode())}
        self.client.portal.call(self.promote)
        self.client.portal.call(self.services.models.install_mock)
        self.mock = self.services.models

    async def promote(self):
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).where(User.username == support.VEHICLE_ACCOUNT).values(is_admin=True))

    def save_chat(self, **overrides):
        body = {"base_url": URL, "model": MODEL, "protocol": "openai", "revision": 0, **overrides}
        return self.client.put(f"{MODELS}/chat", headers=self.admin, json=body)

    def test_exact_url_allowlist_rejects_unlisted_paths_and_unsafe_addresses(self):
        self.assertFalse(approved_url(HttpUrl(URL + "/"), self.settings, "chat", "openai"))
        self.assertTrue(approved_url(self.settings.ollama_url, self.settings, "chat"))
        for value in (URL + "/v1", URL + ".other.test", URL + "?x=1", URL + "#fragment", "http://api.deepseek.com",
                      "https://person@api.deepseek.com", "https://8.8.8.8"):
            with self.subTest(value=value), self.assertRaises(HTTPException) as error:
                approved_url(HttpUrl(value), self.settings, "chat", "openai")
            self.assertEqual(error.exception.detail, "model_url_not_allowed")
        for purpose in ("embed", "rerank"):
            result = self.client.put(f"{MODELS}/{purpose}", headers=self.admin, json={
                "base_url": URL, "model": MODEL, "protocol": "openai", "revision": 0,
            })
            self.assertEqual((result.status_code, result.json()["detail"]), (422, "model_protocol_not_allowed"))
        self.assertEqual(self.save_chat().json()["detail"], "model_key_required")
        private = HttpUrl("https://192.168.1.15/models/")
        self.settings.model_connection_allowlist.append(private)
        self.assertFalse(approved_url(private, self.settings, "embed"))

    def test_openai_request_body_base_paths_and_provider_usage(self):
        generic = "https://provider.test"

        async def send(base):
            return await self.mock.runtime.chat([{"role": "user", "content": "返回空数组"}],
                                                target=ModelTarget(HttpUrl(base), MODEL, protocol="openai"))
        for base, path in ((generic, "/chat/completions"), (generic + "/v1/", "/v1/chat/completions")):
            with self.subTest(base=base):
                result = self.client.portal.call(send, base)
                self.assertEqual((result.token_in, result.token_out), (23, 9))
                request = self.mock.requests[-1]
                self.assertEqual(request.url.path, path)
                self.assertEqual(request.headers["content-type"], "application/json")
                body = json.loads(request.content)
                self.assertEqual(set(body), {"model", "messages", "stream", "temperature", "max_tokens", "response_format"})
                self.assertEqual(body["model"], MODEL)
                self.assertEqual(body["max_tokens"], self.settings.chat_output)
                self.assertFalse(body["stream"])
                self.assertEqual(body["response_format"], {"type": "json_object"})
                self.assertIn("json schema", body["messages"][0]["content"])
                self.assertIn('"short_quote"', body["messages"][0]["content"])

    def test_deepseek_uses_the_citation_budget_for_the_json_answer(self):
        def respond(request):
            body = json.loads(request.content)
            if body.get("thinking") != {"type": "disabled"}:
                return httpx.Response(200, json={
                    "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                })
            self.assertEqual(body["max_tokens"], self.settings.chat_output)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"claims":[{"claim":"巡检","short_quote":"每年巡检。","evidence_id":"sample"}]}'},
                             "finish_reason": "stop"}],
            })

        self.mock.response = respond

        async def send():
            return await self.mock.runtime.chat([], target=ModelTarget(HttpUrl(URL + "/v1/"), MODEL, protocol="openai"))

        result = self.client.portal.call(send)
        self.assertEqual(result[0].short_quote, "每年巡检。")
        self.assertEqual(self.mock.requests[-1].url.path, "/v1/chat/completions")

    def test_openai_rejects_truncated_empty_and_malformed_content(self):
        async def send():
            return await self.mock.runtime.chat([], target=ModelTarget(HttpUrl(URL), MODEL, protocol="openai"))
        for content, reason in [('{"claims":[]}', "length"), ("  ", "stop"), (None, "stop"), ("{", "stop"), ('{"claims":true}', "stop")]:
            with self.subTest(content=content, reason=reason):
                self.mock.response = lambda _: httpx.Response(200, json={
                    "choices": [{"message": {"content": content}, "finish_reason": reason}],
                })
                with self.assertRaises(DependencyError) as error:
                    self.client.portal.call(send)
                self.assertEqual(error.exception.code, "chat_response_invalid")

    def test_probe_statuses_timeouts_and_redirects_use_safe_codes(self):
        target = ModelTarget(HttpUrl(URL), MODEL, protocol="openai")
        cases = [(401, "model_probe_auth_failed"), (403, "model_probe_auth_failed"), (404, "model_probe_not_found"),
                 (400, "model_probe_unsupported"), (422, "model_probe_unsupported"), (302, "model_probe_redirect")]
        for status, code in cases:
            self.mock.response = lambda _: httpx.Response(status, headers={"Location": URL + "/elsewhere"})
            count = len(self.mock.requests)
            with self.assertRaises(DependencyError) as probe_error:
                self.client.portal.call(self.mock.runtime.probe, "chat", target)
            self.assertEqual(probe_error.exception.code, code)
            self.assertEqual(len(self.mock.requests), count + 1)

        def timeout(request):
            raise httpx.ReadTimeout("mock timeout", request=request)
        self.mock.response = timeout
        with self.assertRaises(DependencyError) as probe_error:
            self.client.portal.call(self.mock.runtime.probe, "chat", target)
        self.assertEqual(probe_error.exception.code, "model_probe_timeout")

        async def chat():
            return await self.mock.runtime.chat([], target=target)
        with self.assertRaises(DependencyError) as runtime_error:
            self.client.portal.call(chat)
        self.assertEqual(runtime_error.exception.code, "chat_model_unavailable")
        self.mock.response = lambda _: httpx.Response(401)
        with self.assertRaises(DependencyError) as runtime_error:
            self.client.portal.call(chat)
        self.assertEqual(runtime_error.exception.code, "chat_model_unavailable")

    def test_save_activates_next_chat_and_switching_back_preserves_local_request(self):
        self.upload(self.admin, "fixture.txt", FACT)
        self.assertTrue(self.client.portal.call(self.worker.run_once))

        def ask():
            response = self.client.post(f"{support.API}/chat", headers=self.admin, json={"question": "电池多久检查？"})
            return support.ordered_events(response)

        self.assertEqual(ask()[-1].data["outcome"], "answered")
        self.assertEqual(self.mock.requests[-1].url.path, "/api/chat")
        credential = secrets.token_urlsafe(24)
        saved = self.save_chat(key_action="replace", api_key=credential)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["protocol"], "openai")
        self.assertNotIn(credential, saved.text)
        probe = self.client.post(f"{MODELS}/chat/test", headers=self.admin)
        self.assertTrue(probe.json()["ok"], probe.text)
        self.assertTrue(any('{"claims":[]}' in message["content"]
                            for message in json.loads(self.mock.requests[-1].content)["messages"]))
        events = ask()
        self.assertEqual(events[-1].data["outcome"], "answered")
        self.assertEqual(next(event.data["text"] for event in events if event.name == "delta"), FACT)
        self.assertEqual(self.mock.requests[-1].url.path, "/chat/completions")
        self.assertEqual(self.mock.requests[-1].headers["authorization"], f"Bearer {credential}")

        async def stored():
            async with self.services.db.sessions() as session:
                row = await session.get(ModelConnection, (self.settings.tenant_id, self.settings.kb_id, "chat"))
                audits = (await session.scalars(select(ConfigAudit.outcome).where(ConfigAudit.action == "model_save"))).all()
                return row.key_ciphertext, audits
        ciphertext, audits = self.client.portal.call(stored)
        self.assertNotEqual(ciphertext, credential)
        self.assertEqual(audits, ["replace:openai"])
        back = self.client.put(f"{MODELS}/chat", headers=self.admin, json={
            "base_url": str(self.settings.ollama_url), "model": self.settings.chat_model, "key_action": "clear", "revision": 1,
        })
        self.assertEqual(back.json()["protocol"], "ollama")
        self.assertFalse(back.json()["key_configured"])
        self.assertEqual(ask()[-1].data["outcome"], "answered")
        local = self.mock.requests[-1]
        self.assertEqual(local.url.path, "/api/chat")
        self.assertNotIn("authorization", local.headers)
        self.assertIs(json.loads(local.content)["think"], False)


class ProtocolMigration(unittest.TestCase):
    def test_revision_upgrade_defaults_legacy_rows_and_downgrade_preserves_local_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = support.isolated_settings(Path(folder))
            config = Config(str(support.BACKEND / "alembic.ini"))
            before = "0009_access_observability"
            with patch("app.settings.get_settings", return_value=settings):
                command.upgrade(config, before)
                with closing(sqlite3.connect(settings.database_path)) as db, db:
                    db.execute("INSERT INTO model_connections (tenant_id, kb_id, purpose, base_url, model, revision) "
                               "VALUES ('local', 'manuals', 'chat', 'http://127.0.0.1:11434', 'original-model', 7)")
                command.upgrade(config, "head")
                with closing(sqlite3.connect(settings.database_path)) as db:
                    self.assertEqual(db.execute("SELECT protocol, model, revision FROM model_connections").fetchone(),
                                     ("ollama", "original-model", 7))
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute("UPDATE model_connections SET protocol='unknown'")
                with closing(sqlite3.connect(settings.database_path)) as db, db:
                    db.execute("UPDATE model_connections SET protocol='openai'")
                with self.assertRaisesRegex(RuntimeError, "Switch OpenAI chat connections"):
                    command.downgrade(config, before)
                with closing(sqlite3.connect(settings.database_path)) as db, db:
                    db.execute("UPDATE model_connections SET protocol='ollama'")
                command.downgrade(config, before)
                with closing(sqlite3.connect(settings.database_path)) as db:
                    self.assertEqual(db.execute("SELECT model, revision FROM model_connections").fetchone(), ("original-model", 7))
                    self.assertNotIn("protocol", {row[1] for row in db.execute("PRAGMA table_info(model_connections)")})
