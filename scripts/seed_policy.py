"""
Seed the persistent ChromaDB vector store from hospital policy documents.

Supports Markdown (.md/.markdown), plain text (.txt), and PDF (.pdf) files.
Markdown is preferred — it extracts cleanly, unlike PDFs whose text layer often
injects per-word whitespace noise.

Sprint 11 (RAG v2): Markdown is chunked structure-aware — split on #/##/###
headings first, then size-capped within each section. Every chunk carries
metadata (source, section, policy category) and its section title is prepended
to the stored text, so both dense and BM25 retrieval see the heading context
that flat fixed-size chunking used to destroy. Citations ("doc2 § 3.4 Early
Refills") are built from this metadata downstream.

Usage (run from project root):
    python scripts/seed_policy.py                # skip if collection already populated
    python scripts/seed_policy.py --force        # wipe collection and reseed

Place policy files in data/policies/ before running.
Output directory: ./data/vector_store/
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import chromadb

VECTOR_STORE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "vector_store",
)
POLICIES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "policies",
)
COLLECTION_NAME = "hospital_policies"

CHUNK_SIZE = 1000     # max characters per chunk (within a section)
CHUNK_OVERLAP = 100   # overlap between consecutive chunks of the same section

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def _derive_category(fname: str) -> str:
    """Policy category from the filename: doc2_medication_refill_policy.md
    → 'medication_refill_policy'."""
    stem = os.path.splitext(os.path.basename(fname))[0]
    return re.sub(r"^doc\d+_", "", stem)


def _split_markdown_sections(text: str) -> list[tuple[str, str]]:
    """Split markdown into (section_title, body) pairs at #/##/### headings.

    The deepest most-recent heading names the section (e.g. '3.4 Early Refills').
    Content before any heading gets an empty title.
    """
    sections: list[tuple[str, str]] = []
    title = ""
    buf: list[str] = []

    def _flush():
        body = "\n".join(buf).strip()
        if body:
            sections.append((title, body))

    for line in text.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            _flush()
            buf = []
            title = m.group(2).strip().strip("*_ ").strip()
        else:
            buf.append(line)
    _flush()
    return sections


# File extensions we know how to read.
SUPPORTED_EXTS = (".md", ".markdown", ".txt", ".pdf")


def _extract_text_from_pdf(path: str) -> str:
    """Extract plain text from a PDF file using pypdf.

    Collapses pypdf's per-word whitespace noise so chunks are clean prose.
    """
    import re

    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        pages = []
        for page in reader.pages:
            text = re.sub(r"\s+", " ", page.extract_text() or "").strip()
            if text:
                pages.append(text)
        return "\n\n".join(pages)
    except Exception as e:
        print(f"  [warn] Could not parse {path}: {e}")
        return ""


def _extract_text_from_textfile(path: str) -> str:
    """Read a Markdown or plain-text file as UTF-8 (lenient on bad bytes).

    Markdown is kept as-is — headings and lists are meaningful retrieval signal,
    and the text extracts cleanly without the whitespace noise PDFs suffer from.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception as e:
        print(f"  [warn] Could not read {path}: {e}")
        return ""


def _extract_text(path: str) -> str:
    """Dispatch to the right extractor based on file extension."""
    if path.lower().endswith(".pdf"):
        return _extract_text_from_pdf(path)
    return _extract_text_from_textfile(path)


def _sliding_chunks(text: str) -> list[str]:
    """Size-capped sliding window over one section's body."""
    out = []
    start = 0
    while start < len(text):
        piece = text[start:start + CHUNK_SIZE].strip()
        if piece:
            out.append(piece)
        start += CHUNK_SIZE - CHUNK_OVERLAP
    return out


def _chunk_document(text: str, source: str) -> list[dict]:
    """Structure-aware chunking (RAG v2).

    Markdown: split into heading-titled sections, size-cap within each, and
    prepend the section title to the stored text (retrieval signal for both
    embedder and BM25). Non-markdown (.txt/.pdf text): flat sliding window.
    """
    category = _derive_category(source)
    chunks: list[dict] = []
    idx = 0

    is_markdown = source.lower().endswith((".md", ".markdown"))
    sections = _split_markdown_sections(text) if is_markdown else [("", text)]

    for section_title, body in sections:
        for piece in _sliding_chunks(body):
            stored = f"[{section_title}] {piece}" if section_title else piece
            chunks.append({
                "text": stored,
                "source": source,
                "section": section_title,
                "category": category,
                "chunk_idx": idx,
            })
            idx += 1
    return chunks


def load_documents() -> list[dict]:
    """Walk POLICIES_DIR, parse every supported file, return list of chunk dicts."""
    if not os.path.isdir(POLICIES_DIR):
        print(f"[error] Policies directory not found: {POLICIES_DIR}")
        print("  Create data/policies/ and place your policy files there.")
        sys.exit(1)

    files = [
        f for f in os.listdir(POLICIES_DIR)
        if f.lower().endswith(SUPPORTED_EXTS)
    ]
    if not files:
        print(f"[error] No supported files ({', '.join(SUPPORTED_EXTS)}) in {POLICIES_DIR}")
        sys.exit(1)

    all_chunks = []
    for fname in sorted(files):
        path = os.path.join(POLICIES_DIR, fname)
        print(f"  Parsing: {fname}")
        text = _extract_text(path)
        if not text:
            print(f"  [skip] No text extracted from {fname}")
            continue
        chunks = _chunk_document(text, source=fname)
        n_sections = len({c["section"] for c in chunks})
        print(f"    → {len(chunks)} chunks across {n_sections} sections")
        all_chunks.extend(chunks)

    return all_chunks


def seed(force: bool = False):
    os.makedirs(VECTOR_STORE_PATH, exist_ok=True)
    client = chromadb.PersistentClient(path=VECTOR_STORE_PATH)

    if force:
        print(f"--force: deleting existing '{COLLECTION_NAME}' collection.")
        try:
            client.delete_collection(COLLECTION_NAME)
        except Exception:
            pass

    coll = client.get_or_create_collection(
        COLLECTION_NAME,
        metadata={"description": "Hospital policy documents"},
    )

    if not force and coll.count() > 0:
        print(f"Collection '{COLLECTION_NAME}' already has {coll.count()} chunks — skipping.")
        print("  Run with --force to wipe and reseed.")
        return

    print(f"Loading policy documents from: {POLICIES_DIR}")
    chunks = load_documents()

    if not chunks:
        print("[error] No chunks produced — nothing seeded.")
        sys.exit(1)

    ids = [f"{c['source']}__chunk_{c['chunk_idx']}" for c in chunks]
    documents = [c["text"] for c in chunks]
    metadatas = [
        {
            "source": c["source"],
            "section": c["section"],
            "category": c["category"],
            "chunk_idx": c["chunk_idx"],
        }
        for c in chunks
    ]

    coll.upsert(documents=documents, ids=ids, metadatas=metadatas)
    print(f"\nSeeded {len(chunks)} chunks from {len(set(c['source'] for c in chunks))} file(s) into '{COLLECTION_NAME}'.")
    print(f"Store location: {VECTOR_STORE_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed ChromaDB with hospital policy PDFs.")
    parser.add_argument("--force", action="store_true", help="Wipe existing collection and reseed.")
    args = parser.parse_args()
    seed(force=args.force)
