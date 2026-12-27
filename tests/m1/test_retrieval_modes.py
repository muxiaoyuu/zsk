# Tests retrieval mode wiring, weighted RRF, Recall@10, and rerank switching without services.

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from langgraph.runtime import Runtime

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from app.acl import Evidence, Scope
from app.eval_metrics import recall_at_10
from app.fusion import weighted_rrf
from app.graph import bm25_node, dense_node, fuse_node, rerank_node
from app.indexes import Hit
from app.models import Chunk

QUERY = "电池检查周期"
VECTOR = [1.0] + [0.0] * 1023
SCOPE = Scope("test", "manuals", "vehicles", 1)


def hit(chunk_id: str, score: float) -> Hit:
    """Create a returned chunk rank with a lane-specific score."""
    return {"chunk_id": chunk_id, "score": score}


KEYWORD_HITS = [hit("keyword-first", 300), hit("shared", 2), hit("keyword-tail", 1)]
VECTOR_HITS = [hit("vector-first", 0.93), hit("shared", 0.81)]


def runtime_for(mode: str, rerank_enabled: bool = True) -> Runtime:
    """Provide fake adapters while leaving the retrieval nodes and scoring code in use."""
    ids = {item["chunk_id"] for item in KEYWORD_HITS + VECTOR_HITS}
    evidence = {
        key: Evidence(
            Chunk(id=key, document_id=f"doc-{key}", ordinal=0, text=key, line_start=1, line_end=1),
            f"{key}.txt",
        )
        for key in ids
    }
    return Runtime(context=SimpleNamespace(
        settings=SimpleNamespace(
            search_mode=mode, bm25_weight=0.5, dense_weight=0.5, rrf_k=60,
            rerank_enabled=rerank_enabled, rerank_top_n=3, rerank_batch=4,
            rerank_pair_bytes=1400, rerank_min_score=0,
        ),
        indexes=SimpleNamespace(
            bm25=AsyncMock(return_value=KEYWORD_HITS), dense=AsyncMock(return_value=VECTOR_HITS),
        ),
        models=SimpleNamespace(embed=AsyncMock(return_value=[VECTOR]), rerank=AsyncMock()),
        scope=SCOPE,
        evidence=AsyncMock(return_value=evidence),
    ))


class RetrievalModes(unittest.IsolatedAsyncioTestCase):
    async def recall(self, runtime: Runtime) -> dict:
        """Exercise each original recall node and the original join with synthetic candidates."""
        keyword = await bm25_node({"rewritten_query": QUERY}, runtime)
        vector = await dense_node({"rewritten_query": QUERY}, runtime)
        return await fuse_node({
            "bm25_hits": keyword["bm25_hits"],
            "dense_hits": vector["dense_hits"],
            "node_outcomes": {**keyword["node_outcomes"], **vector["node_outcomes"]},
        }, runtime)

    async def test_keyword_mode_skips_vector_embedding_and_dense_index(self) -> None:
        runtime = runtime_for("keyword")
        result = await self.recall(runtime)
        runtime.context.indexes.bm25.assert_awaited_once_with(QUERY, SCOPE)
        runtime.context.models.embed.assert_not_awaited()
        runtime.context.indexes.dense.assert_not_awaited()
        self.assertEqual([row["chunk_id"] for row in result["fused"]], ["keyword-first", "shared", "keyword-tail"])
        self.assertAlmostEqual(result["fused"][0]["score"], 1 / 61)
        self.assertFalse(result["degraded"])

    async def test_vector_mode_skips_bm25_and_uses_scoped_embedding(self) -> None:
        runtime = runtime_for("vector")
        result = await self.recall(runtime)
        runtime.context.indexes.bm25.assert_not_awaited()
        runtime.context.models.embed.assert_awaited_once_with([QUERY])
        runtime.context.indexes.dense.assert_awaited_once_with(VECTOR, SCOPE)
        self.assertEqual([row["chunk_id"] for row in result["fused"]], ["vector-first", "shared"])
        self.assertAlmostEqual(result["fused"][0]["score"], 1 / 61)
        self.assertFalse(result["degraded"])

    async def test_hybrid_mode_combines_two_ranks_after_authorization(self) -> None:
        runtime = runtime_for("hybrid")
        # A high-scoring unauthorized candidate must not influence the fused ranks.
        runtime.context.indexes.bm25.return_value = [hit("outside-department", 1000), *KEYWORD_HITS]
        result = await self.recall(runtime)
        runtime.context.indexes.bm25.assert_awaited_once_with(QUERY, SCOPE)
        runtime.context.indexes.dense.assert_awaited_once_with(VECTOR, SCOPE)
        self.assertEqual([row["chunk_id"] for row in result["fused"]],
                         ["shared", "keyword-first", "vector-first", "keyword-tail"])
        self.assertAlmostEqual(result["fused"][0]["score"], 0.5 / 62 + 0.5 / 62)
        self.assertFalse(result["degraded"])

    def test_weighted_rrf_deduplicates_lanes_and_normalizes_weights(self) -> None:
        duplicate = hit("shared", 1.5)
        fused = weighted_rrf([([*KEYWORD_HITS[:2], duplicate, KEYWORD_HITS[-1]], 2), (VECTOR_HITS, 1)], 60)
        self.assertEqual([item["chunk_id"] for item in fused], ["shared", "keyword-first", "keyword-tail", "vector-first"])
        self.assertAlmostEqual(fused[0]["score"], (2 / 3) / 62 + (1 / 3) / 62)
        self.assertAlmostEqual(fused[2]["score"], (2 / 3) / 63)

    def test_recall_at_10_uses_gold_document_denominator_and_rank_cutoff(self) -> None:
        ranked = weighted_rrf([([hit(f"chunk-{rank}", 13 - rank) for rank in range(1, 13)], 1)], 60)
        gold = {"doc-2", "doc-10", "doc-11"}
        documents = {f"chunk-{rank}": f"doc-{rank}" for rank in range(1, 13)}
        documents["chunk-4"] = "doc-2"
        top_10 = {documents[item["chunk_id"]] for item in ranked[:10]}
        self.assertEqual(top_10 & gold, {"doc-2", "doc-10"})
        self.assertAlmostEqual(recall_at_10([documents[item["chunk_id"]] for item in ranked], gold), 2 / 3)

    async def test_rerank_switch_preserves_rrf_when_off_and_applies_order_and_threshold_when_on(self) -> None:
        state = {"fused": KEYWORD_HITS, "rewritten_query": QUERY}
        disabled = runtime_for("hybrid", rerank_enabled=False)
        skipped = await rerank_node(state, disabled)
        self.assertEqual(skipped["ranked"], KEYWORD_HITS)
        self.assertEqual(skipped["node_outcomes"]["rerank"]["status"], "skipped")
        disabled.context.models.rerank.assert_not_awaited()

        enabled = runtime_for("hybrid")
        enabled.context.models.rerank.return_value = {0: 1.25, 1: 6.5, 2: -11}
        writer = Mock()
        with patch("app.graph.get_stream_writer", return_value=writer):
            ranked = await rerank_node(state, enabled)
        writer.assert_called_once_with({"stage": "reranking", "label": "重排中"})
        enabled.context.models.rerank.assert_awaited_once_with(
            QUERY, ["keyword-first.txt\nkeyword-first", "shared.txt\nshared", "keyword-tail.txt\nkeyword-tail"],
        )
        self.assertEqual(ranked["node_outcomes"]["rerank"]["status"], "ok")
        self.assertEqual(ranked["ranked"], [hit("shared", 6.5), hit("keyword-first", 1.25)])
