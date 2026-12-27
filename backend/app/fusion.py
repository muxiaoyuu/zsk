# Combines independently ranked candidates with weighted reciprocal rank fusion.

from .indexes import Hit


def weighted_rrf(channels: list[tuple[list[Hit], float]], k: int) -> list[Hit]:
    """Normalize successful lane weights and use stable tie-breaking for equal RRF scores."""
    total = sum(weight for _, weight in channels)
    scores: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    for lane, weight in channels:
        unique_ids = dict.fromkeys(hit["chunk_id"] for hit in lane)
        for rank, chunk_id in enumerate(unique_ids, 1):
            scores[chunk_id] = scores.get(chunk_id, 0) + (weight / total) / (k + rank)
            best_rank[chunk_id] = min(best_rank.get(chunk_id, rank), rank)
    order = sorted(scores, key=lambda item: (-scores[item], best_rank[item], item))
    return [{"chunk_id": item, "score": scores[item]} for item in order]
