"""
Catch unbounded top-level pins in requirements/*.txt before CI does.

Sprint 22. Two CI failures in one session came from the same root cause: a
dependency declared with only a lower bound resolved to a new major version
with breaking changes.

  1. `mcp>=1.9.0` resolved to 2.3.0, which renamed FastMCP -> MCPServer, so the
     MCP container died at import and /health never came up.
  2. `google-genai>=0.3.0` resolved to 3.7.0, which broke every safety-screen
     call; the fail-open handler swallowed the errors and the safety gate
     reported a 0% recall outage as 5 missed emergencies.

Both were invisible locally because the developer venv had an older version.
This script makes the rule mechanical: every DIRECT dependency (one the project
imports) must carry an upper bound. Transitive deps pulled via `-r` are exempt —
the direct dependency is what we control.

Usage:
    python scripts/check_dependency_pins.py            # report + exit code
    python scripts/check_dependency_pins.py --list     # also list pinned deps
"""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REQUIREMENTS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "requirements",
)

# Files that declare direct dependencies (the ones the app/CI actually install).
FILES = ["base.txt", "app.txt", "mcp.txt", "dev.txt"]

# Lines that are intentionally unbounded, with the reason. Keep this list short
# and justified — an entry here means "we accept unbounded drift on this one".
ALLOWLIST = {
    "python-dotenv",
    "pydantic-settings",
    "pytest",
    "pyyaml",
    "reportlab",
    "pillow",
    "ruff",
}

# Pre-existing unbounded direct dependencies, recorded rather than fixed in one
# sweep: adding 18 speculative upper bounds at once risks breaking an install
# that currently works. The rule this script enforces is "no NEW unbounded
# direct dependency" — so this list may shrink, never grow. Pin one of these
# whenever you next touch it, and delete its entry here.
GRANDFATHERED = {
    "pydantic",                         # <3 when v3 lands; v2 is a hard API break
    "streamlit",                        # <2
    "supabase",                         # <3
    "langgraph",                        # fast-moving; pin <2 on next touch
    "langgraph-checkpoint-sqlite",
    "langgraph-checkpoint-postgres",
    "psycopg",                          # <4
    "chromadb",                         # <2
    "chroma-mcp-server",                # <1
    "rank-bm25",                        # dormant upstream
    "langchain-mcp-adapters",           # <1
    "nest-asyncio",                     # <2
    "pypdf",                            # already drifted 4 -> 7
    "langsmith",                        # <1
    "opentelemetry-sdk",                # <2
    "opentelemetry-exporter-otlp-proto-http",
    "openinference-instrumentation-langchain",
    "openinference-instrumentation-google-genai",
    "uvicorn",                          # <1
    "starlette",                        # <2
}

_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def parse_requirement(line: str):
    """Return (name, spec) for a requirement line, or None for comments/-r lines."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or stripped.startswith("-"):
        return None
    m = _NAME_RE.match(stripped)
    if not m:
        return None
    return m.group(1), m.group(3).strip()


def has_upper_bound(spec: str) -> bool:
    """True if the spec pins a maximum (has a `<` clause or `==`)."""
    return "<" in spec or "==" in spec


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="list every direct dep")
    args = parser.parse_args()

    unbounded = []
    grandfathered = []
    seen = {}

    for fname in FILES:
        path = os.path.join(REQUIREMENTS_DIR, fname)
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for lineno, line in enumerate(f, 1):
                parsed = parse_requirement(line)
                if not parsed:
                    continue
                name, spec = parsed
                if name in seen:
                    continue  # report each dependency once
                seen[name] = (fname, spec, lineno)
                if args.list:
                    print(f"  {name:35} {spec or '(no version)'}")
                if name.lower() in {a.lower() for a in ALLOWLIST}:
                    continue
                if has_upper_bound(spec):
                    continue
                if name.lower() in {g.lower() for g in GRANDFATHERED}:
                    grandfathered.append(name)
                    continue
                unbounded.append((name, fname, lineno, spec))

    print(f"\nChecked {len(seen)} direct dependencies in requirements/")
    if grandfathered:
        print(
            f"{len(grandfathered)} grandfathered (pre-existing, unbounded): "
            f"{', '.join(sorted(grandfathered))}"
        )
    if not unbounded:
        print("OK — no new unbounded direct dependency.")
        return 0

    print(f"\nFAIL: {len(unbounded)} NEW unbounded direct dependency(ies):\n")
    for name, fname, lineno, spec in unbounded:
        print(f"  {fname}:{lineno}  {name} {spec or '(no version)'}")
    print(
        "\nAn unpinned direct dependency will eventually resolve to a new major\n"
        "version. Add an upper bound (<N) — see DEVELOPMENT.md Sprint 22 for two\n"
        "CI failures this caused (mcp 2.3.0, google-genai 3.7.0). If the drift is\n"
        "genuinely safe, add the name to ALLOWLIST in this script with a reason."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
