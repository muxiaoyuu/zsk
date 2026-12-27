# Exercises live SQL policy, stale index candidates, audit and usage without external services.

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
from m1_support import API, OFFICE_ACCOUNT, VEHICLE_ACCOUNT, IsolatedBackendCase, ordered_events
from test_backend_api import FACT, PASSWORD, TestModels

from app.acl import Scope
from app.admin_access import bump_permissions
from app.auth import password_hasher
from app.indexes import SearchIndexes
from app.model_runtime import MeasuredClaims, ModelRuntime
from app.models import AuditLog, TagPolicy, User

ADMIN = f"{API}/admin"
GRAPH = f"{ADMIN}/kb/graphrag"
QUESTION = "动力电池多久检查一次？"
CHILD_ACCOUNT = "child-reviewer"


class MeteredModels(TestModels):
    """Keep the existing answer fixture while emitting controlled provider counters."""

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = 0
        self.measured = True
        self.before_chat = None

    async def chat(self, messages):
        self.calls += 1
        if self.before_chat:
            await self.before_chat()
        claims = await super().chat(messages)
        if self.measured:
            return MeasuredClaims(claims, {"prompt_eval_count": 123, "eval_count": 27})
        return claims


class AccessAndObservability(IsolatedBackendCase):
    models_factory = MeteredModels

    def setUp(self) -> None:
        super().setUp()
        self.owner = self.login()
        self.other = self.login(OFFICE_ACCOUNT)
        self.root_id, self.other_department = self.client.portal.call(self.configure_admins)

    async def configure_admins(self):
        """Promote two independent administrators and leave all other users ordinary."""
        async with self.services.db.sessions.begin() as session:
            rows = dict((await session.execute(select(User.username, User.department_id))).all())
            await session.execute(update(User).values(is_admin=True))
            return rows[VEHICLE_ACCOUNT], rows[OFFICE_ACCOUNT]

    async def seed_member(self, username: str, department_id: str) -> str:
        """Create a fixture member without bypassing account login in tests."""
        async with self.services.db.sessions.begin() as session:
            user_id = str(uuid4())
            session.add(User(id=user_id, tenant_id=self.settings.tenant_id, department_id=department_id,
                             username=username, active=True, is_admin=False, password_hash=password_hasher.hash(PASSWORD)))
            return user_id

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def create_child(self, name="动力车间", parent_id=None):
        return self.checked(self.client.post(f"{ADMIN}/departments", headers=self.owner, json={
            "name": name, "parent_id": parent_id, "inherits_parent": True,
        }), 201)

    def fixture_document(self, headers=None):
        doc = self.upload(headers or self.owner, "电池维护.txt", FACT)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        return doc

    def setup_acl(self):
        child = self.create_child()
        member = self.client.portal.call(self.seed_member, CHILD_ACCOUNT, child["id"])
        child_headers = self.login(CHILD_ACCOUNT)
        doc = self.fixture_document()
        tag = self.checked(self.client.post(f"{ADMIN}/access-tags", headers=self.owner, json={"name": "电池资料"}), 201)
        allow = {"department_id": self.root_id, "effect": "allow", "inherit_to_children": True}
        self.checked(self.client.put(f"{ADMIN}/access-tags/{tag['id']}/rules", headers=self.owner, json={"rules": [allow]}))
        self.checked(self.client.put(f"{ADMIN}/documents/{doc['id']}/tags", headers=self.owner, json={"tag_ids": [tag["id"]]}))
        return child, member, child_headers, doc, tag, allow

    def ask(self, headers, question=QUESTION):
        response = self.client.post(f"{API}/chat", headers=headers, json={"question": question})
        return response, ordered_events(response)

    def document_ids(self, headers):
        return [row["id"] for row in self.checked(self.client.get(f"{API}/documents", headers=headers))["items"]]

    def test_tree_crud_parent_inheritance_library_and_cycle_boundary(self):
        child = self.create_child()
        grandchild = self.create_child("维修工位", child["id"])
        self.client.portal.call(self.seed_member, CHILD_ACCOUNT, child["id"])
        child_headers = self.login(CHILD_ACCOUNT)
        library = self.checked(self.client.post(f"{ADMIN}/kbs", headers=self.owner, json={"name": "设备库"}), 201)
        scope = {"X-KB-ID": library["id"]}
        doc = self.fixture_document({**self.owner, **scope})
        self.assertEqual(self.document_ids({**child_headers, **scope}), [doc["id"]])
        url = f"{ADMIN}/departments/{child['id']}"
        self.assertEqual(self.client.put(url, headers=self.owner, json={
            "name": "动力车间", "parent_id": grandchild["id"],
        }).json(), {"detail": "department_cycle"})
        self.assertEqual(self.client.put(url, headers=self.other, json={"name": "不应修改"}).status_code, 404)
        self.checked(self.client.put(url, headers=self.owner, json={
            "name": "动力维修部", "parent_id": self.root_id, "inherits_parent": False,
        }))
        self.assertEqual(self.client.get(f"{API}/documents", headers={**child_headers, **scope}).status_code, 404)
        access = self.checked(self.client.get(f"{ADMIN}/access", headers=self.owner))
        self.assertIn("动力维修部", [row["name"] for row in access["departments"]])
        self.assertEqual(self.client.delete(url, headers=self.owner).status_code, 409)
        self.assertEqual(self.client.delete(f"{ADMIN}/departments/{grandchild['id']}", headers=self.owner).status_code, 204)

    def test_tag_revoke_blocks_old_index_replay_citations_and_existing_export(self):
        child, _, child_headers, doc, tag, allow = self.setup_acl()
        self.assertIn(doc["id"], self.document_ids(child_headers))
        response, before = self.ask(child_headers)
        citations = next(frame.data["items"] for frame in before if frame.name == "citations")
        session_id = response.headers["X-Session-ID"]
        run_id = response.headers["X-Run-ID"]
        ticket = self.checked(self.client.post(f"{API}/sessions/{session_id}/exports", headers=child_headers, json={
            "format": "json",
        }), 202)
        self.assertIn(FACT, self.client.get(ticket["download_url"], headers=child_headers).text)
        source = citations[0]["source_url"]
        self.assertEqual(self.client.get(source, headers=child_headers).status_code, 200)

        self.checked(self.client.put(f"{ADMIN}/access-tags/{tag['id']}/rules", headers=self.owner, json={
            "rules": [allow, {"department_id": child["id"], "effect": "deny"}],
        }))
        preview = self.checked(self.client.get(f"{ADMIN}/documents/{doc['id']}/access-preview", headers=self.owner,
                                              params={"department_id": child["id"]}))
        self.assertEqual(preview, {"library_visible": True, "document_visible": False, "index_ready": False})
        self.assertNotIn(doc["id"], self.document_ids(child_headers))
        self.assertIn(doc["id"], self.document_ids(self.owner))
        self.assertEqual(self.client.get(source, headers=child_headers).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/runs/{run_id}/events", headers=child_headers).json(),
                         {"detail": "access_changed"})
        history = self.checked(self.client.get(f"{API}/sessions/{session_id}/messages", headers=child_headers))
        answer = history["turns"][0]["answer"]
        self.assertEqual(answer["citations"], [])
        self.assertTrue(answer["segments"][0]["redacted"])
        export = self.checked(self.client.get(ticket["download_url"], headers=child_headers))
        self.assertNotIn(FACT, str(export))
        self.assertTrue(export["turns"][0]["answer"][0]["redacted"])
        self.assertTrue(self.services.indexes.chunks)
        count = self.services.models.calls
        _, replay = self.ask(child_headers)
        self.assertEqual(replay[-1].data["outcome"], "no_evidence")
        self.assertEqual(self.services.models.calls, count)
        self.assertNotIn(FACT, str(replay))

    def test_tags_require_allows_on_every_label_and_admin_cannot_cross_branch(self):
        child, _, child_headers, doc, tag, _ = self.setup_acl()
        restricted = self.checked(self.client.post(f"{ADMIN}/access-tags", headers=self.owner,
                                                   json={"name": "仅本部"}), 201)
        self.checked(self.client.put(f"{ADMIN}/access-tags/{restricted['id']}/rules", headers=self.owner, json={
            "rules": [{"department_id": self.root_id, "effect": "allow"}],
        }))
        endpoint = f"{ADMIN}/documents/{doc['id']}/tags"
        self.checked(self.client.put(endpoint, headers=self.owner, json={"tag_ids": [tag["id"], restricted["id"]]}))
        self.assertNotIn(doc["id"], self.document_ids(child_headers))
        self.assertIn(doc["id"], self.document_ids(self.owner))
        self.assertEqual(self.client.put(endpoint, headers=self.other, json={"tag_ids": []}).status_code, 404)
        self.assertEqual(self.client.get(f"{ADMIN}/access", headers=child_headers).status_code, 403)
        self.assertEqual(self.client.delete(f"{ADMIN}/access-tags/{restricted['id']}", headers=self.owner).status_code, 409)
        roles = f"{ADMIN}/access-tags/{restricted['id']}/rules"
        invalid = {"rules": [{"department_id": self.other_department, "effect": "allow"}]}
        self.assertEqual(self.client.put(roles, headers=self.owner, json=invalid).status_code, 404)
        self.checked(self.client.put(roles, headers=self.owner, json={
            "rules": [{"department_id": self.root_id, "effect": "allow", "inherit_to_children": True},
                      {"department_id": child["id"], "effect": "deny"}],
        }))
        self.assertNotIn(doc["id"], self.document_ids(child_headers))

    def test_moving_or_disabling_a_member_revokes_existing_tokens(self):
        child = self.create_child()
        member = self.client.portal.call(self.seed_member, CHILD_ACCOUNT, child["id"])
        headers = self.login(CHILD_ACCOUNT)
        url = f"{ADMIN}/users/{member}/access"
        values = {"department_id": self.root_id, "active": True}
        self.assertEqual(self.client.put(url, headers=self.other, json=values).status_code, 404)
        self.checked(self.client.put(url, headers=self.owner, json=values))
        self.assertEqual(self.client.get(f"{API}/auth/me", headers=headers).status_code, 401)
        renewed = self.login(CHILD_ACCOUNT)
        self.checked(self.client.put(url, headers=self.owner, json={**values, "active": False}))
        self.assertEqual(self.client.get(f"{API}/auth/me", headers=renewed).status_code, 401)
        login = self.client.post(f"{API}/auth/login", json={"username": CHILD_ACCOUNT, "password": PASSWORD})
        self.assertEqual(login.status_code, 401)
        self.checked(self.client.put(url, headers=self.owner, json=values))
        self.assertEqual(self.client.get(f"{API}/auth/me", headers=renewed).status_code, 401)

    def test_acl_change_during_generation_prevents_publication(self):
        child, _, child_headers, _, tag, _ = self.setup_acl()

        async def revoke():
            async with self.services.db.sessions.begin() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                session.add(TagPolicy(tag_id=tag["id"], department_id=child["id"],
                                      effect="deny", inherit_to_children=False))
                await bump_permissions(session, self.settings.tenant_id)

        self.services.models.before_chat = revoke
        _, events = self.ask(child_headers)
        self.assertEqual((events[-1].name, events[-1].data["code"]), ("error", "access_changed"))
        self.assertFalse(any(event.name in ("citations", "delta") for event in events))
        self.assertNotIn(FACT, str(events))

    def test_usage_scopes_observed_tokens_audit_and_both_export_formats(self):
        self.fixture_document()
        failed_secret = "ExampleDeniedPassword"
        self.assertEqual(self.client.post(f"{API}/auth/login", json={
            "username": VEHICLE_ACCOUNT, "password": failed_secret,
        }).status_code, 401)
        first, _ = self.ask(self.owner)
        self.services.models.measured = False
        self.ask(self.owner)
        self.services.indexes.fail_read = True
        self.ask(self.owner)
        session_id = first.headers["X-Session-ID"]
        ticket = self.checked(self.client.post(f"{API}/sessions/{session_id}/exports", headers=self.owner,
                                               json={"format": "markdown"}), 202)
        self.assertEqual(self.client.get(ticket["download_url"], headers=self.owner).status_code, 200)
        self.assertEqual(self.client.delete(f"{API}/sessions/{session_id}", headers=self.owner).status_code, 204)
        self.checked(self.client.put(GRAPH, headers=self.owner, json={"enabled": True, "revision": 0}))
        self.create_child()
        usage = self.checked(self.client.get(f"{ADMIN}/metrics", headers=self.owner))
        self.assertEqual((usage["runs"], usage["timed_runs"], usage["token_in"], usage["token_out"]), (3, 3, 123, 27))
        self.assertEqual((usage["token_in_runs"], usage["token_out_runs"]), (1, 1))
        self.assertEqual(usage["status_counts"], {"answered": 2, "retrieval_unavailable": 1})
        self.assertLessEqual(usage["p50_ms"], usage["p95_ms"])
        self.assertEqual(self.checked(self.client.get(f"{ADMIN}/metrics", headers=self.other))["runs"], 0)
        metric_export = self.checked(self.client.get(f"{ADMIN}/exports/usage?format=json", headers=self.owner))
        self.assertEqual(metric_export, usage)
        metric_md = self.client.get(f"{ADMIN}/exports/usage?format=markdown", headers=self.owner)
        self.assertIn('"token_in": 123', metric_md.text)
        logs = self.checked(self.client.get(f"{ADMIN}/audit-logs", headers=self.owner))
        actions = {row["action"] for row in logs["items"]}
        self.assertTrue({"login", "department_create", "conversation_export_create", "conversation_export_download",
                         "session_delete", "graphrag_config_update", "observability_export"} <= actions)
        self.assertTrue(any(row["result"] == "invalid_credentials" and row["actor_id"] for row in logs["items"]))
        self.assertNotIn(failed_secret, str(logs))
        self.assertNotIn(FACT, str(logs))
        self.assertNotIn("session_delete", self.client.get(f"{ADMIN}/audit-logs", headers=self.other).text)
        audit_data = self.checked(self.client.get(f"{ADMIN}/exports/audit?format=json", headers=self.owner))
        self.assertTrue(audit_data["items"][0]["request_id"])
        markdown = self.client.get(f"{ADMIN}/exports/audit?format=markdown", headers=self.owner)
        self.assertIn("session_delete", markdown.text)
        self.assertNotIn(failed_secret, markdown.text)

    def test_graph_defaults_off_reports_not_ready_and_preserves_text_path(self):
        self.fixture_document()
        snapshot = self.checked(self.client.get(GRAPH, headers=self.owner))
        self.assertEqual(snapshot, {"enabled": False, "revision": 0, "ready": False, "status": "disabled",
                                    "effective_path": "text_retrieval"})
        saved = self.checked(self.client.put(GRAPH, headers=self.owner, json={"enabled": True, "revision": 0}))
        self.assertEqual((saved["status"], saved["ready"]), ("not_ready", False))
        self.assertEqual(self.checked(self.client.post(f"{GRAPH}/test", headers=self.owner)), saved)
        self.assertEqual(self.client.put(GRAPH, headers=self.owner, json={"enabled": False, "revision": 0}).status_code, 409)
        library = self.checked(self.client.post(f"{ADMIN}/kbs", headers=self.owner, json={"name": "非图测试"}), 201)
        self.assertFalse(self.checked(self.client.get(GRAPH, headers={**self.owner, "X-KB-ID": library["id"]}))["enabled"])
        _, events = self.ask(self.owner)
        self.assertEqual(events[-1].data["outcome"], "answered")
        self.assertEqual(self.checked(self.client.put(GRAPH, headers=self.owner, json={"enabled": False, "revision": 1}))["revision"], 2)

    def test_append_only_audit_and_real_provider_counter_contract(self):
        async def verify():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(AuditLog).values(result="tampered"))

        with self.assertRaises(IntegrityError):
            self.client.portal.call(verify)

        async def model_contract():
            runtime = ModelRuntime(self.settings)
            try:
                runtime._post = AsyncMock(return_value={
                    "message": {"content": '{"claims":[]}'}, "prompt_eval_count": 17, "eval_count": False,
                })
                return await runtime.chat([])
            finally:
                await runtime.close()

        output = self.client.portal.call(model_contract)
        self.assertEqual((output.token_in, output.token_out), (17, None))

    def test_index_queries_use_department_lineage_with_parameters(self):
        scope = Scope(self.settings.tenant_id, self.settings.kb_id, "child", 1, ("child", "parent"))
        adapters = SimpleNamespace(settings=self.settings, es=SimpleNamespace(search=AsyncMock(return_value={"hits": {"hits": []}})),
                                   milvus=SimpleNamespace(has_collection=AsyncMock(return_value=True), search=AsyncMock(return_value=[])))
        self.client.portal.call(SearchIndexes.bm25, adapters, QUESTION, scope)
        self.client.portal.call(SearchIndexes.dense, adapters, [0.5], scope)
        filters = adapters.es.search.await_args.kwargs["query"]["bool"]["filter"]
        self.assertIn({"terms": {"dept_id": ["child", "parent"]}}, filters)
        dense = adapters.milvus.search.await_args.kwargs
        self.assertIn("dept_id in {departments}", dense["filter"])
        self.assertEqual(dense["filter_params"]["departments"], ["child", "parent"])
