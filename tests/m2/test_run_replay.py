# Exercises actual ASGI disconnects, checkpoint identity, event cursors and ACL without model services.

import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from httpx import Request, Response
from sqlalchemy import func, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m1"))
import m1_support as support
from test_backend_api import FACT, TestIndexes, TestModels

from app.models import ChatRun, Document, Message, RunEvent
from app.model_runtime import Claim

SECOND = "设备巡检记录至少保留 30 天。"


class StageIndexes(TestIndexes):
    """Pause keyword retrieval at a known point without external services."""

    def __init__(self, settings):
        super().__init__(settings)
        self.retrieval_gate = asyncio.Event()
        self.retrieval_gate.set()
        self.keyword_calls = 0

    async def bm25(self, *_):
        self.keyword_calls += 1
        await self.retrieval_gate.wait()
        return await super().bm25()

    async def dense(self, *_):
        return await TestIndexes.bm25(self)


class StageModels(TestModels):
    """Pause reranking or generation and count every invocation."""

    def __init__(self, settings):
        super().__init__(settings)
        self.generation_gate = asyncio.Event()
        self.generation_gate.set()
        self.rerank_gate = asyncio.Event()
        self.rerank_gate.set()
        self.generated = 0
        self.rerank_calls = 0
        self.model_cancelled = asyncio.Event()

    async def rerank(self, question, documents):
        self.rerank_calls += 1
        await self.rerank_gate.wait()
        return await super().rerank(question, documents)

    async def chat(self, messages):
        self.generated += 1
        try:
            await self.generation_gate.wait()
        except asyncio.CancelledError:
            self.model_cancelled.set()
            raise
        prompt = json.loads(messages[-1]["content"])
        return [
            Claim(claim=quote, short_quote=quote, evidence_id=source["evidence_id"])
            for quote in (FACT, SECOND) for source in prompt["sources"] if quote in source["text"]
        ]


