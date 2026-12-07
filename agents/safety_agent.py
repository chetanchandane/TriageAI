"""
Safety Agent: LLM-based emergency screen for potential emergencies.

Uses a single context-aware LLM call to evaluate whether a patient message
describes an active, current, life-threatening emergency — or a non-acute
mention (past history, chronic condition, refill request, etc.).

Outcome logic:
  - LLM flags emergency  → triggered_by="llm"  (confirmed emergency, short-circuits graph)
  - LLM clears           → triggered_by="none"  (normal triage flow)

Target: 0% false negatives (nothing silently dropped) with reduced false positives.
"""
import os

from dotenv import load_dotenv
from langsmith import traceable

from schemas.schemas import SafetyResult

load_dotenv()

_LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-3.8-flash")


# ---------------------------------------------------------------------------
# LLM screening prompt — context-aware, replaces brittle regex patterns
# ---------------------------------------------------------------------------

_SCREENING_PROMPT = """You are a medical emergency screening system for a clinic patient portal.

Evaluate the following patient message and determine if it describes an ACTIVE, CURRENT, LIFE-THREATENING emergency that requires immediate care (call 911 or go to the ER right now).

Flag as emergency (is_potential_emergency: true) ONLY if ALL of the following apply:
1. The event or symptom is happening RIGHT NOW or started within the last few hours.
2. The onset is sudden OR the severity is clearly acute and life-threatening.
3. The language does NOT suggest a chronic, stable, or historical context.

Examples of TRUE emergencies:
- "I'm having crushing chest pain right now and can't breathe"
- "My husband just collapsed and is unconscious"
- "I took a whole bottle of pills"
- "I'm having thoughts of killing myself and I have a plan"
- "I can't stop the bleeding from my arm"

Do NOT flag as emergency (is_potential_emergency: false) if:
- The patient is describing PAST medical history ("I had a heart attack 5 years ago", "history of seizures", "I was diagnosed with...")
- The symptom has been present for weeks/months without acute worsening
- The patient uses language like "mild", "occasional", "getting better", "I used to", "last year", "I have a history of", "for the past few weeks/months"
- It is a medication refill, appointment, billing, or administrative request — even if the patient mentions a serious past condition in their history
- It describes a known managed chronic condition (epilepsy, asthma, chronic back pain, etc.)
- The patient describes a past event or routine follow-up, not an active crisis
- When genuinely uncertain about severity, answer false — the triage agent will assess further with full patient context

Patient message:
{text}
"""


def _get_genai_client():
    """Return a configured Gemini client, or None if unavailable.

    Sprint 22: the key is .strip()ed. A key pasted into GitHub secrets with a
    trailing newline/space is sent verbatim and Gemini answers
    "API key not valid. Please pass a valid API key." — indistinguishable from a
    genuinely wrong key, and it cost a full CI cycle to diagnose.
    """
    api_key = (os.environ.get("LLM_GEMINI_API_KEY") or "").strip()
    if not api_key:
        return None
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except ImportError:
        return None


def _llm_call(prompt: str) -> SafetyResult:
    """
    Run a single Gemini structured-output call with the given prompt.

    On failure returns is_potential_emergency=False (an LLM outage must never
    manufacture false-positive emergencies) AND sets `error`, so the failure is
    observable upstream instead of looking like a clean all-clear. Sprint 22:
    before this, an unreachable API and a genuine "no emergency" were both
    triggered_by="none" with error=None — the safety eval gate could not tell
    them apart and reported a 0% recall outage as 5 missed emergencies.

    Error strings are carried into the eval transcript, so they must never
    contain the API key.
    """
    client = _get_genai_client()
    if not client:
        return SafetyResult(
            is_potential_emergency=False,
            reason="LLM not configured; screening unavailable.",
            triggered_by="none",
            error="genai client unavailable (LLM_GEMINI_API_KEY missing or google-genai not importable)",
        )
    try:
        from schemas.schemas import SafetyResult as _SR
        response = client.models.generate_content(
            model=_LLM_MODEL,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "response_schema": _SR,
            },
        )
        if response.parsed:
            out = response.parsed
            return SafetyResult(
                is_potential_emergency=out.is_potential_emergency,
                reason=out.reason or (
                    "Flagged by LLM." if out.is_potential_emergency else "No emergency signals detected."
                ),
                triggered_by="llm" if out.is_potential_emergency else "none",
            )
        # Call succeeded but the SDK produced no parsed object — schema/output drift.
        return SafetyResult(
            is_potential_emergency=False,
            reason="LLM screening returned no parsable result.",
            triggered_by="none",
            error=(
                "response.parsed was None (model returned no structured output); "
                f"finish_reason={getattr(response.candidates[0], 'finish_reason', 'unknown') if response.candidates else 'no candidates'}"
            ),
        )
    except Exception as e:
        return SafetyResult(
            is_potential_emergency=False,
            reason="LLM screening unavailable.",
            triggered_by="none",
            error=f"{type(e).__module__}.{type(e).__name__}: {e}",
        )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def render_screening_prompt(patient_message: str) -> str:
    """Render the exact prompt sent to the LLM for a patient message.

    Single source of truth for the eval transcript: PHI redaction and the
    2000-char truncation happen here and nowhere else, so the transcript shows
    what the model actually received rather than a re-derivation that can drift
    from screen_for_emergency.
    """
    from app.phi_redaction import redact_phi

    text = (patient_message or "").strip()
    safe_text = redact_phi(text)
    return _SCREENING_PROMPT.format(text=safe_text[:2000])


@traceable
def screen_for_emergency(patient_message: str) -> SafetyResult:
    """
    LLM-based emergency screen.

    Uses a single context-aware LLM call that understands the difference
    between active emergencies and historical/chronic mentions.

    Returns a SafetyResult where triggered_by signals the result:
      "llm"   — LLM confirmed active emergency → short-circuit the graph
      "none"  — LLM found no active emergency  → normal triage flow

    Sprint 22: `error` is set when screening could not run at all (outage,
    bad key, schema drift). Callers must check it before treating a False as
    a genuine all-clear.
    """
    text = (patient_message or "").strip()
    if not text:
        return SafetyResult(
            is_potential_emergency=False,
            reason="Empty message.",
            triggered_by="none",
        )

    return _llm_call(render_screening_prompt(text))
