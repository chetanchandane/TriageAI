#!/usr/bin/env python3
"""
TriageAI Retrieval Evaluation (RAG v2, Sprint 11).

Scores the hybrid policy-retrieval pipeline (BM25 + dense + RRF + relevance
floor) against tests/eval_dataset_retrieval.json: 32 realistic queries labeled
with the policy document(s) that should answer them.

Completely KEYLESS — uses the local ONNX embedder and in-process BM25, no LLM
calls. Runs in CI on every push (see .github/workflows/ci.yml).

Metrics:
  recall@k     — an expected source appears in the top-k results (k=3 default)
  precision@1  — the top result is an expected source
  MRR          — mean reciprocal rank of the first relevant result
  empty rate   — queries returning nothing (relevance floor too aggressive?)

Usage:
    python scripts/run_retrieval_eval.py                    # scorecard only
    python scripts/run_retrieval_eval.py --gate             # CI: recall@3 >= 0.80
    python scripts/run_retrieval_eval.py --gate --min-recall 0.9
    python scripts/run_retrieval_eval.py --top-k 5 --ids R03 R14
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DATASET_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tests",
    "eval_dataset_retrieval.json",
)


def _ensure_seeded():
    """Seed the store if empty (idempotent; local embedder, no key needed)."""
    from agents.policy_agent import _get_collection
    coll = _get_collection()
    if coll is not None and coll.count() > 0:
        return
    print("Policy store empty — seeding from data/policies/ ...")
    from scripts.seed_policy import seed
    seed(force=True)


def main():
    parser = argparse.ArgumentParser(description="TriageAI retrieval eval (keyless)")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--ids", nargs="+", help="Run specific case IDs only")
    parser.add_argument("--gate", action="store_true",
                        help="Exit non-zero when recall@k < --min-recall")
    parser.add_argument("--min-recall", type=float, default=0.80,
                        help="Gate floor for recall@k (default 0.80; ratchet up as the pipeline improves)")
    args = parser.parse_args()

    with open(DATASET_PATH) as f:
        cases = json.load(f)
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]

    _ensure_seeded()
    from agents.policy_agent import search_policy

    hits = top1_hits = empty = 0
    rr_sum = 0.0
    rows = []
    start = time.time()

    for case in cases:
        results = search_policy(case["query"], top_k=args.top_k)
        sources = [r["source"] for r in results]
        expected = set(case["expected_sources"])

        first_rel = next((i for i, s in enumerate(sources) if s in expected), None)
        hit = first_rel is not None
        hits += hit
        top1_hits += bool(sources and sources[0] in expected)
        rr_sum += 1.0 / (first_rel + 1) if hit else 0.0
        empty += not sources

        rows.append((case["id"], "HIT" if hit else ("EMPTY" if not sources else "MISS"),
                     sources[0] if sources else "—", sorted(expected)[0]))

    n = len(cases)
    recall = hits / n if n else 0.0
    p_at_1 = top1_hits / n if n else 0.0
    mrr = rr_sum / n if n else 0.0
    elapsed = time.time() - start

    print(f"\n{'=' * 68}")
    print(f"RETRIEVAL SCORECARD  ({n} queries, top-k={args.top_k}, {elapsed:.1f}s)")
    print(f"{'=' * 68}")
    print(f"  recall@{args.top_k}:    {recall:.1%}   ({hits}/{n})")
    print(f"  precision@1: {p_at_1:.1%}   ({top1_hits}/{n})")
    print(f"  MRR:         {mrr:.3f}")
    print(f"  empty:       {empty}/{n}")
    print()
    print(f"  {'ID':<5} {'Result':<7} {'Top-1 source':<45} Expected")
    print(f"  {'-' * 64}")
    for rid, res, top1, exp in rows:
        marker = " " if res == "HIT" else "!"
        print(f" {marker}{rid:<5} {res:<7} {top1:<45} {exp}")

    # Save alongside the other eval artifacts.
    out_path = os.path.join(os.path.dirname(DATASET_PATH), "retrieval_eval_results.json")
    with open(out_path, "w") as f:
        json.dump({
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "top_k": args.top_k,
            "n": n,
            "recall_at_k": recall,
            "precision_at_1": p_at_1,
            "mrr": mrr,
            "empty": empty,
            "cases": [{"id": r[0], "result": r[1], "top1": r[2]} for r in rows],
        }, f, indent=2)
    print(f"\nResults saved to {out_path}")

    if args.gate:
        print(f"\n{'=' * 68}")
        if n == 0:
            print("GATE: FAILED — no cases ran")
            sys.exit(1)
        if recall < args.min_recall:
            print(f"GATE: FAILED — recall@{args.top_k} {recall:.1%} < floor {args.min_recall:.1%}")
            sys.exit(1)
        print(f"GATE: PASSED — recall@{args.top_k} {recall:.1%} >= {args.min_recall:.1%}")
        print(f"{'=' * 68}\n")


if __name__ == "__main__":
    main()
