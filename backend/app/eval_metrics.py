# Computes deterministic evaluation metric numerators and denominators from individual results.

from collections.abc import Sequence


def recall_at_10(ranked_ids: Sequence[str], expected_ids: set[str]) -> float | None:
    """Count unique gold hits in the first ten original ranks over all expected gold IDs."""
    return len(set(ranked_ids[:10]) & expected_ids) / len(expected_ids) if expected_ids else None


def ratio(numerator: int | float, denominator: int) -> float | None:
    """Leave unmeasurable metrics unset rather than treating missing evidence as zero."""
    return numerator / denominator if denominator else None


def summarize_results(results: list[dict]) -> dict:
    """Aggregate gold-set macro recall, citation precision, abstention and ACL rejections."""
    recall = [row["recall_at_10"] for row in results if row["recall_at_10"] is not None]
    chunk_recall = [row["chunk_recall_at_10"] for row in results if row["chunk_recall_at_10"] is not None]
    refusals = [row["correct_abstain"] for row in results if row["correct_abstain"] is not None]
    checked = sum(row["citations_checked"] for row in results)
    supported = sum(row["citations_supported"] for row in results)
    return {
        "cases_processed": len(results),
        "unscored_errors": sum(bool(row["error_code"]) for row in results),
        "recall_at_10": ratio(sum(recall), len(recall)), "recall_cases": len(recall),
        "chunk_recall_at_10": ratio(sum(chunk_recall), len(chunk_recall)), "chunk_recall_cases": len(chunk_recall),
        "citation_accuracy": ratio(supported, checked), "citations_supported": supported, "citations_checked": checked,
        "correct_abstain_rate": ratio(sum(refusals), len(refusals)),
        "correct_abstain_count": sum(refusals), "abstain_cases": len(refusals),
        "unauthorized_hits": sum(row["unauthorized_hits"] for row in results),
    }
