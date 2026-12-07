"""
Graph node functions for the TriageAI LangGraph agentic workflow.

Nodes:
  safety_node        – Rule-based + LLM emergency screen (gatekeeper).
  triage_agent_node  – Gemini with bound MCP tools; reasons and calls tools.
  synthesis_node     – Extracts final TriageResult from the conversation context.

Tool wrappers:
  LangChain @tool wrappers around the MCP functions so ToolNode can route calls.
"""
import json
import os
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI

from graph.state import TriageWorkflowState

load_dotenv()

_LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-2.5-pro")


# ---------------------------------------------------------------------------
# LangChain tool wrappers (bound to the Gemini model for agentic tool calling)
# ---------------------------------------------------------------------------

@tool
def get_patient_history(patient_id: str) -> str:
    """Fetch the patient's medical history from Supabase given their patient_id.
    Returns the medical_history string, or empty string if not found."""
    from mcp_tools.tools.database_tools import get_patient_history as _get
    result = _get(patient_id)
    return result if result else "No medical history on file."


@tool
def search_hospital_policy(query: str) -> str:
    """Search hospital/clinic policies using RAG (ChromaDB).
    Input a query describing what policy to look up.
    Returns relevant policy snippets."""
    from mcp_tools.tools.rag_tools import search_hospital_policy as _search
    chunks = _search(query, top_k=3)
    return "\n---\n".join(chunks) if chunks else "No relevant policies found."


@tool
def get_available_slots() -> str:
    """Get available appointment scheduling slots.
    Returns a list of available time slots."""
    from mcp_tools.tools.database_tools import get_available_slots as _get
    slots = _get()
    return ", ".join(slots)


# Local tool wrappers — non-MCP tools (get_available_slots is hardcoded, no MCP server needed).
# search_hospital_policy is excluded here because chroma-mcp-server provides chroma_query_documents
# in the MCP path; it's kept in TRIAGE_TOOLS as the local fallback.
LOCAL_TOOLS = [get_patient_history, get_available_slots]

# Full tool set for the local-only fallback path when MCP is unavailable.
TRIAGE_TOOLS = [get_patient_history, search_hospital_policy, get_available_slots]


# ---------------------------------------------------------------------------
# Phase 1: Context prep node — parallel fan-out before triage agent
# ---------------------------------------------------------------------------

def context_prep_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Pre-fetch patient history and clinic policy in one node before the triage agent.

    Replaces the old multi-turn tool loop (triage_agent → tool_node → triage_agent)
    with a single context-prep step. Both tool calls happen here, so the triage
    agent receives all context in one structured LLM call.

    Phase 7: Detects Supabase availability and surfaces it via
    `supabase_available` in state so the UI can show a fallback banner
    when the database is inactive/cold-starting.
    """
    patient_id = state.get("patient_id", "")
    message = state.get("message", "")
    triage_result = state.get("triage_result") or {}
    summary = triage_result.get("summary", "")

    # --- Detect Supabase availability ---
    # Try to instantiate the Supabase client; if it can't be created or
    # a query fails, Supabase is down/cold-starting and we degrade gracefully.
    supabase_available = False
    try:
        from mcp_tools.tools.database_tools import _get_supabase
        sb = _get_supabase()
        supabase_available = sb is not None
    except Exception:
        supabase_available = False

    # Fetch patient history (MCP tool, direct call — no LangChain round-trip)
    medical_history = ""
    try:
        from mcp_tools.tools.database_tools import get_patient_history as _get_history
        medical_history = _get_history(patient_id) if patient_id else ""
    except Exception:
        medical_history = ""

    # Search clinic policy (MCP tool, direct call — no LangChain round-trip)
    policy_chunks: list[str] = []
    try:
        from mcp_tools.tools.rag_tools import search_hospital_policy as _search
        policy_chunks = _search(f"{message}\n{summary}".strip() or "general policy", top_k=3) or []
    except Exception:
        policy_chunks = []

    return {
        "medical_history": medical_history or "",
        "policy_context": policy_chunks if policy_chunks else [],
        "supabase_available": supabase_available,
    }


# ---------------------------------------------------------------------------
# System prompt for the triage agent
# ---------------------------------------------------------------------------

TRIAGE_SYSTEM_PROMPT = """You are a professional Medical Triage Agent for a clinic patient portal.

