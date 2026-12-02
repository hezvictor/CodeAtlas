"""Offline retrieval check: recall@k and MRR over a small golden set.

Usage (from ``backend/``, with the same environment as the API):

    uv run python -m scripts.eval_retrieval --user-id <uuid> --dataset tests/fixtures/retrieval_eval.example.json --kind material

The dataset is a JSON list of ``{"question": str, "expected_document_titles": [str]}``
entries. Retrieval runs through the real pipeline (query construction, hybrid
search, rerank if configured, neighbour expansion), so the numbers reflect what
the chat runtime would actually read.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID

from app.db import session_factory
from app.providers.embedding import UserEmbeddingProvider
from app.rag.query import build_queries
from app.services.retrieval_service import retrieve_chunks


def load_dataset(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("dataset must be a JSON list")
    for index, item in enumerate(data):
        if not isinstance(item, dict) or not item.get("question") or not isinstance(item.get("expected_document_titles"), list):
            raise SystemExit(f"invalid dataset entry at index {index}")
    return data


async def evaluate(user_id: UUID, dataset: list[dict], kind: str, top_k: int) -> dict:
    recalls = 0
    reciprocal_ranks = 0.0
    rows = []
    async with session_factory() as session:
        provider = UserEmbeddingProvider(session, user_id)
        for item in dataset:
            queries = build_queries(item["question"])
            chunks = await retrieve_chunks(
                session, user_id, kind, queries[0], limit=top_k,
                embedding_provider=provider, queries=queries[1:],
            )
            titles = [chunk.document_title for chunk in chunks]
            expected = set(item["expected_document_titles"])
            hit_rank = next((index for index, title in enumerate(titles, 1) if title in expected), None)
            if hit_rank:
                recalls += 1
                reciprocal_ranks += 1 / hit_rank
            rows.append({"question": item["question"], "titles": titles, "hit_rank": hit_rank})
    return {
        "recall": recalls / len(dataset) if dataset else 0.0,
        "mrr": reciprocal_ranks / len(dataset) if dataset else 0.0,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user-id", required=True, type=UUID)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--kind", default="material", choices=("material", "code"))
    parser.add_argument("--top-k", type=int, default=8)
    args = parser.parse_args()

    dataset = load_dataset(args.dataset)
    if not dataset:
        raise SystemExit("dataset is empty")
    result = asyncio.run(evaluate(args.user_id, dataset, args.kind, args.top_k))
    for row in result["rows"]:
        mark = f"hit@{row['hit_rank']}" if row["hit_rank"] else "miss"
        print(f"[{mark}] {row['question']}\n    -> {', '.join(title or '?' for title in row['titles']) or '(no result)'}")
    print(f"\nrecall@{args.top_k} = {result['recall']:.3f}    MRR = {result['mrr']:.3f}    queries = {len(dataset)}")


if __name__ == "__main__":
    main()