class RunReplay(support.IsolatedBackendCase):
    indexes_factory = StageIndexes
    models_factory = StageModels

    def setUp(self):
        super().setUp()
        self.owner = self.login()
        self.other = self.login(support.OFFICE_ACCOUNT)
        self.upload(self.owner, "battery.txt", FACT)
        self.upload(self.owner, "inspection.txt", SECOND)
        for _ in range(2):
            self.assertTrue(self.client.portal.call(self.worker.run_once))

    async def disconnect_on(self, kind: str, stage: str | None = None):
        """Disconnect the ASGI request as soon as a chosen complete SSE frame is sent."""
        sent = []
        response_headers = {}
        gone = asyncio.Event()
        request_pending = True
        body = json.dumps({"question": "动力电池和巡检记录有哪些要求？"}).encode()

        async def receive():
            nonlocal request_pending
            if request_pending:
                request_pending = False
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                self.assertEqual(message["status"], 200)
                response_headers.update(message["headers"])
                return
            data = message.get("body", b"").decode()
            if not data or gone.is_set():
                return
            sent.append(data)
            if f"event: {kind}\n" in data and (stage is None or json.loads(data.split("data: ", 1)[1])["stage"] == stage):
                gone.set()
                await asyncio.sleep(0)

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": f"{support.API}/chat", "query_string": b"",
            "headers": [(b"content-type", b"application/json"), (b"authorization", self.owner["Authorization"].encode())],
            "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 12345),
        }
        await asyncio.wait_for(self.client.app(scope, receive, send), timeout=5)
        self.assertTrue(gone.is_set(), sent)
        response = Response(
            200, headers={"content-type": "text/event-stream"}, text="".join(sent),
            request=Request("POST", f"http://127.0.0.1:8000{support.API}/chat"),
        )
        frames = support.ordered_events(response)
        run_id = response_headers[b"x-run-id"].decode()
        session_id = response_headers[b"x-session-id"].decode()
        self.assertEqual((run_id, session_id), (frames[0].data["run_id"], frames[0].data["session_id"]))
        active = self.services.runs.active.get(run_id)
        if active:
            self.assertEqual(active.subscribers, 0)
        return run_id, session_id, frames

    def resume(self, run_id, session_id, cursor, headers=None):
        return self.client.get(
            f"{support.API}/runs/{run_id}/events", params={"session_id": session_id},
            headers={**(headers or self.owner), "Last-Event-ID": str(cursor)},
        )

    async def count_turns(self, run_id):
        async with self.services.db.sessions() as session:
            return await session.scalar(select(func.count()).select_from(Message).where(Message.run_id == run_id))

    def test_disconnect_during_generation_uses_same_checkpoint_and_single_model_call(self):
        self.client.portal.call(self.services.models.generation_gate.clear)
        run_id, session_id, early = self.client.portal.call(self.disconnect_on, "status", "generating")
        self.assertEqual(early[-1].data["stage"], "generating")
        self.client.portal.call(self.services.models.generation_gate.set)
        late = support.ordered_events(self.resume(run_id, session_id, early[-1].id, self.login()))
        self.assertEqual([frame.name for frame in late], ["status", "citations", "delta", "delta", "done"])
        self.assertEqual([frame.id for frame in early + late], list(range(1, late[-1].id + 1)))
        self.assertEqual([frame.data["text"] for frame in late if frame.name == "delta"], [FACT, SECOND])
        self.assertEqual(self.services.models.generated, 1)
        self.assertEqual(self.client.portal.call(self.count_turns, run_id), 2)
        checkpoint = self.client.portal.call(
            self.services.runs.graph.aget_state, {"configurable": {"thread_id": run_id}},
        )
        self.assertEqual(checkpoint.values["run_id"], run_id)
        self.assertEqual(checkpoint.values["outcome"], "answered")

    def test_retrieval_and_rerank_disconnect_continue_current_nodes(self):
        for stage, gate in (("retrieving", self.services.indexes.retrieval_gate),
                            ("reranking", self.services.models.rerank_gate)):
            with self.subTest(stage=stage):
                self.client.portal.call(gate.clear)
                run_id, session_id, early = self.client.portal.call(self.disconnect_on, "status", stage)
                self.client.portal.call(gate.set)
                frames = support.ordered_events(self.resume(run_id, session_id, early[-1].id))
                self.assertEqual(frames[-1].name, "done")
                self.assertTrue(all(frame.data.get("stage") != stage for frame in frames))
        self.assertEqual(self.services.indexes.keyword_calls, 2)
        self.assertEqual(self.services.models.rerank_calls, 2)
        self.assertEqual(self.services.models.generated, 2)

    def test_resume_after_first_verified_delta_returns_only_later_text_and_terminal(self):
        run_id, session_id, early = self.client.portal.call(self.disconnect_on, "delta")
        self.assertEqual(early[-1].data["text"], FACT)
        response = self.resume(run_id, session_id, early[-1].id)
        self.assertEqual(response.headers["cache-control"], "no-store")
        late = support.ordered_events(response)
        self.assertEqual([frame.name for frame in late], ["delta", "done"])
        self.assertEqual(late[0].data["text"], SECOND)
        self.assertEqual(self.resume(run_id, session_id, late[-1].id).status_code, 204)
        self.assertEqual(self.resume(run_id, session_id, late[-1].id + 1).json()["detail"], "run_cursor_ahead")

    def test_replay_rejects_wrong_account_session_and_revoked_source(self):
        run_id, session_id, _ = self.client.portal.call(self.disconnect_on, "delta")
        self.assertEqual(self.resume(run_id, session_id, 0, self.other).status_code, 404)
        self.assertEqual(self.resume(run_id, str(uuid4()), 0).status_code, 404)
        self.assertEqual(self.client.post(f"{support.API}/runs/{run_id}/cancel", headers=self.other).status_code, 404)

        async def revoke_document():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(Document).where(Document.filename == "battery.txt").values(vector_status="failed"))

        self.client.portal.call(revoke_document)
        response = self.resume(run_id, session_id, 0)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": "access_changed"})
        self.assertNotIn(FACT, response.text)

    def test_explicit_stop_cancels_model_and_writes_one_terminal_event(self):
        self.client.portal.call(self.services.models.generation_gate.clear)
        run_id, session_id, early = self.client.portal.call(self.disconnect_on, "status", "generating")
        path = f"{support.API}/runs/{run_id}/cancel"
        for _ in range(2):
            self.assertEqual(self.client.post(path, headers=self.owner).json()["status"], "cancelled")
        late = support.ordered_events(self.resume(run_id, session_id, early[-1].id))
        self.assertEqual([(frame.name, frame.data["code"]) for frame in late], [("cancelled", "user_cancelled")])
        self.assertTrue(self.client.portal.call(self.services.models.model_cancelled.is_set))
        self.assertEqual(self.client.portal.call(self.count_turns, run_id), 1)

    def test_disconnect_grace_expires_and_old_cursor_returns_gone(self):
        self.settings.run_reconnect_grace_seconds = 0.1
        self.client.portal.call(self.services.models.generation_gate.clear)
        run_id, session_id, early = self.client.portal.call(self.disconnect_on, "status", "generating")

        async def wait_for_cancel():
            await asyncio.wait_for(self.services.models.model_cancelled.wait(), timeout=3)

        self.client.portal.call(wait_for_cancel)
        late = support.ordered_events(self.resume(run_id, session_id, early[-1].id))
        self.assertEqual(late[0].data["code"], "run_idle_timeout")

        async def expire_replay():
            async with self.services.db.sessions.begin() as session:
                await session.execute(update(ChatRun).where(ChatRun.id == run_id).values(finished_at=0))

        self.client.portal.call(expire_replay)
        self.assertEqual(self.resume(run_id, session_id, early[-1].id).status_code, 410)
        snapshot = self.client.get(f"{support.API}/runs/{run_id}", headers=self.owner).json()
        self.assertEqual((snapshot["status"], snapshot["replay_available"]), ("cancelled", False))

    def test_process_recovery_closes_abandoned_runs_without_rerunning_the_graph(self):
        _, session_id, _ = self.client.portal.call(self.disconnect_on, "delta")
        orphan = str(uuid4())

        async def recover():
            async with self.services.db.sessions.begin() as session:
                session.add(ChatRun(id=orphan, session_id=session_id, status="running", last_seq=1))
                await session.flush()
                session.add(RunEvent(run_id=orphan, seq=1, kind="status", payload={"stage": "generating"}))
            await self.services.runs.recover()
            await self.services.runs.recover()

        self.client.portal.call(recover)
        frames = support.ordered_events(self.resume(orphan, session_id, 1))
        self.assertEqual([(frame.id, frame.name, frame.data["code"]) for frame in frames],
                         [(2, "error", "run_process_interrupted")])
        self.assertEqual(self.services.models.generated, 1)
