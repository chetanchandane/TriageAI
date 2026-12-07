"""
Policy Agent (RAG): retrieve clinic policy context from ChromaDB and generate
draft replies or suggested next steps based on message + triage + policy.

Sprint 4: switched from EphemeralClient to PersistentClient at ./data/vector_store
so the vector store survives restarts. Run `python scripts/seed_policy.py` once to
populate the store.

Sprint 11 (RAG v2): retrieval is now a hybrid pipeline instead of raw top-k
cosine similarity:
  1. Dense (ChromaDB, local ONNX embedder — kept deliberately: offline-safe,
     zero per-query cost) and BM25 (rank_bm25 over the whole corpus, in-process;
     lexical matching rescues dense misses on drug names, form numbers,
     "90-day supply") run in parallel.
  2. Results fuse via Reciprocal Rank Fusion (score = Σ 1/(RRF_K + rank)).
  3. A relevance floor drops candidates that neither embed close enough
     (distance > RAG_MAX_DISTANCE) nor match lexically — so "no applicable
     policy" is an honest answer instead of three forced chunks feeding the
     draft prompt (a silent hallucination vector in v1).
  4. search_policy() returns structured chunks with source/section metadata for
     citations ("doc2 § 3.4 Early Refills"); get_relevant_policy() keeps the old
     list[str] contract for existing callers.
BM25 missing → pure dense with the floor (fail-open, like everything here).

Tuning knobs (env): RAG_MAX_DISTANCE (default 1.2 — squared-L2 on normalized
embeddings; 1.2 ≈ cosine 0.4), RAG_RRF_K (default 60), RAG_BM25_CANDIDATES.
"""
import os
import re
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

_LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-3.8-flash")

VECTOR_STORE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "vector_store",
)

_collection = None


def _get_collection():
    """Lazy-init ChromaDB collection with default policy documents (persistent store)."""
    global _collection
    if _collection is not None:
        return _collection
    try:
        import chromadb
        os.makedirs(VECTOR_STORE_PATH, exist_ok=True)
        client = chromadb.PersistentClient(path=VECTOR_STORE_PATH)
        coll = client.get_or_create_collection(
            "hospital_policies",
            metadata={"description": "Hospital policy documents"},
        )
        _collection = coll
        return coll
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Hybrid retrieval (RAG v2, Sprint 11)
# ---------------------------------------------------------------------------

_RAG_MAX_DISTANCE = float(os.environ.get("RAG_MAX_DISTANCE", "1.2"))
_RAG_RRF_K = int(os.environ.get("RAG_RRF_K", "60"))
_RAG_BM25_CANDIDATES = int(os.environ.get("RAG_BM25_CANDIDATES", "10"))

_bm25 = None          # (BM25Okapi, corpus list) or False after a failed build
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _get_bm25():
    """Lazy BM25 index over the full collection (~hundreds of chunks — trivial).
    Returns (BM25Okapi, corpus) or None (rank_bm25 missing / chroma empty)."""
    global _bm25
    if _bm25 is not None:
        return _bm25 or None
    try:
        from rank_bm25 import BM25Okapi
        coll = _get_collection()
        if not coll or coll.count() == 0:
            return None  # don't cache — the store may get seeded later
        data = coll.get(include=["documents", "metadatas"])
        corpus = [
            {"id": i, "text": doc, "meta": meta or {}}
            for i, doc, meta in zip(data["ids"], data["documents"], data["metadatas"])
        ]
        index = BM25Okapi([_tokenize(c["text"]) for c in corpus])
        _bm25 = (index, corpus)
        return _bm25
    except Exception:
        _bm25 = False  # cache the failure — don't retry every query
        return None


def _rrf_fuse(dense_ranked: list[str], bm25_ranked: list[str], k: int = None) -> dict[str, float]:
    """Reciprocal Rank Fusion over two ranked lists of candidate ids.
    Pure function (unit-testable without ChromaDB)."""
    k = k or _RAG_RRF_K
    scores: dict[str, float] = {}
    for ranked in (dense_ranked, bm25_ranked):
        for rank, cid in enumerate(ranked):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
    return scores


def search_policy(query: str, top_k: int = 3) -> list[dict]:
    """Hybrid policy search with relevance floor and citation metadata.

    Returns up to top_k dicts: {text, source, section, category, score,
    distance, bm25_rank}. Empty list when nothing clears the relevance floor
    (an honest "no applicable policy") or when ChromaDB is unavailable.
    """
    coll = _get_collection()
    if not coll:
        return []
    try:
        total = coll.count()
        if total == 0:
            return []
        query = (query or "").strip() or "general policy"
        n = min(max(top_k * 4, _RAG_BM25_CANDIDATES), total)

        # --- Dense leg ---
        res = coll.query(
            query_texts=[query],
            n_results=n,
            include=["documents", "metadatas", "distances"],
        )
        candidates: dict[str, dict] = {}
        dense_ranked: list[str] = []
        for cid, doc, meta, dist in zip(
            res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
        ):
            dense_ranked.append(cid)
            candidates[cid] = {"text": doc, "meta": meta or {}, "distance": dist, "bm25_rank": None}

        # --- BM25 leg (fail-open: skipped when unavailable) ---
        bm25_ranked: list[str] = []
        bundle = _get_bm25()
        if bundle:
            index, corpus = bundle
            scores = index.get_scores(_tokenize(query))
            order = sorted(range(len(corpus)), key=lambda i: scores[i], reverse=True)
            for rank, i in enumerate(order[:n]):
                if scores[i] <= 0:
                    break  # zero score = no term overlap; not a real match
                c = corpus[i]
                bm25_ranked.append(c["id"])
                entry = candidates.setdefault(
                    c["id"], {"text": c["text"], "meta": c["meta"], "distance": None, "bm25_rank": None}
                )
                entry["bm25_rank"] = rank

        # --- Fuse + relevance floor ---
        fused = _rrf_fuse(dense_ranked, bm25_ranked)
        results = []
        for cid, score in sorted(fused.items(), key=lambda kv: kv[1], reverse=True):
            c = candidates[cid]
            dense_ok = c["distance"] is not None and c["distance"] <= _RAG_MAX_DISTANCE
            bm25_ok = c["bm25_rank"] is not None and c["bm25_rank"] < top_k * 2
            if not (dense_ok or bm25_ok):
                continue
            meta = c["meta"]
            results.append({
                "text": c["text"],
                "source": meta.get("source", ""),
                "section": meta.get("section", ""),
                "category": meta.get("category", ""),
                "score": round(score, 6),
                "distance": c["distance"],
                "bm25_rank": c["bm25_rank"],
            })
            if len(results) >= top_k:
                break
        return results
    except Exception:
        return []