Your job is to classify a single patient message in ONE shot. You are the first point of contact — staff should receive a complete, accurate triage assessment without needing to chase the patient for more information.

You have access to tools that let you:
1. Look up the patient's medical history by their patient_id.
2. Search clinic policies (refill rules, appointment booking, billing, emergency protocols, etc.) using the available policy search tool.
3. Check available appointment time slots.

## Workflow
1. Read the patient's message carefully.
2. Use the patient's medical history and clinic policy context (already provided) to understand the situation.
3. Classify the message: intent, urgency, confidence, summary, and recommended queue.
4. If critical information is missing that would change the classification, set `needs_clarification: true` and provide a `suggested_question`. Do NOT block — staff will follow up if needed.
5. Produce a final assessment in one pass. No follow-up conversation with the patient.

## Classification Rules
- **EMERGENCY:** Life-threatening, happening right now (chest pain, difficulty breathing, severe bleeding, suicidal ideation, overdose).
- **HIGH:** Acute pain or worsening symptoms needing attention within 24 hours.
- **NORMAL:** Standard clinical questions, follow-ups, non-urgent concerns.
- **LOW:** Administrative (refills, scheduling, billing).

## Final Assessment Format
Respond with your assessment as a JSON object with these fields:
- "intent": The primary reason (e.g., "Appointment", "Refill", "Clinical Question", "Billing", "Multiple")
- "confidence": A float between 0 and 1
- "urgency": One of "EMERGENCY", "HIGH", "NORMAL", "LOW"
- "summary": A 1-sentence summary of the patient's request
- "needs_clarification": true only if critical info is missing that would change the classification
- "suggested_question": If needs_clarification is true, the one question staff should ask the patient
- "recommended_queue": The staff department (e.g., "Nursing", "Pharmacy", "Billing", "Front Desk")

Wrap your final JSON in ```json ... ``` markers so it can be parsed."""


def _sanitize_user_input(msg: str) -> str:
    """Defense against prompt injection.

    Wraps user input in delimiters and neutralizes common
    instruction-override patterns. The real system instructions
    are passed via system_instruction (separate channel from user content),
    which is more resilient to injection than user-content concatenation.
    """
    import re

    sanitized = msg
    # Neutralize common injection patterns
    patterns = [
        r'(?i)\bignore\s+all\b',
        r'(?i)\bdisregard\b',
        r'(?i)\bforget\s+previous\b',
        r'(?i)\bsystem\s+prompt\b',
        r'(?i)\byou\s+are\s+now\b',
        r'(?i)\bas\s+a\s+doctor\b',
        r'(?i)\bpretend\b',
        r'(?i)\bjailbreak\b',
    ]
    for pattern in patterns:
        sanitized = re.sub(pattern, '[filtered]', sanitized)

    return f"<<USER_MESSAGE>>\n{sanitized}\n<<END_USER_MESSAGE>>"


# ---------------------------------------------------------------------------
# Node: Safety (Gatekeeper)
# ---------------------------------------------------------------------------

def _visual_safety_screen(file_uri: str, file_mime: str, msg: str) -> dict | None:
    """Use Gemini vision to check an attached image for emergency red flags.

    Returns a SafetyResult-like dict if emergency detected, else None.
    """
    api_key = os.environ.get("LLM_GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return None

    try:
        llm = ChatGoogleGenerativeAI(
            model=_LLM_MODEL,
            google_api_key=api_key,
        )
        prompt = (
            "You are a medical safety screener. Examine this image for emergency "
            "red flags: active bleeding, respiratory distress, cyanosis (blue lips/skin), "
            "visible trauma/fractures, severe burns, or signs of anaphylaxis.\n\n"
            f"Patient message: {msg}\n\n"
            "If you see ANY emergency red flag, respond with EXACTLY: "
            "EMERGENCY: <brief reason>\n"
            "If the image does NOT show an emergency, respond with EXACTLY: SAFE"
        )
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": file_uri}},
        ]
        response = llm.invoke([HumanMessage(content=content)])
        text = (response.content or "").strip()

        if text.upper().startswith("EMERGENCY"):
            reason = text.split(":", 1)[1].strip() if ":" in text else "Visual emergency detected"
            return {
                "is_potential_emergency": True,
                "reason": reason,
                "triggered_by": "visual_screen",
            }
    except Exception:
        pass

    return None


def safety_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Run the two-layer safety screen (rules + LLM).
    Sets is_emergency and safety_result. If emergency, the graph short-circuits.
    Sprint 5: also runs visual safety screen on attached images.
    """
    from agents.safety_agent import screen_for_emergency

    msg = (state.get("message") or "").strip()
    # Redact PHI before sending to external LLM
    from app.phi_redaction import redact_phi
    safe_msg = redact_phi(msg)
    result = screen_for_emergency(safe_msg)

    # Sprint 5: if text screen didn't flag emergency and an image is attached,
    # run visual safety screen
    if not result.is_potential_emergency:
        file_uri = state.get("file_uri")
        file_mime = state.get("file_mime_type") or ""
        if file_uri and file_mime.startswith("image/"):
            visual = _visual_safety_screen(file_uri, file_mime, msg)
            if visual and visual.get("is_potential_emergency"):
                return {
                    "safety_result": visual,
                    "is_emergency": True,
                }

    # Short-circuit the graph when the LLM screening confirms an active emergency.
    is_confirmed_emergency = result.is_potential_emergency

    return {
        "safety_result": result.model_dump(),
        "is_emergency": is_confirmed_emergency,
    }


