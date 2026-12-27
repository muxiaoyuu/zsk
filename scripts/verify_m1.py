# Verifies the actual CPU reranker or runs a complete M1 acceptance turn against local services.

import argparse
import asyncio
import json
import sys
from getpass import getpass
from ipaddress import ip_address
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.errors import DependencyError
from app.model_runtime import ModelRuntime
from app.settings import get_settings

QUESTION = "动力电池多久检查一次？"
PASSAGE = "动力电池每隔 90 天检查一次。"
DISTRACTORS = ("轮胎气压应保持在 240 kPa。", "办公室空调需要清洁滤网。")
NO_EVIDENCE = "知识库中未找到相关内容"


async def verify_cpu_models(include_embeddings: bool) -> None:
    """Test positive and negative scores against the configured CPU runner."""
    settings = get_settings()
    runtime = ModelRuntime(settings)
    try:
        if include_embeddings:
            vectors = await runtime.embed([QUESTION])
            print(f"CPU embeddings: {len(vectors[0])} dimensions", flush=True)
        scores = await runtime.rerank(QUESTION, [DISTRACTORS[0], PASSAGE, DISTRACTORS[1]])
    finally:
        await runtime.close()
    print(f"BGE Cross-Encoder scores: positive={scores[1]:.4f}, negatives={scores[0]:.4f}, {scores[2]:.4f}", flush=True)
    if not max(scores[0], scores[2]) < settings.rerank_min_score <= scores[1]:
        raise RuntimeError("CPU reranker must pass the positive passage and reject both negative passages")


def loopback_api(value: str) -> str:
    """Keep the real acceptance run and its login credentials on the target host."""
    url = urlsplit(value)
    try:
        is_local = ip_address(url.hostname or "").is_loopback
    except ValueError:
        is_local = False
    if (not is_local or url.scheme not in {"http", "https"} or url.username or url.password
            or url.query or url.fragment or url.path not in ("", "/")):
        raise argparse.ArgumentTypeError("API URL must be a loopback origin such as http://127.0.0.1:8000")
    return value.rstrip("/")


def verify_services(client: httpx.Client) -> None:
    """Verify both search services and the exact local model before creating test data."""
    settings = get_settings()
    es = client.post(
        str(settings.es_url).rstrip("/") + "/_analyze", json={"analyzer": "ik_max_word", "text": "动力电池保养"},
    )
    es.raise_for_status()
    if not es.json().get("tokens"):
        raise RuntimeError("Elasticsearch IK returned no tokens")
    milvus = client.post(str(settings.milvus_url).rstrip("/") + "/v2/vectordb/collections/list", json={})
    milvus.raise_for_status()
    if milvus.json().get("code") != 0:
        raise RuntimeError("Milvus collection-list did not succeed")
    models = client.get(str(settings.ollama_url).rstrip("/") + "/api/tags")
    models.raise_for_status()
    tags = {item["name"].casefold() for item in models.json().get("models", [])}
    if settings.chat_model.casefold() not in tags:
        raise RuntimeError(f"Missing local chat tag: {settings.chat_model}")
    if settings.search_mode != "hybrid" or not settings.rerank_enabled:
        raise RuntimeError("Set KB_SEARCH_MODE=hybrid and KB_RERANK_ENABLED=true for full acceptance")


def read_document(client: httpx.Client, api: str, doc_id: str) -> dict:
    """Find the uploaded document through the authenticated, paginated list endpoint."""
    cursor = None
    visited = set()
    while True:
        params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
        response = client.get(f"{api}/documents", params=params)
        response.raise_for_status()
        page = response.json()
        for row in page["items"]:
            if row["id"] == doc_id:
                return row
        cursor = page.get("next_cursor")
        if not cursor or cursor in visited:
            raise RuntimeError("Uploaded document not visible to its account")
        visited.add(cursor)


def wait_for_ingest(client: httpx.Client, api: str, doc_id: str, wait_seconds: int) -> None:
    """Wait for all three ingest stages while surfacing a terminal parse failure immediately."""
    limit = monotonic() + wait_seconds
    prior = None
    while monotonic() < limit:
        row = read_document(client, api, doc_id)
        state = (row["parse_status"], row["chunk_status"], row["vector_status"], row["error_code"])
        if state != prior:
            print(f"Ingest: parse={state[0]}, chunk={state[1]}, vector={state[2]}, error={state[3]}", flush=True)
            prior = state
        if state[:3] == ("succeeded", "succeeded", "succeeded"):
            return
        if "failed" in state[:2]:
            raise RuntimeError(f"Parse or chunking failed: {state[3]}")
        sleep(2)
    raise RuntimeError(f"Ingest timed out; last status: {prior}")


