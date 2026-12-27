# Verifies administrator settings, ingestion parity and encrypted synthetic model probes.

import json
import sys
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from pydantic import HttpUrl, SecretStr
from sqlalchemy import select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import TestModels

from app.model_runtime import ModelRuntime
from app.models import ConfigAudit, ModelConnection, User

CHUNKS = f"{support.API}/admin/kb/chunk-settings"
PREVIEW = f"{support.API}/admin/kb/chunk-previews"
MODELS = f"{support.API}/admin/model-connections"
SAMPLE = "# 巡检手册\n" + "\n".join(f"记录第 {n:02} 次巡检并归档。" for n in range(12))
TEST_KEY = "integration-key-plaintext"


class ProbeModels(TestModels):
    """Keep M1's fake inference while using the real connector for every probe."""

    def __init__(self, settings):
        super().__init__(settings)
        self.runtime = ModelRuntime(settings)
        self.requests = []
        self.next_status = 200
        self.bad_dimensions = False

    async def install_mock_transport(self):
        await self.runtime.close()
        self.runtime.client = httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=httpx.MockTransport(self.respond),
        )

    def respond(self, request):
        self.requests.append(request)
        if self.next_status != 200:
            return httpx.Response(self.next_status, json={"upstream": TEST_KEY}, headers={"Location": "/elsewhere"})
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(200, json={"message": {"content": '{"claims":[]}'}})
        if request.url.path.endswith("/api/embed"):
            return httpx.Response(200, json={"embeddings": [[0.1] * (4 if self.bad_dimensions else 1024)]})
        return httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 3.0}, {"index": 1, "relevance_score": -1.0},
        ]})

    async def probe(self, purpose, target):
        return await self.runtime.probe(purpose, target)

    async def close(self):
        await self.runtime.close()


