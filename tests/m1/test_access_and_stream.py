# Verifies account login, zero cross-department leakage, ordered SSE, and evidence refusal.

from uuid import uuid4

import m1_support as support
from test_backend_api import FACT, PASSWORD, PRIVATE_FACT

REFUSAL = "知识库中未找到相关内容"
QUESTION = "动力电池多久检查一次？"


class AccessAndStream(support.IsolatedBackendCase):
    def ingest_fact(self, headers: dict[str, str], filename: str = "vehicle.txt", source: str = FACT) -> dict:
        """Upload and publish one fixture through the real SQLite worker."""
        uploaded = self.upload(headers, filename, source)
        self.assertTrue(self.client.portal.call(self.worker.run_once))
        return uploaded

    def test_account_password_login_and_bearer_required_for_business_endpoints(self) -> None:
        invalid_password = "incorrect-password"
        denied = self.client.post(
            f"{support.API}/auth/login",
            json={"username": support.VEHICLE_ACCOUNT, "password": invalid_password},
        )
        self.assertEqual(denied.status_code, 401)
        self.assertNotIn(invalid_password, denied.text)
        self.assertNotIn("access_token", denied.json())
        responses = (
            self.client.get(f"{support.API}/documents"),
            self.client.post(f"{support.API}/documents", files={"file": ("sample.txt", FACT.encode())}),
            self.client.post(f"{support.API}/chat", json={"question": QUESTION}),
            self.client.get(f"{support.API}/citations/{uuid4()}/source"),
            self.client.get(f"{support.API}/documents", headers={"Authorization": "Bearer bogus"}),
        )
        self.assertEqual([response.status_code for response in responses], [401] * len(responses))
        login = self.client.post(
            f"{support.API}/auth/login", json={"username": support.VEHICLE_ACCOUNT, "password": PASSWORD},
        )
        self.assertEqual(login.status_code, 200)
        result = login.json()
        self.assertEqual(result["token_type"], "bearer")
        self.assertGreater(result["expires_in"], 0)
        allowed = self.client.get(
            f"{support.API}/documents", headers={"Authorization": f"Bearer {result['access_token']}"},
        )
        self.assertEqual(allowed.status_code, 200)

    def test_unauthorized_hits_are_zero_and_cross_department_resources_return_404(self) -> None:
        """Even if fake indexes return both departments, the SQL and API boundaries must filter."""
        vehicle = self.login(support.VEHICLE_ACCOUNT)
        office = self.login(support.OFFICE_ACCOUNT)
        vehicle_doc = self.ingest_fact(vehicle)
        office_doc = self.ingest_fact(office, "office.txt", PRIVATE_FACT)
        vehicle_list = self.client.get(f"{support.API}/documents", headers=vehicle)
        office_list = self.client.get(f"{support.API}/documents", headers=office)
        self.assertEqual(vehicle_list.status_code, 200)
        self.assertEqual(office_list.status_code, 200)
        self.assertEqual([row["id"] for row in vehicle_list.json()["items"]], [vehicle_doc["id"]])
        self.assertEqual([row["id"] for row in office_list.json()["items"]], [office_doc["id"]])

        stream = self.client.post(f"{support.API}/chat", headers=vehicle, json={"question": QUESTION})
        frames = support.ordered_events(stream)
        (citations,) = [frame.data["items"] for frame in frames if frame.name == "citations"]
        self.assertEqual([citation["filename"] for citation in citations], ["vehicle.txt"])
        self.assertTrue(self.services.models.reranked)
        unauthorized_hits = sum("office.txt" in item or PRIVATE_FACT in item for item in self.services.models.reranked)
        self.assertEqual(unauthorized_hits, 0)
        self.assertNotIn(PRIVATE_FACT, stream.text)
        self.assertNotIn(office_doc["id"], stream.text)

        source = self.client.get(citations[0]["source_url"], headers=office)
        other_session = self.client.post(f"{support.API}/chat", headers=office, json={
            "question": QUESTION, "session_id": frames[-1].data["session_id"],
        })
        self.assertEqual((source.status_code, other_session.status_code), (404, 404))
        self.assertNotIn(FACT, source.text + other_session.text)

    def test_sse_orders_stages_citations_verified_delta_and_one_terminal_event(self) -> None:
        headers = self.login()
        self.ingest_fact(headers)
        response = self.client.post(f"{support.API}/chat", headers=headers, json={"question": QUESTION})
        frames = support.ordered_events(response)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual([frame.name for frame in frames], ["status"] * 5 + ["citations", "delta", "done"])
        self.assertEqual([frame.id for frame in frames], list(range(1, len(frames) + 1)))
        self.assertEqual(
            [frame.data["stage"] for frame in frames if frame.name == "status"],
            ["queued", "retrieving", "reranking", "generating", "aligning"],
        )
        self.assertEqual(frames[-2].data["text"], FACT)
        self.assertEqual(frames[-2].data["citation_ids"], [frames[-3].data["items"][0]["id"]])
        self.assertEqual(frames[-1].data["outcome"], "answered")
        self.assertEqual(frames[0].data["run_id"], frames[-1].data["run_id"])
        self.assertEqual(frames[0].data["session_id"], frames[-1].data["session_id"])

    def test_no_evidence_correct_refusal_for_empty_corpus_and_unsupported_claim(self) -> None:
        """A successful lookup with no supporting evidence emits exactly the fixed refusal."""
        headers = self.login()
        empty_corpus = self.client.post(f"{support.API}/chat", headers=headers, json={"question": QUESTION})
        self.ingest_fact(headers)
        unrelated = self.client.post(
            f"{support.API}/chat", headers=headers, json={"question": "火星的气温是多少？"},
        )
        for kind, response in (("empty_corpus", empty_corpus), ("unsupported_claim", unrelated)):
            with self.subTest(kind=kind):
                frames = support.ordered_events(response)
                self.assertEqual(frames[-1].name, "done")
                self.assertEqual(frames[-1].data["outcome"], "no_evidence")
                self.assertFalse(frames[-1].data["degraded"])
                self.assertEqual(
                    [frame.data for frame in frames if frame.name == "delta"],
                    [{"text": REFUSAL, "citation_ids": []}],
                )
                self.assertTrue(all(frame.name not in {"citations", "error"} for frame in frames))

    def test_retrieval_outage_is_an_error_instead_of_a_no_evidence_sample(self) -> None:
        headers = self.login()
        self.services.indexes.fail_read = True
        frames = support.ordered_events(self.client.post(
            f"{support.API}/chat", headers=headers, json={"question": QUESTION},
        ))
        self.assertEqual([frame.name for frame in frames], ["status", "status", "error"])
        self.assertEqual(frames[-1].data["outcome"], "retrieval_unavailable")
        self.assertNotIn(REFUSAL, frames[-1].data["message"])