def chat_events(client: httpx.Client, api: str, question: str) -> dict[str, list[dict]]:
    """Collect SSE statuses, citations, verified text and the terminal outcome."""
    events: dict[str, list[dict]] = {}
    with client.stream("POST", f"{api}/chat", json={"question": question}, timeout=httpx.Timeout(120, connect=5)) as response:
        response.raise_for_status()
        if "text/event-stream" not in response.headers.get("content-type", ""):
            raise RuntimeError("Chat did not return an SSE stream")
        name = ""
        data = []
        for line in response.iter_lines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif not line and data:
                payload = json.loads("\n".join(data))
                events.setdefault(name, []).append(payload)
                if name in {"error", "done"}:
                    break
                name, data = "", []
    if events.get("error"):
        raise RuntimeError(f"Chat returned {events['error'][0].get('code', 'error')}")
    if not events.get("done"):
        raise RuntimeError("Chat stream ended without a terminal event")
    return events


def verify_live(origin: str, username: str, wait_seconds: int) -> None:
    """Upload a synthetic fixture and verify a real answer, source and unrelated-question refusal."""
    api = f"{origin}/api/v1"
    with httpx.Client(trust_env=False, timeout=10) as client:
        verify_services(client)
        asyncio.run(verify_cpu_models(include_embeddings=True))
        password = getpass(f"Password for {username}: ")
        response = client.post(f"{api}/auth/login", json={"username": username, "password": password})
        response.raise_for_status()
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        fixture = f"BATT-{uuid4().hex[:8].upper()}"
        filename = f"m1-acceptance-{fixture}.txt"
        response = client.post(
            f"{api}/documents", headers={"Idempotency-Key": str(uuid4())},
            files={"file": (filename, f"{fixture} 规程：{PASSAGE}\n".encode(), "text/plain")},
        )
        response.raise_for_status()
        wait_for_ingest(client, api, response.json()["id"], wait_seconds)
        events = chat_events(client, api, f"在 {fixture} 规程中，{QUESTION}")
        done = events["done"][0]
        answer = "".join(item["text"] for item in events.get("delta", [])).replace(" ", "")
        phases = {item["stage"] for item in events.get("status", [])}
        if (done["outcome"] != "answered" or done.get("degraded") or "90天" not in answer
                or not {"retrieving", "reranking", "generating", "aligning"} <= phases):
            raise RuntimeError("Expected a non-degraded, reranked and verified answer containing 90 days")
        sources = [item for entry in events.get("citations", []) for item in entry["items"]]
        citation = next((item for item in sources if item["filename"] == filename), None)
        if citation is None:
            raise RuntimeError("Missing citation to the uploaded fixture")
        source = client.get(f"{api}/citations/{citation['id']}/source")
        source.raise_for_status()
        source_info = source.json()
        if source_info["line_start"] != 1 or "90天" not in source_info["quote"].replace(" ", ""):
            raise RuntimeError("Citation did not resolve to the expected source line and text")
        missing = chat_events(client, api, f"编号 AST-{fixture} 的火星矿石有什么同位素配比？")
        if (missing["done"][0]["outcome"] != "no_evidence" or missing.get("citations")
                or [item["text"] for item in missing.get("delta", [])] != [NO_EVIDENCE]):
            raise RuntimeError("Unrelated question did not return the specified no-evidence text")
        print(f"PASS: real answer, source line and refusal verified using {filename}", flush=True)


def main() -> None:
    """Run one verification mode and return a nonzero status for an incomplete check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("rerank", "live"))
    parser.add_argument("--api-url", type=loopback_api, default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="m1-e2e")
    parser.add_argument("--wait-seconds", type=int, default=180)
    args = parser.parse_args()
    try:
        if args.mode == "rerank":
            asyncio.run(verify_cpu_models(include_embeddings=False))
        else:
            verify_live(args.api_url, args.username, args.wait_seconds)
    except (DependencyError, httpx.HTTPError, KeyError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    main()
