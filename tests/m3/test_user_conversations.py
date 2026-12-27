# Covers M3-A history, answer actions, and independent ACL checks for conversation downloads.

import asyncio
import sqlite3
import sys
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from pypdf import PdfReader
from sqlalchemy import func, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import FACT, PASSWORD, TestModels

from app.auth import password_hasher
from app.models import Document, ExportAudit, Feedback, Message, User
from app.pdf_export import browser_path

API = support.API
QUESTION = "动力电池多久检查一次？"


class ConversationModels(TestModels):
    """Count existing-model calls and let a test pause generation in an owned run."""

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = 0
        self.gate = asyncio.Event()
        self.gate.set()

    async def chat(self, messages):
        self.calls += 1
        await self.gate.wait()
        return await super().chat(messages)


class UserConversations(support.IsolatedBackendCase):
    models_factory = ConversationModels

    def setUp(self):
        super().setUp()
        self.owner = self.login()
        self.other = self.login(support.OFFICE_ACCOUNT)
        self.client.portal.call(self.seed_colleague)
        self.colleague = self.login("same-department")
        self.upload(self.owner, "保养规程.md", f"# 动力电池\n\n{FACT}")
        self.assertTrue(self.client.portal.call(self.worker.run_once))

    async def seed_colleague(self):
        async with self.services.db.sessions.begin() as session:
            owner = await session.scalar(select(User).where(User.username == support.VEHICLE_ACCOUNT))
            session.add(User(
                id=str(uuid4()), tenant_id=owner.tenant_id, department_id=owner.department_id,
                username="same-department", password_hash=password_hasher.hash(PASSWORD), active=True,
            ))

    def ask(self, question=QUESTION, session_id=None):
        frames = support.ordered_events(self.client.post(f"{API}/chat", headers=self.owner, json={
            "question": question, "session_id": session_id,
        }))
        return frames[-1].data

    def history(self, session_id, headers=None):
        return self.client.get(f"{API}/sessions/{session_id}/messages", headers=headers or self.owner)

    def ticket(self, session_id, format):
        result = self.client.post(f"{API}/sessions/{session_id}/exports", headers=self.owner, json={"format": format})
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()

    def test_history_create_rename_open_and_delete_with_same_department_owner_isolation(self):
        replied = self.ask()
        original = replied["session_id"]
        created = self.client.post(f"{API}/sessions", headers=self.owner, json={"title": "另一会话"})
        self.assertEqual(created.status_code, 201)
        self.assertNotEqual(created.json()["id"], original)
        page = self.client.get(f"{API}/sessions?limit=1", headers=self.owner).json()
        self.assertEqual(page["next_offset"], 1)
        self.assertEqual(self.client.get(f"{API}/sessions?offset=1", headers=self.owner).json()["next_offset"], None)
        self.assertEqual(len(self.client.get(f"{API}/sessions", headers=self.owner).json()["items"]), 2)
        for account in (self.colleague, self.other):
            self.assertEqual(self.client.get(f"{API}/sessions", headers=account).json()["items"], [])
            self.assertEqual(self.history(original, account).status_code, 404)
            self.assertEqual(self.client.patch(f"{API}/sessions/{original}", headers=account,
                                               json={"title": "越权"}).status_code, 404)
            self.assertEqual(self.client.delete(f"{API}/sessions/{original}", headers=account).status_code, 404)
        renamed = self.client.patch(f"{API}/sessions/{original}", headers=self.owner, json={"title": "电池记录"})
        self.assertEqual(renamed.json()["title"], "电池记录")
        restored = self.history(original).json()
        self.assertEqual(restored["session"]["title"], "电池记录")
        self.assertEqual(restored["turns"][0]["answer"]["segments"][0]["text"], FACT)
        self.assertEqual(self.client.delete(f"{API}/sessions/{original}", headers=self.owner).status_code, 204)
        self.assertEqual(self.history(original).status_code, 404)
        state = self.client.portal.call(
            self.services.runs.graph.aget_state, {"configurable": {"thread_id": replied["run_id"]}},
        )
        self.assertEqual(state.values, {})

    def test_regenerate_creates_new_version_of_original_and_preserves_its_preceding_context(self):
        first = self.ask()
        second = self.ask("那应该怎么做？", first["session_id"])
        later = self.ask("再问下记录由谁保管？", first["session_id"])
        endpoint = f"{API}/runs/{second['run_id']}/regenerate"
        self.assertEqual(self.client.post(endpoint, headers=self.colleague).status_code, 404)
        frames = support.ordered_events(self.client.post(endpoint, headers=self.owner))
        latest = frames[-1].data
        self.assertEqual(latest["session_id"], first["session_id"])
        self.assertNotEqual(latest["run_id"], second["run_id"])
        turns = self.history(first["session_id"]).json()["turns"]
        self.assertEqual([turn["run_id"] for turn in turns], [item["run_id"] for item in (first, second, later, latest)])
        self.assertEqual(turns[-1]["regenerated_from"], second["run_id"])
        self.assertEqual(turns[-1]["question"], "那应该怎么做？")
        values = self.client.portal.call(
            self.services.runs.graph.aget_state, {"configurable": {"thread_id": latest["run_id"]}},
        ).values

        async def first_user():
            async with self.services.db.sessions() as session:
                return await session.scalar(select(Message.id).where(Message.run_id == first["run_id"], Message.role == "user"))

        self.assertEqual(values["history_refs"], [self.client.portal.call(first_user)])
        self.assertEqual(self.services.models.calls, 4)

    def test_prompts_copy_and_feedback_survive_reload_and_check_source_acl(self):
        self.assertEqual(self.client.get(f"{API}/prompt-items").status_code, 401)
        prompts = self.client.get(f"{API}/kbs/{self.settings.kb_id}/prompt-items", headers=self.owner).json()
        self.assertEqual({item["type"] for item in prompts}, {"faq", "recommended", "shortcut"})
        self.assertEqual(self.client.get(f"{API}/kbs/another/prompt-items", headers=self.owner).status_code, 404)
        turn = self.ask()
        message_id = turn["message_id"]
        answer, feedback = f"{API}/messages/{message_id}/answer", f"{API}/messages/{message_id}/feedback"
        self.assertEqual(self.client.get(answer, headers=self.owner).json(), {"text": FACT})
        self.assertEqual(self.client.get(answer, headers=self.colleague).status_code, 404)
        self.assertEqual(self.client.put(feedback, headers=self.other, json={"vote": "up"}).status_code, 404)
        for vote in ({"vote": "up"}, {"vote": "down", "reason_code": "incomplete"}):
            result = self.client.put(feedback, headers=self.owner, json=vote)
            self.assertEqual(result.status_code, 200, result.text)
        restored = self.history(turn["session_id"]).json()["turns"][0]
        self.assertEqual(restored["feedback"], {"vote": "down", "reason_code": "incomplete"})

        async def feedback_count():
            async with self.services.db.sessions() as session:
                return await session.scalar(select(func.count()).select_from(Feedback))

        self.assertEqual(self.client.portal.call(feedback_count), 1)
        self.client.put(feedback, headers=self.owner, json={"vote": None}).raise_for_status()
        self.assertEqual(self.client.portal.call(feedback_count), 0)
        self.client.portal.call(self.revoke)
        self.assertEqual(self.client.get(answer, headers=self.owner).status_code, 409)
        hidden = self.history(turn["session_id"]).json()["turns"][0]["answer"]
        self.assertEqual(hidden["citations"], [])
        self.assertTrue(hidden["segments"][0]["redacted"])
        self.assertNotIn(FACT, str(hidden))

    async def revoke(self):
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(Document).values(vector_status="failed"))

    def test_markdown_json_exports_freeze_messages_and_remove_withdrawn_sources(self):
        session_id = self.ask()["session_id"]
        md, js = self.ticket(session_id, "markdown"), self.ticket(session_id, "json")
        self.assertEqual(self.client.get(f"{API}/exports/{md['id']}", headers=self.owner).json()["status"], "ready")
        for account in (self.other, self.colleague):
            self.assertEqual(self.client.get(js["download_url"], headers=account).status_code, 404)
            self.assertEqual(self.client.get(f"{API}/exports/{js['id']}", headers=account).status_code, 404)
            self.assertEqual(self.client.post(f"{API}/sessions/{session_id}/exports", headers=account,
                                              json={"format": "markdown"}).status_code, 404)
        self.ask("这条新问题不应进入前一个导出。", session_id)
        markdown = self.client.get(md["download_url"], headers=self.owner)
        self.assertIn(FACT, markdown.text)
        self.assertIn(md["id"], markdown.text)
        self.assertEqual(markdown.headers["cache-control"], "no-store")
        self.assertIn('attachment; filename=', markdown.headers["content-disposition"])
        saved = self.client.get(js["download_url"], headers=self.owner).json()
        self.assertEqual(len(saved["turns"]), 1)
        self.assertEqual(saved["turns"][0]["citations"][0]["line_start"], 3)
        self.client.portal.call(self.revoke)
        for job in (md, js):
            download = self.client.get(job["download_url"], headers=self.owner)
            self.assertEqual(download.status_code, 200)
            self.assertNotIn(FACT, download.text)
            self.assertNotIn("保养规程.md", download.text)
            self.assertIn("已失效", download.text)

    def test_pdf_contains_selectable_chinese_citation_and_audit_id(self):
        if not browser_path(self.settings):
            self.skipTest("本机缺少 Edge/Chrome PDF 渲染器")
        session_id = self.ask()["session_id"]
        job = self.ticket(session_id, "pdf")
        result = self.client.get(job["download_url"], headers=self.owner)
        self.assertEqual(result.status_code, 200, result.text[:300] if result.status_code != 200 else "")
        pdf = PdfReader(BytesIO(result.content))
        output = "\n".join(page.extract_text() for page in pdf.pages)
        self.assertIn(FACT.replace(" ", ""), output.replace(" ", ""))
        self.assertIn("保养规程.md", output.replace(" ", ""))
        self.assertIn(job["id"], output)

        async def events():
            async with self.services.db.sessions() as session:
                return (await session.scalars(
                    select(ExportAudit.action).where(ExportAudit.export_id == job["id"]).order_by(ExportAudit.id)
                )).all()

        self.assertEqual(self.client.portal.call(events), ["create", "download"])

    def test_pdf_download_rechecks_after_render_and_discards_pre_revocation_bytes(self):
        session_id = self.ask()["session_id"]
        job = self.ticket(session_id, "pdf")

        def revoke_during_render(settings, source):
            self.assertIn(FACT, source)
            with closing(sqlite3.connect(settings.database_path)) as connection, connection:
                connection.execute("UPDATE documents SET vector_status = 'failed'")
            return b"%PDF-stale"

        with patch("app.conversation_exports.render_pdf", side_effect=revoke_during_render):
            result = self.client.get(job["download_url"], headers=self.owner)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json(), {"detail": "access_changed"})

    def test_active_session_refuses_delete_and_can_be_deleted_after_cancel(self):
        self.client.portal.call(self.services.models.gate.clear)

        async def start():
            from app.auth import hash_token, resolve_principal

            async with self.services.db.sessions() as session:
                principal = await resolve_principal(
                    session, hash_token(self.owner["Authorization"].split()[1]), self.settings.tenant_id,
                )
            return await self.services.runs.start(self.services.context(principal), QUESTION, None)

        run = self.client.portal.call(start)
        endpoint = f"{API}/sessions/{run.session_id}"
        self.assertEqual(self.client.delete(endpoint, headers=self.owner).status_code, 409)
        self.client.post(f"{API}/runs/{run.id}/cancel", headers=self.owner).raise_for_status()
        self.assertEqual(self.client.delete(endpoint, headers=self.owner).status_code, 204)