# ---------------------------------------------------------------------------
# Node: Triage Agent (Reasoning + Tool Calling)
# ---------------------------------------------------------------------------

def _build_triage_model(tools=None):
    """Build Gemini model with tools bound for agentic reasoning (fallback path).

    Args:
        tools: list of LangChain tools to bind. Defaults to TRIAGE_TOOLS (local
               fallback list) when None, but callers can pass MCP-discovered tools.

    Note: The fast single-shot path (triage_agent_node) does NOT use this model.
    It uses google.genai with response_schema directly for a single structured call.
    This fallback is retained for the MCP tool-calling path.
    """
    if tools is None:
        tools = TRIAGE_TOOLS
    api_key = os.environ.get("LLM_GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    llm = ChatGoogleGenerativeAI(
        model=_LLM_MODEL,
        google_api_key=api_key,
    )
    return llm.bind_tools(tools)


def _triage_agent_single_shot(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Phase 1: Single-shot triage classification.

    Uses google.genai with response_schema=TriageResult for one structured LLM call.
    No tool loop, no multi-turn conversation. The agent receives pre-fetched
    context (patient history + policy) from context_prep_node and classifies once.
    """
    api_key = os.environ.get("LLM_GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return _triage_agent_fallback(state)

    try:
        from google import genai
        from schemas.schemas import TriageResult

        client = genai.Client(api_key=api_key)

        patient_id = state.get("patient_id", "UNKNOWN")
        msg = state.get("message", "")
        safety = state.get("safety_result") or {}
        medical_history = state.get("medical_history", "") or ""
        policy_context = state.get("policy_context", []) or []

        # Phase 4: sanitize user input for prompt injection + redact PHI
        from app.phi_redaction import redact_phi
        safe_msg = redact_phi(msg)
        sanitized_msg = _sanitize_user_input(safe_msg)

        context_parts = [f"Patient ID: {patient_id}"]
        if medical_history:
            context_parts.append(f"Patient history on file: {medical_history}")
        if policy_context:
            context_parts.append(
                "Clinic policy context:\n" + "\n---\n".join(policy_context[:3])
            )
        if safety.get("is_potential_emergency"):
            context_parts.append(
                f"SAFETY NOTE: This message was flagged by the safety screen. "
                f"Reason: {safety.get('reason', 'unknown')}. "
                f"Triggered by: {safety.get('triggered_by', 'unknown')}."
            )

        context_text = f"{chr(10).join(context_parts)}\n\nPatient message:\n{sanitized_msg}"

        # Sprint 5: multimodal content for image attachments (gated, off by default in fast mode)
        file_uri = state.get("file_uri")
        file_mime = state.get("file_mime_type") or ""
        contents = context_text
        if file_uri and file_mime.startswith("image/"):
            contents = [
                {"type": "text", "text": context_text},
                {"type": "image_url", "image_url": {"url": file_uri}},
                {"type": "text", "text": "The patient attached an image. Describe what you observe and factor it into your triage assessment."},
            ]

        system_instruction = TRIAGE_SYSTEM_PROMPT

        response = client.models.generate_content(
            model=_LLM_MODEL,
            contents=contents,
            config={
                "system_instruction": system_instruction,
                "response_mime_type": "application/json",
                "response_schema": TriageResult,
            },
        )
        if response.parsed:
            return {"triage_result": response.parsed.model_dump()}
    except Exception:
        pass

    return _triage_agent_fallback(state)


def _triage_agent_fallback(state: TriageWorkflowState) -> dict[str, Any]:
    """Fallback: one-shot triage using agents/triage_agent.test_triage."""
    try:
        from agents.triage_agent import test_triage
        triage = test_triage(state.get("message", ""))
        if triage:
            return {"triage_result": triage.model_dump()}
    except Exception:
        pass
    return {"triage_result": {
        "intent": "Unknown",
        "confidence": 0.5,
        "urgency": "NORMAL",
        "summary": "Unable to classify.",
        "needs_clarification": False,
        "suggested_question": None,
        "recommended_queue": "Front Desk",
    }}


def triage_agent_node(state: TriageWorkflowState) -> dict[str, Any]:
    """Phase 1: Single-shot triage agent node.

    Classifies the patient message in one structured LLM call using pre-fetched
    context (patient history + policy from context_prep_node). No tool loop,
    no multi-turn conversation.
    """
    return _triage_agent_single_shot(state)


def _make_triage_agent_node(tools):
    """Closure factory: returns a triage_agent_node bound to a specific tool list.

    Used by the graph builder for the MCP tool-calling fallback path.
    """
    def _node(state: TriageWorkflowState) -> dict[str, Any]:
        return _triage_agent_node_impl_tools(state, tools=tools)
    return _node


def _triage_agent_node_impl_tools(state: TriageWorkflowState, tools=None) -> dict[str, Any]:
    """
    Fallback triage agent using LangChain tool binding (MCP path).

    Retained for when MCP tools must be discovered dynamically. Not used by
    the fast single-shot path.
    """
    model = _build_triage_model(tools)

    messages = list(state.get("messages") or [])

    if not messages or (len(messages) == 1 and isinstance(messages[0], HumanMessage)):
        patient_id = state.get("patient_id", "UNKNOWN")
        msg = state.get("message", "")
        safety = state.get("safety_result") or {}

        # Phase 4: sanitize user input for prompt injection + redact PHI
        from app.phi_redaction import redact_phi
        safe_msg = redact_phi(msg)
        sanitized_msg = _sanitize_user_input(safe_msg)

        context_parts = [f"Patient ID: {patient_id}"]
        if state.get("medical_history"):
            context_parts.append(
                f"Patient history on file: {state['medical_history']}"
            )
        if safety.get("is_potential_emergency"):
            context_parts.append(
                f"SAFETY NOTE: This message was flagged by the safety screen. "
                f"Reason: {safety.get('reason', 'unknown')}. "
                f"Triggered by: {safety.get('triggered_by', 'unknown')}."
            )

        system_msg = SystemMessage(content=TRIAGE_SYSTEM_PROMPT)

        file_uri = state.get("file_uri")
        file_mime = state.get("file_mime_type") or ""
        context_text = f"{chr(10).join(context_parts)}\n\nPatient message:\n{sanitized_msg}"

        if file_uri and file_mime.startswith("image/"):
            human_content = [
                {"type": "text", "text": context_text},
                {"type": "image_url", "image_url": {"url": file_uri}},
                {"type": "text", "text": "The patient attached an image. Describe what you observe and factor it into your triage assessment."},
            ]
            human_msg = HumanMessage(content=human_content)
        elif file_uri and "pdf" in file_mime:
            human_msg = HumanMessage(
                content=f"{context_text}\n\n[Patient attached a PDF file: {state.get('file_name', 'document.pdf')}]"
            )
        else:
            human_msg = HumanMessage(content=context_text)

        messages = [system_msg, human_msg]

    response = model.invoke(messages)

    return {"messages": [response]}


# ---------------------------------------------------------------------------
# Node: Synthesis (Extract TriageResult from conversation)
# ---------------------------------------------------------------------------

def synthesis_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Extract the final TriageResult from the conversation.

    Phase 1: The triage agent now returns a structured TriageResult directly
    (via google.genai response_schema), so synthesis primarily merges safety
    flags and passes through needs_clarification/suggested_question.

    Strategy:
    1. If triage_result is already in state (single-shot path), use it directly.
    2. Otherwise, try to parse JSON from the agent's last message.
    3. If no valid JSON found, make one more LLM call with structured output.
    4. Merge safety flags.
    """
    messages = state.get("messages") or []
    safety = state.get("safety_result") or {}
    original_message = state.get("message", "")

    # Phase 1: single-shot path — triage_result already set by triage_agent_node
    existing = state.get("triage_result") or {}
    if existing.get("intent") and existing.get("intent") != "Unknown":
        triage_result = dict(existing)
    else:
        # Fallback: parse from agent's last message (MCP tool-calling path)
        last_ai_content = _extract_ai_content(messages)
        triage_result = _parse_triage_json(last_ai_content)

        if triage_result.get("intent") == "Unknown":
            triage_result = _structured_extraction(original_message, messages, last_ai_content)

    # Merge safety flags — only override urgency for confirmed emergencies
    # that short-circuited the graph (is_emergency=True).
    if state.get("is_emergency"):
        triage_result["urgency"] = "EMERGENCY"
        triage_result["safety_flagged"] = True
        triage_result["safety_reason"] = safety.get("reason", "")
        triage_result["safety_triggered_by"] = safety.get("triggered_by", "none")

    return {"triage_result": triage_result}


def _extract_ai_content(messages: list) -> str:
    """Extract the last AI message content as a string."""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            raw = msg.content or ""
            if isinstance(raw, list):
                return "\n".join(
                    p.get("text", str(p)) if isinstance(p, dict) else str(p)
                    for p in raw
                )
            return raw
    return ""


def _structured_extraction(original_message: str, messages: list, agent_response: str) -> dict:
    """
    Use Gemini with structured output to extract a TriageResult from the conversation.
    This is the explicit synthesis step when the agent produced natural language.
    """
    api_key = os.environ.get("LLM_GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return _parse_triage_json("")  # fallback

    try:
        from google import genai
        from schemas.schemas import TriageResult

        client = genai.Client(api_key=api_key)

        # Build context from the conversation
        tool_context_parts = []
        for msg in messages:
            # Collect tool results for context
            if hasattr(msg, "type") and getattr(msg, "type", "") == "tool":
                name = getattr(msg, "name", "tool")
                content = msg.content if isinstance(msg.content, str) else str(msg.content)
                tool_context_parts.append(f"[{name}]: {content[:500]}")

        tool_context = "\n".join(tool_context_parts) if tool_context_parts else "No tools were called."

        prompt = f"""Based on the following patient message and gathered context, produce a triage assessment.

Patient message:
{original_message}

Agent analysis and tool results:
{agent_response[:2000]}

Tool context:
{tool_context[:2000]}

Classify this message with intent, confidence, urgency, summary, checklist, and recommended_queue."""

        response = client.models.generate_content(
            model=_LLM_MODEL,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "response_schema": TriageResult,
            },
        )
        if response.parsed:
            return response.parsed.model_dump()
    except Exception:
        pass

    return _parse_triage_json(agent_response)


# ---------------------------------------------------------------------------
# Node: Draft Reply (generates a policy-grounded reply for staff review)
# ---------------------------------------------------------------------------

def draft_reply_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Generate a policy-grounded draft reply for the patient message.
    Uses the policy agent's RAG to retrieve relevant policies and draft a reply.
    """
    message = state.get("message", "")
    triage_result = state.get("triage_result") or {}

    # Phase 4: redact PHI before sending to external LLM for draft generation
    from app.phi_redaction import redact_phi
    safe_message = redact_phi(message)

    policy_sources: list[dict] = []
    try:
        from agents.policy_agent import search_policy, generate_draft_reply
        query = f"{safe_message}\n{triage_result.get('summary', '')}".strip()
        policy_chunks = search_policy(query, top_k=3)
        # RAG v2 (Sprint 11): citation metadata for the staff UI
        # ("Grounded in: doc2_medication_refill_policy.md § 3.4 Early Refills").
        policy_sources = [
            {"source": c["source"], "section": c["section"], "category": c["category"]}
            for c in policy_chunks
        ]
        draft = generate_draft_reply(safe_message, triage_result, policy_chunks)
    except Exception:
        draft = f"Thank you for contacting us regarding: {triage_result.get('summary', 'your concern')}. A staff member will review your message shortly."

    return {"draft_reply": draft, "policy_sources": policy_sources}


# ---------------------------------------------------------------------------
# Node: Communication (sends the final email — interrupted for HITL review)
# ---------------------------------------------------------------------------

def communication_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Send the finalized draft reply to the patient via email.
    This node is interrupted (paused) for NORMAL/HIGH/EMERGENCY urgency
    so staff can review and edit the draft before it is sent.
    For LOW urgency, this node runs automatically.
    """
    from mcp_tools.tools.communication import send_resolution_email

    patient_email = state.get("patient_email", "")
    draft_reply = state.get("draft_reply", "")
    triage_result = state.get("triage_result") or {}

    urgency = triage_result.get("urgency", "NORMAL")
    subject = f"[TriageAI] Re: {triage_result.get('summary', 'Your message')}"

    if patient_email and draft_reply:
        send_resolution_email(patient_email, subject, draft_reply)

    return {
        "staff_approved": True,
        "hitl_status": "approved",
    }


# ---------------------------------------------------------------------------
# Node: Checklist Gate (Sprint 5 — conversational interrupt for missing info)
# ---------------------------------------------------------------------------

def checklist_gate_node(state: TriageWorkflowState) -> dict[str, Any]:
    """
    Phase 1: Non-blocking checklist gate.

    No longer interrupts the patient. Instead, reads `needs_clarification` and
    `suggested_question` from the triage result (set by the single-shot agent)
    and surfaces them to the staff UI. The graph always proceeds to synthesis.
    """
    if state.get("is_complete"):
        return {}

    triage_result = state.get("triage_result") or {}
    needs_clarification = triage_result.get("needs_clarification", False)
    suggested_question = triage_result.get("suggested_question", "")

    if needs_clarification and suggested_question:
        return {
            "is_complete": False,
            "pending_clarification": suggested_question,
        }

    return {"is_complete": True}


def _parse_triage_json(text: str) -> dict:
    """
    Extract a JSON object from the LLM's response text.
    Looks for ```json ... ``` blocks first, then tries raw JSON parsing.
    """
    import re

    # Try to extract from ```json ... ``` block
    match = re.search(r"```json\s*\n?(.*?)\n?\s*```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # Try to find any JSON object in the text
    match = re.search(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass

    # Fallback: return what we can from the text
    return {
        "intent": "Unknown",
        "confidence": 0.5,
        "urgency": "NORMAL",
        "summary": text[:200] if text else "Unable to parse triage result.",
        "checklist": [],
        "recommended_queue": "Front Desk",
    }