class AdminConfiguration(support.IsolatedBackendCase):
    models_factory = ProbeModels

    def setUp(self):
        super().setUp()
        self.owner = self.login()
        self.member = self.login(support.OFFICE_ACCOUNT)
        self.client.portal.call(self.promote)
        self.client.portal.call(self.services.models.install_mock_transport)

    async def promote(self):
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).where(User.username == support.VEHICLE_ACCOUNT).values(is_admin=True))

    def enable_encryption(self) -> str:
        key = Fernet.generate_key().decode()
        self.settings.model_fernet_keys = {"v1": SecretStr(key)}
        return key

    async def saved_chat(self):
        async with self.services.db.sessions() as session:
            return await session.get(ModelConnection, (self.settings.tenant_id, self.settings.kb_id, "chat"))

    def save_chat(self, **overrides):
        body = {"base_url": str(self.settings.ollama_url), "model": "local-chat:sample", "revision": 0, **overrides}
        return self.client.put(f"{MODELS}/chat", headers=self.owner, json=body)

    def test_every_configuration_route_requires_an_administrator(self):
        for method, url in (
            ("GET", CHUNKS), ("PUT", CHUNKS), ("POST", PREVIEW), ("GET", MODELS),
            ("PUT", f"{MODELS}/chat"), ("POST", f"{MODELS}/chat/test"),
        ):
            with self.subTest(method=method, url=url):
                self.assertEqual(self.client.request(method, url).status_code, 401)
                self.assertEqual(self.client.request(method, url, headers=self.member).status_code, 403)

    def test_preview_and_later_worker_use_the_same_saved_profile(self):
        current = self.client.get(CHUNKS, headers=self.owner).json()
        self.assertEqual(current, {"revision": 0, "size_tokens": 500, "overlap_tokens": 60})
        older = self.upload(self.owner, "before.md", SAMPLE)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        parameters = {"size_tokens": 64, "overlap_tokens": 10}
        preview = self.client.post(PREVIEW, headers=self.owner, json={
            "text": SAMPLE, "format": "markdown", "parameters": parameters,
        }).json()
        self.assertGreater(preview["chunk_count"], 1)
        self.assertEqual(self.client.get(CHUNKS, headers=self.owner).json(), current)
        written = self.client.put(CHUNKS, headers=self.owner, json={**parameters, "revision": 0})
        self.assertEqual(written.status_code, 200, written.text)
        self.assertEqual(written.json()["revision"], 1)
        self.assertEqual(self.client.put(CHUNKS, headers=self.owner, json={**parameters, "revision": 0}).status_code, 409)
        self.assertEqual(self.client.put(CHUNKS, headers=self.owner,
                                        json={**parameters, "revision": 1, "overlap_tokens": 64}).status_code, 422)
        later = self.upload(self.owner, "after.md", SAMPLE)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        old_chunks = self.client.portal.call(self.read_chunks, older["id"])
        new_chunks = self.client.portal.call(self.read_chunks, later["id"])
        self.assertLess(len(old_chunks), len(new_chunks))
        self.assertEqual([(row.text, row.heading, row.line_start, row.line_end) for row in new_chunks], [
            (item["excerpt"], item["heading"], item["line_start"], item["line_end"]) for item in preview["items"]
        ])
        default_preview = self.client.post(PREVIEW, headers=self.owner, json={"text": SAMPLE, "format": "markdown"})
        self.assertEqual(default_preview.json(), preview)

    def test_secret_is_encrypted_masked_and_only_sent_to_the_approved_service(self):
        self.assertEqual(self.save_chat(key_action="replace", api_key=TEST_KEY).status_code, 503)
        encryption_key = self.enable_encryption()
        saved = self.save_chat(key_action="replace", api_key=TEST_KEY)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["key_mask"], "••••••••")
        self.assertNotIn(TEST_KEY, saved.text)
        self.assertEqual(saved.headers["cache-control"], "no-store")
        listed = self.client.get(MODELS, headers=self.owner)
        self.assertNotIn(TEST_KEY, listed.text)
        row = self.client.portal.call(self.saved_chat)
        self.assertEqual(row.key_version, "v1")
        self.assertNotEqual(row.key_ciphertext, TEST_KEY)
        self.assertEqual(Fernet(encryption_key).decrypt(row.key_ciphertext.encode()).decode(), TEST_KEY)
        result = self.client.post(f"{MODELS}/chat/test", headers=self.owner)
        self.assertTrue(result.json()["ok"], result.text)
        request = self.services.models.requests[-1]
        self.assertEqual(request.url.path, "/api/chat")
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TEST_KEY}")
        self.assertEqual(json.loads(request.content)["model"], "local-chat:sample")
        self.assertEqual(self.save_chat(model="updated-chat", revision=1).status_code, 200)
        self.assertEqual(self.client.portal.call(self.saved_chat).key_ciphertext, row.key_ciphertext)
        result = self.save_chat(key_action="clear", revision=2)
        self.assertFalse(result.json()["key_configured"])
        self.assertIsNone(self.client.portal.call(self.saved_chat).key_ciphertext)

    def test_address_changes_redirects_and_upstream_errors_never_expose_keys(self):
        self.enable_encryption()
        self.save_chat(key_action="replace", api_key=TEST_KEY).raise_for_status()
        extra = HttpUrl("http://127.0.0.1:7777/approved/")
        self.settings.model_connection_allowlist = [extra]
        for address in ("http://example.com", "http://127.0.0.1:7778", "http://user:pass@127.0.0.1:1/"):
            self.assertEqual(self.save_chat(base_url=address, revision=1).json()["detail"], "model_url_not_allowed")
        denied = self.save_chat(base_url=str(extra), revision=1)
        self.assertEqual(denied.json()["detail"], "model_key_action_required")
        self.save_chat(base_url=str(extra), revision=1, key_action="replace", api_key=TEST_KEY).raise_for_status()
        for status, code in [(401, "model_probe_auth_failed"), (302, "model_probe_redirect"), (404, "model_probe_not_found")]:
            self.services.models.next_status = status
            count = len(self.services.models.requests)
            result = self.client.post(f"{MODELS}/chat/test", headers=self.owner)
            self.assertNotIn(TEST_KEY, result.text)
            self.assertEqual(result.json()["code"], code)
            self.assertEqual(len(self.services.models.requests), count + 1)
            self.assertEqual(self.services.models.requests[-1].url.path, "/approved/api/chat")

    def test_embedding_and_rerank_probes_validate_their_own_routes(self):
        for purpose, path in (("embed", "/api/embed"), ("rerank", "/v1/rerank")):
            result = self.client.post(f"{MODELS}/{purpose}/test", headers=self.owner)
            self.assertTrue(result.json()["ok"], result.text)
            self.assertEqual(self.services.models.requests[-1].url.path, path)
        self.services.models.bad_dimensions = True
        result = self.client.post(f"{MODELS}/embed/test", headers=self.owner)
        self.assertEqual(result.json()["code"], "embedding_response_invalid")

        async def audit_outcomes():
            async with self.services.db.sessions() as session:
                return (await session.scalars(select(ConfigAudit.outcome).order_by(ConfigAudit.id))).all()

        self.assertEqual(self.client.portal.call(audit_outcomes), ["ok", "ok", "embedding_response_invalid"])
