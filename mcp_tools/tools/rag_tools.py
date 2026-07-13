"""
MCP RAG tools: ChromaDB-backed policy search (local fallback).

DEPRECATED as a direct import path (Sprint 4): when an MCP server is running,
the triage agent uses the server-exposed search tool instead. Retained as the
in-process fallback.

Sprint 11 (RAG v2): wraps agents.policy_agent.search_policy (hybrid BM25+dense
with RRF fusion, relevance floor, citation metadata). Each returned chunk is
prefixed with its citation "[source § section]" so the agent — and anything it
writes — can name the policy it relied on. An empty result now genuinely means
"no applicable policy", not "here are the 3 least-irrelevant chunks".
"""
from typing import List


def search_hospital_policy(query: str, top_k: int = 3) -> List[str]:
    """
    Hybrid RAG search over clinic policies.
    Returns up to top_k citation-prefixed chunks; [] when nothing relevant.
    """
    try:
        from agents.policy_agent import search_policy, format_citation
        return [
            f"[{format_citation(c)}]\n{c['text']}"
            for c in search_policy(query, top_k=top_k)
        ]
    except Exception:
        return []


def search_hospital_policy_structured(query: str, top_k: int = 3) -> List[dict]:
    """Structured variant: full chunk dicts with source/section/category/score."""
    try:
        from agents.policy_agent import search_policy
        return search_policy(query, top_k=top_k)
    except Exception:
        return []
