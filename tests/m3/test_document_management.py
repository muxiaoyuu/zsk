# Verifies document management, durable upload retries and retired-source ACL enforcement.

import sys
from pathlib import Path

from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
from m1_support import API, OFFICE_ACCOUNT, VEHICLE_ACCOUNT, IsolatedBackendCase, ordered_events
from test_backend_api import FACT

from app.models import User


class DocumentManagement(IsolatedBackendCase):
    def setUp(self):
        super().setUp()
        self.admin = self.login()
        self.other = self.login(OFFICE_ACCOUNT)

    async def promote(self, account):
        async with self.services.db.sessions.begin() as session:
            await session.execute(update(User).where(User.username == account).values(is_admin=True))

    def test_scoped_details_rename_format_and_original_upload_retry(self):
        path = f"{API}/documents"
        request = {"headers": {**self.admin, "Idempotency-Key": "repeat-upload"}, "files": {"file": ("旧名.txt", FACT)}}
        uploaded = self.client.post(path, **request)
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        doc_id = uploaded.json()["id"]
        details = f"{path}/{doc_id}"
        edit = f"{API}/admin/documents/{doc_id}"
        read = self.client.get(details, headers=self.admin)
        self.assertFalse(read.json()["can_manage"])
        self.assertEqual(read.headers["cache-control"], "no-store")
        self.assertEqual(self.client.patch(edit, headers=self.admin, json={"filename": "新名.txt"}).status_code, 403)
        self.client.portal.call(self.promote, VEHICLE_ACCOUNT)
        self.client.portal.call(self.promote, OFFICE_ACCOUNT)
        self.assertEqual(self.client.get(details, headers=self.other).status_code, 404)
        self.assertEqual(self.client.delete(edit, headers=self.other).status_code, 404)
        for filename, code in (("新名.pdf", "document_extension_changed"), ("../bad.txt", "invalid_filename")):
            self.assertEqual(self.client.patch(edit, headers=self.admin, json={"filename": filename}).json()["detail"], code)
        renamed = self.client.patch(edit, headers=self.admin, json={"filename": "新名.txt"})
        self.assertEqual((renamed.status_code, renamed.json()["filename"], renamed.json()["can_manage"]), (200, "新名.txt", True))
        repeat = self.client.post(path, **request)
        self.assertEqual((repeat.status_code, repeat.json()["id"], repeat.json()["filename"]), (202, doc_id, "新名.txt"))
        conflict = self.client.post(path, headers=request["headers"], files={"file": ("新名.txt", FACT)})
        self.assertEqual(conflict.json()["detail"], "idempotency_key_body_mismatch")
        library = self.client.post(f"{API}/admin/kbs", headers=self.admin, json={"name": "另一库"}).json()
        self.assertEqual(self.client.get(details, headers={**self.admin, "X-KB-ID": library["id"]}).status_code, 404)

    def test_deleted_document_excludes_old_candidates_replay_citations_and_shadow_rebuild(self):
        self.client.portal.call(self.promote, VEHICLE_ACCOUNT)
        doc = self.upload(self.admin, "source.txt", FACT)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        query = {"headers": self.admin, "json": {"question": "动力电池多久检查一次？"}}
        response = self.client.post(f"{API}/chat", **query)
        frames = ordered_events(response)
        citation = next(frame.data["items"][0] for frame in frames if frame.name == "citations")
        self.assertEqual(self.client.get(citation["source_url"], headers=self.admin).status_code, 200)
        removed = self.client.delete(f"{API}/admin/documents/{doc['id']}", headers=self.admin)
        self.assertEqual(removed.status_code, 204, removed.text)
        self.assertEqual(self.client.get(f"{API}/documents", headers=self.admin).json()["items"], [])
        self.assertEqual(self.client.get(citation["source_url"], headers=self.admin).status_code, 404)
        run = response.headers["X-Run-ID"]
        self.assertEqual(self.client.get(f"{API}/runs/{run}/events", headers=self.admin).status_code, 409)
        session_id = response.headers["X-Session-ID"]
        history = self.client.get(f"{API}/sessions/{session_id}/messages", headers=self.admin)
        self.assertTrue(history.json()["turns"][0]["answer"]["segments"][0]["redacted"])
        self.assertTrue(self.services.indexes.chunks)
        new_run = ordered_events(self.client.post(f"{API}/chat", **query))
        self.assertEqual(new_run[-1].data["outcome"], "no_evidence")
        rebuilt = self.client.post(f"{API}/admin/kb/rebuilds", headers=self.admin)
        self.assertEqual((rebuilt.status_code, rebuilt.json()["total"]), (202, 0), rebuilt.text)

    def test_delete_queued_document_cancels_the_ingest_job(self):
        self.client.portal.call(self.promote, VEHICLE_ACCOUNT)
        doc = self.upload(self.admin, "queued.txt", FACT)
        edit = f"{API}/admin/documents/{doc['id']}"
        self.assertEqual(self.client.delete(edit, headers=self.admin).status_code, 204)
        self.assertFalse(self.client.portal.call(self.worker.run_once))
        self.assertEqual(self.client.delete(edit, headers=self.admin).status_code, 404)
