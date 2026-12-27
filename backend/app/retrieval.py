# Coordinates keyword and dense recall as two independent, retriable lanes.

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal, TypedDict

from .acl import Scope
from .errors import DependencyError
from .indexes import Hit, SearchIndexes
from .model_runtime import ModelRuntime


class NodeOutcome(TypedDict):
    status: Literal["ok", "failed", "skipped"]
    attempts: int
    error: str | None


async def recall_with_retry(call: Callable[[], Awaitable[list[Hit]]]) -> tuple[list[Hit], NodeOutcome]:
    """Make at most two attempts, retaining a safe status for the graph join."""
    for attempt in (1, 2):
        try:
            return await call(), {"status": "ok", "attempts": attempt, "error": None}
        except DependencyError as exc:
            if attempt == 2:
                return [], {"status": "failed", "attempts": attempt, "error": exc.code}
            await asyncio.sleep(0.1)
    raise AssertionError("unreachable recall retry state")


async def keyword_recall(
    indexes: SearchIndexes, scope: Scope, question: str, *, top_k: int | None = None,
) -> tuple[list[Hit], NodeOutcome]:
    """Run the BM25 lane independently of embeddings and Milvus."""
    options = {} if top_k is None else {"top_k": top_k}
    return await recall_with_retry(lambda: indexes.bm25(question, scope, **options))


async def vector_recall(
    indexes: SearchIndexes, models: ModelRuntime, scope: Scope, question: str, *, top_k: int | None = None,
) -> tuple[list[Hit], NodeOutcome]:
    """Encode the question on the local CPU and run scoped dense similarity search."""
    async def run() -> list[Hit]:
        vectors = await models.embed([question])
        options = {} if top_k is None else {"top_k": top_k}
        return await indexes.dense(vectors[0], scope, **options)

    return await recall_with_retry(run)