def format_citation(chunk: dict) -> str:
    """'doc2_medication_refill_policy.md § 3.4 Early Refills' (section optional)."""
    source = chunk.get("source", "") or "policy"
    section = chunk.get("section", "")
    return f"{source} § {section}" if section else source


def get_relevant_policy(message: str, triage_summary: str = "", top_k: int = 3) -> list[str]:
    """
    Retrieve policy snippets relevant to the message and triage summary.
    Returns list of text chunks (empty if ChromaDB unavailable OR nothing
    clears the relevance floor). Legacy list[str] contract — new callers
    should prefer search_policy() for citation metadata.
    """
    query = f"{message}\n{triage_summary}".strip()
    return [c["text"] for c in search_policy(query, top_k=top_k)]


def _policy_text_block(policy_chunks) -> str:
    """Render policy chunks (dicts with citations, or legacy strings) for prompts."""
    if not policy_chunks:
        return "No applicable policy was retrieved."
    parts = []
    for c in policy_chunks:
        if isinstance(c, dict):
            parts.append(f"[{format_citation(c)}]\n{c.get('text', '')}")
        else:
            parts.append(str(c))
    return "\n\n".join(parts)


def generate_draft_reply(
    message: str,
    triage_result: dict,
    policy_chunks: Optional[list] = None,
) -> str:
    """
    Generate a policy-grounded draft reply for staff to edit.
    Uses Gemini when LLM_GEMINI_API_KEY is set; otherwise returns a short placeholder.

    policy_chunks may be search_policy() dicts (preferred — enables citations)
    or legacy plain strings.
    """
    if policy_chunks is None:
        policy_chunks = search_policy(
            f"{message}\n{triage_result.get('summary', '')}".strip()
        )
    policy_text = _policy_text_block(policy_chunks)
    api_key = os.environ.get("LLM_GEMINI_API_KEY")
    if not api_key:
        return f"[Draft reply – add LLM key to generate]\nPolicy context:\n{policy_text[:200]}..."

    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        prompt = f"""You are a clinic staff member drafting a reply to a patient message. Use the clinic policy context below. Be professional and concise. Do not make medical diagnoses.

Patient message:
{message[:1500]}

Triage: {triage_result.get('urgency', 'N/A')} – {triage_result.get('summary', '')}
Recommended queue: {triage_result.get('recommended_queue', '')}

Policy context (bracketed headers name the source policy document and section):
{policy_text[:2500]}

Write a short draft reply (2-4 sentences) that staff can edit before sending. Ground every policy claim in the context above — when you state a rule or timeframe, mention the policy naturally (e.g. "per our medication refill policy"). If the context says no applicable policy was retrieved, do NOT invent policy details — keep the reply general. If the message is an emergency, suggest they call 911 or go to the ER."""
        response = client.models.generate_content(
            model=_LLM_MODEL,
            contents=prompt,
        )
        return (response.text or "").strip() or "[No draft generated.]"
    except Exception:
        return f"[Draft generation failed.] Policy context:\n{policy_text[:300]}..."


def generate_next_steps(
    message: str,
    triage_result: dict,
    policy_chunks: Optional[list] = None,
) -> list[str]:
    """
    Generate suggested next steps for staff based on message, triage, and policy.
    Returns a list of short action items. Accepts search_policy() dicts or strings.
    """
    if policy_chunks is None:
        policy_chunks = get_relevant_policy(message, triage_result.get("summary", ""))
    policy_text = _policy_text_block(policy_chunks) if policy_chunks else ""
    api_key = os.environ.get("LLM_GEMINI_API_KEY")
    if not api_key:
        steps = ["Review policy context (enable LLM for AI suggestions)"]
        if triage_result.get("urgency") == "EMERGENCY":
            steps.insert(0, "Prioritize: consider immediate outreach or 911 guidance")
        if triage_result.get("recommended_queue"):
            steps.append(f"Route to: {triage_result['recommended_queue']}")
        return steps

    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        prompt = f"""Given this patient message and triage, suggest 2-4 concrete next steps for clinic staff. One per line, short phrases.

Patient message: {message[:800]}
Triage: {triage_result.get('urgency')} – {triage_result.get('summary')}
Queue: {triage_result.get('recommended_queue')}
Policy: {policy_text[:1000]}

Output only the list of steps, one per line, no numbering."""
        response = client.models.generate_content(
            model=_LLM_MODEL,
            contents=prompt,
        )
        text = (response.text or "").strip()
        steps = [s.strip() for s in text.split("\n") if s.strip()]
        return steps[:5] if steps else ["Review and route per triage."]
    except Exception:
        return ["Review and route per triage.", "Check policy if needed."]
