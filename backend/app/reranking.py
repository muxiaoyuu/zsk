# Orders ACL-verified evidence with local Cross-Encoder scores.

from .acl import Evidence
from .indexes import Hit
from .model_runtime import ModelRuntime
from .settings import Settings


def truncate_utf8(text: str, byte_limit: int) -> str:
    """Limit the encoded size without splitting a Unicode character."""
    return text.encode("utf-8")[:byte_limit].decode("utf-8", errors="ignore")


async def rerank_candidates(
    models: ModelRuntime, settings: Settings, question: str,
    candidates: list[Hit], evidence: dict[str, Evidence],
) -> list[Hit]:
    """Score bounded batches, apply the evidence threshold, and retain stable ties."""
    ordered = [hit["chunk_id"] for hit in candidates if hit["chunk_id"] in evidence][:settings.rerank_top_n]
    query = truncate_utf8(question, settings.rerank_pair_bytes // 3)
    byte_budget = settings.rerank_pair_bytes - len(query.encode("utf-8"))
    scores: dict[str, float] = {}
    for start in range(0, len(ordered), settings.rerank_batch):
        ids = ordered[start:start + settings.rerank_batch]
        documents = [
            truncate_utf8(f"{evidence[key].filename}\n{evidence[key].chunk.text}", byte_budget)
            for key in ids
        ]
        returned = await models.rerank(query, documents)
        scores.update({key: returned[position] for position, key in enumerate(ids)})
    qualified = [key for key in ordered if scores[key] >= settings.rerank_min_score]
    qualified.sort(key=lambda key: -scores[key])
    return [{"chunk_id": key, "score": scores[key]} for key in qualified]
