"""
LangGraph workflow: Single-Shot Classification with Write-Only HITL for TriageAI.

Graph flow (Phase 1 + 2):
  START → safety_node → context_prep_node → triage_agent_node → synthesis_node
                                          → draft_reply_node
                                          → [LOW? → auto_communicate → END
                                             | → communication_node (INTERRUPTED) → END]

Phase 1 changes:
  - Removed multi-turn checklist loop (checklist_gate_node no longer interrupts patient)
  - Added context_prep_node: pre-fetches patient history + policy in one node
    (parallel fan-out replacement, sequential within one node)
  - triage_agent_node now does a single structured LLM call (google.genai response_schema)
  - No tool_node in the fast path

Phase 2 changes:
  - HITL only for WRITE operations: communication_node (send email) is interrupted
    for NORMAL/HIGH/EMERGENCY. LOW urgency auto-communicates without staff review.
  - Reads (classification, draft generation, history fetch) auto-complete with no HITL.
  - interrupt_before scoped to communication_node only.

Persistence:
  PostgresSaver (DATABASE_URL) → SqliteSaver (local dev) → MemorySaver (last resort).
  HITL thread_ids survive restarts via durable checkpointer.

Resume:
  Staff edits the draft_reply via update_state, then resumes with invoke(None, config).
"""
import asyncio
import json
import os
import uuid
from typing import Any

import nest_asyncio
try:
    nest_asyncio.apply()
except ValueError as e:
    if "uvloop" in str(e) or "patch" in str(e).lower():
        pass  # Under Streamlit/uvloop, skip — sync graph path still works
    else:
        raise

from langchain_core.messages import AIMessage, HumanMessage

from graph.state import TriageWorkflowState
from langgraph.types import Command

from graph.nodes import (
    safety_node,
    context_prep_node,
    triage_agent_node,
    synthesis_node,
    draft_reply_node,
    communication_node,
    checklist_gate_node,
    LOCAL_TOOLS,
    TRIAGE_TOOLS,
)


# ---------------------------------------------------------------------------
# Routing functions
# ---------------------------------------------------------------------------

def _route_after_safety(state: TriageWorkflowState) -> str:
    """Gatekeeper: if emergency detected, short-circuit to synthesis (which tags it).
    Otherwise proceed to context prep + triage agent."""
    if state.get("is_emergency"):
        return "synthesis"
    return "context_prep"


def _route_after_draft(state: TriageWorkflowState) -> str:
    """Phase 2: Route based on urgency after draft reply is generated.
    - LOW → auto_communicate (no staff review needed, fully automated write).
    - NORMAL/HIGH/EMERGENCY → communication_node (interrupted for HITL write approval)."""
    urgency = (state.get("triage_result") or {}).get("urgency", "NORMAL").upper()
    if urgency == "LOW":
        return "auto_communicate"
    return "communication_node"


# ---------------------------------------------------------------------------
# Auto-communicate node (LOW urgency — no interrupt, write auto-approved)
# ---------------------------------------------------------------------------

def _auto_communicate_node(state: TriageWorkflowState) -> dict[str, Any]:
    """Send draft reply automatically for LOW urgency. No staff review needed."""
    from mcp_tools.tools.communication import send_resolution_email

    patient_email = state.get("patient_email", "")
    draft = state.get("draft_reply", "")
    triage_result = state.get("triage_result") or {}

    subject = f"[TriageAI] Re: {triage_result.get('summary', 'Your message')}"
    if patient_email and draft:
        send_resolution_email(patient_email, subject, draft)

    return {
        "staff_approved": True,
        "hitl_status": "auto_completed",
    }


# ---------------------------------------------------------------------------
# Build the graph with persistence and HITL interrupts
# ---------------------------------------------------------------------------

_compiled: Any = None
_checkpointer: Any = None

# Module-level MCP singletons (populated by _init_mcp_tools).
_mcp_client: Any = None
_mcp_tools: list | None = None

MCP_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "mcp_config.json",
)


def _remote_mcp_config() -> dict | None:
    """Build a MultiServerMCPClient config for a networked MCP server, if configured."""
    from config import get_settings

    settings = get_settings()
    url = (settings.mcp_server_url or "").strip()
    if not url:
        return None
    if not url.rstrip("/").endswith("/mcp"):
        url = url.rstrip("/") + "/mcp"
    server_cfg: dict[str, Any] = {"transport": "streamable_http", "url": url}
    if settings.mcp_auth_token:
        server_cfg["headers"] = {"Authorization": f"Bearer {settings.mcp_auth_token}"}
    return {"triageai-tools": server_cfg}


async def _init_mcp_tools() -> list:
    """Discover MCP tools via MultiServerMCPClient."""
    global _mcp_client, _mcp_tools
    if _mcp_tools is not None:
        return _mcp_tools

    from langchain_mcp_adapters.client import MultiServerMCPClient

    remote = _remote_mcp_config()
    if remote is not None:
        _mcp_client = MultiServerMCPClient(remote)
        _mcp_tools = await _mcp_client.get_tools()
        return _mcp_tools

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    with open(MCP_CONFIG_PATH) as f:
        config = json.load(f)

    for server_cfg in config.values():
        cwd = server_cfg.get("cwd")
        if cwd and not os.path.isabs(cwd):
            server_cfg["cwd"] = os.path.normpath(os.path.join(project_root, cwd))

        args = server_cfg.get("args", [])
        for i, arg in enumerate(args):
            if arg == "--data-dir" and i + 1 < len(args):
                data_dir = args[i + 1]
                if not os.path.isabs(data_dir):
                    args[i + 1] = os.path.normpath(os.path.join(project_root, data_dir))

    _mcp_client = MultiServerMCPClient(config)
    _mcp_tools = await _mcp_client.get_tools()
    return _mcp_tools


# ---------------------------------------------------------------------------
# Sync bridge for async-only MCP tools (fallback path only)
# ---------------------------------------------------------------------------

_bg_loop: Any = None


def _get_bg_loop():
    global _bg_loop
    if _bg_loop is None:
        import threading
        _bg_loop = asyncio.new_event_loop()
        threading.Thread(target=_bg_loop.run_forever, daemon=True).start()
    return _bg_loop


def _run_coro_sync(coro):
    return asyncio.run_coroutine_threadsafe(coro, _get_bg_loop()).result()


def _make_sync_mcp_tool(async_tool):
    from langchain_core.tools import StructuredTool

    def _sync_call(**kwargs):
        return _run_coro_sync(async_tool.ainvoke(kwargs))

    return StructuredTool(
        name=async_tool.name,
        description=async_tool.description,
        args_schema=async_tool.args_schema,
        func=_sync_call,
        coroutine=async_tool.coroutine,
    )


_CHECKPOINT_DB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "checkpoints.db",
)


def _compile_graph(all_tools, triage_node_fn):
    """Shared graph compilation logic."""
    global _checkpointer
    from langgraph.graph import StateGraph, END
    from langgraph.prebuilt import ToolNode

    graph = StateGraph(TriageWorkflowState)

    # --- Add nodes ---
    graph.add_node("safety", safety_node)
    graph.add_node("context_prep", context_prep_node)
    graph.add_node("triage_agent", triage_node_fn)
    graph.add_node("tool_node", ToolNode(all_tools))
    graph.add_node("checklist_gate", checklist_gate_node)
    graph.add_node("synthesis", synthesis_node)
    graph.add_node("draft_reply", draft_reply_node)
    graph.add_node("communication_node", communication_node)
    graph.add_node("auto_communicate", _auto_communicate_node)

    # --- Set entry point ---
    graph.set_entry_point("safety")

    # --- Conditional edges ---
    graph.add_conditional_edges(
        "safety",
        _route_after_safety,
        {"synthesis": "synthesis", "context_prep": "context_prep"},
    )
    graph.add_edge("context_prep", "triage_agent")
    graph.add_conditional_edges(
        "triage_agent",
        _should_continue,
        {"tool_node": "tool_node", "synthesis": "synthesis"},
    )
    graph.add_edge("tool_node", "triage_agent")
    graph.add_edge("synthesis", "draft_reply")
    graph.add_conditional_edges(
        "draft_reply",
        _route_after_draft,
        {"auto_communicate": "auto_communicate", "communication_node": "communication_node"},
    )
    graph.add_edge("auto_communicate", END)
    graph.add_edge("communication_node", END)

    # --- Compile with persistence and HITL interrupt ---
    # Phase 2: interrupt_before only for communication_node (write operations).
    # Reads (classification, draft, history) auto-complete with no HITL.
    from config import get_settings
    _database_url = get_settings().database_url
    if _database_url:
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
            _checkpointer = PostgresSaver.from_conn_string(_database_url)
            _checkpointer.setup()
        except Exception as _pg_err:
            import warnings
            warnings.warn(
                f"PostgresSaver failed ({_pg_err}). Falling back to SqliteSaver.",
                stacklevel=2,
            )
            _database_url = ""

    if not _database_url:
        try:
            import sqlite3
            from langgraph.checkpoint.sqlite import SqliteSaver
            conn = sqlite3.connect(_CHECKPOINT_DB, check_same_thread=False)
            _checkpointer = SqliteSaver(conn)
            _checkpointer.setup()
        except Exception as _sqlite_err:
            from langgraph.checkpoint.memory import MemorySaver
            import warnings
            warnings.warn(
                f"SqliteSaver unavailable ({type(_sqlite_err).__name__}: {_sqlite_err}) "
                "— falling back to MemorySaver (state lost on restart). "
                "Set DATABASE_URL for persistent HITL.",
                stacklevel=2,
            )
            _checkpointer = MemorySaver()
    return graph.compile(
        checkpointer=_checkpointer,
        interrupt_before=["communication_node"],
    )


def _should_continue(state: TriageWorkflowState) -> str:
    """After the triage agent responds, check if it wants to call tools or is done.
    - If the last message has tool_calls → route to tool_node.
    - Otherwise → route to synthesis_node."""
    messages = state.get("messages") or []
    if not messages:
        return "synthesis"

    last_message = messages[-1]
    if isinstance(last_message, AIMessage) and getattr(last_message, "tool_calls", None):
        return "tool_node"

    return "synthesis"


async def build_graph_async():
    """Build graph with MCP-discovered tools merged with LOCAL_TOOLS."""
    mcp_tools = [_make_sync_mcp_tool(t) for t in await _init_mcp_tools()]
    mcp_tool_names = {t.name for t in mcp_tools}
    local_tools = [t for t in LOCAL_TOOLS if t.name not in mcp_tool_names]
    all_tools = local_tools + list(mcp_tools)
    tool_names = [t.name for t in all_tools]
    print(f"[TriageAI] MCP path active — tools: {tool_names}")
    triage_node = _make_triage_agent_node(all_tools)
    return _compile_graph(all_tools, triage_node)


def _build_graph_local_only():
    """Build graph using only local TRIAGE_TOOLS (MCP unavailable fallback)."""
    print(f"[TriageAI] Local-only path active — tools: {[t.name for t in TRIAGE_TOOLS]}")
    return _compile_graph(TRIAGE_TOOLS, triage_agent_node)


def build_graph():
    """Build and compile the agentic graph."""
    import warnings
    from config import get_settings

    if get_settings().mcp_server_url or os.path.exists(MCP_CONFIG_PATH):
        try:
            return asyncio.run(build_graph_async())
        except Exception as e:
            warnings.warn(
                f"MCP tool discovery failed ({type(e).__name__}: {e}). "
                "Falling back to local-only single-shot path.",
                stacklevel=2,
            )
    else:
        warnings.warn(
            f"MCP config not found at {MCP_CONFIG_PATH} and MCP_SERVER_URL unset. "
            "Using local-only single-shot path.",
            stacklevel=2,
        )

    return _build_graph_local_only()


# ---------------------------------------------------------------------------
# Fallback (no LangGraph / import error)
# ---------------------------------------------------------------------------

def _run_fallback(patient_message: str, patient_id: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """No LangGraph: run safety then triage directly (Sprint 1 behavior)."""
    from agents.safety_agent import screen_for_emergency
    from agents.triage_agent import test_triage

    msg = (patient_message or "").strip()
    safety_result = screen_for_emergency(msg)
    safety_dict = safety_result.model_dump()

    try:
        triage = test_triage(msg)
        triage_dict = triage.model_dump() if triage else {}
    except Exception:
        triage_dict = {}

    if safety_result.is_potential_emergency:
        triage_dict["urgency"] = "EMERGENCY"
        triage_dict["safety_flagged"] = True
        triage_dict["safety_reason"] = safety_result.reason
        triage_dict["safety_triggered_by"] = safety_result.triggered_by

    return safety_dict, triage_dict


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def _get_compiled():
    """Lazy-build and cache the compiled graph."""
    global _compiled
    if _compiled is None:
        try:
            from telemetry import init_telemetry
            init_telemetry()
        except Exception:
            pass
        _compiled = build_graph()
    return _compiled


# ---------------------------------------------------------------------------
# Online evals: tracing + staff-feedback capture
# ---------------------------------------------------------------------------

def _tracing_enabled() -> bool:
    from config import get_settings
    return get_settings().tracing_enabled


def _log_staff_feedback(
    run_id: str,
    original_draft: str,
    edited_draft: str | None,
    thread_id: str = "",
) -> None:
    """Record staff-review feedback (Pillar 2, online evals)."""
    import difflib

    approved = edited_draft is None
    if approved:
        edit_ratio = 0.0
    else:
        sim = difflib.SequenceMatcher(None, original_draft or "", edited_draft or "").ratio()
        edit_ratio = round(1.0 - sim, 4)

    try:
        from telemetry import log_staff_feedback
        log_staff_feedback(approved, edit_ratio, thread_id=thread_id)
    except Exception:
        pass

    if not run_id or not _tracing_enabled():
        return
    try:
        from langsmith import Client
        client = Client()
        client.create_feedback(
            run_id,
            key="staff_approved",
            score=1.0 if approved else 0.0,
            comment="approved verbatim" if approved else "edited before sending",
        )
        client.create_feedback(
            run_id,
            key="draft_edit_ratio",
            score=edit_ratio,
            comment=f"staff edit distance (0=verbatim, 1=rewritten): {edit_ratio}",
        )
    except Exception as e:
        import warnings
        warnings.warn(f"LangSmith staff feedback not logged: {e}")


def run_triage_workflow(
    patient_message: str,
    patient_id: str = "",
    patient_email: str = "",
    thread_id: str = "",
    medical_history: str = "",
    file_uri: str = "",
    file_mime_type: str = "",
    file_name: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Run the full agentic workflow with persistence and HITL support.

    Phase 1 + 2: Single-shot classification + write-only HITL.

    Returns (safety_result dict, triage_result dict).

    The triage_result will include:
      - thread_id: for resuming interrupted workflows
      - hitl_status: "pending_review" (write interrupted), "auto_completed" (LOW/read), or "approved"
      - needs_clarification: True if critical info missing (Phase 1)
      - suggested_question: Agent-suggested follow-up (Phase 1)

    For NORMAL/HIGH/EMERGENCY urgency, the workflow pauses before communication_node
    for staff HITL approval of the write (email send). LOW urgency auto-completes.
    """
    msg = (patient_message or "").strip()

    try:
        app = _get_compiled()
    except ImportError:
        return _run_fallback(msg, patient_id)

    if not thread_id:
        thread_id = str(uuid.uuid4())

    config = {"configurable": {"thread_id": thread_id}}

    initial: TriageWorkflowState = {
        "message": msg,
        "patient_id": patient_id or "",
        "patient_email": patient_email or "",
        "messages": [HumanMessage(content=msg)],
        "is_emergency": False,
        "staff_approved": False,
        "needs_clarification": False,
        "suggested_question": None,
        "pending_write": None,
    }
    if medical_history:
        initial["medical_history"] = medical_history
    if file_uri:
        initial["file_uri"] = file_uri
        initial["file_mime_type"] = file_mime_type or None
        initial["file_name"] = file_name or None

    try:
        from telemetry import workflow_span
    except Exception:
        from contextlib import nullcontext as workflow_span

    ls_run_id = ""
    try:
        with workflow_span("triage_workflow", {"thread_id": thread_id}):
            if _tracing_enabled():
                from langchain_core.tracers.context import collect_runs

                with collect_runs() as cb:
                    final = app.invoke(initial, config)
                if cb.traced_runs:
                    ls_run_id = str(cb.traced_runs[0].id)
            else:
                final = app.invoke(initial, config)
    except Exception:
        return _run_fallback(msg, patient_id)

    safety_result = final.get("safety_result") or {}
    triage_result = final.get("triage_result") or {}

    triage_result["thread_id"] = thread_id
    if ls_run_id:
        triage_result["ls_run_id"] = ls_run_id

    # Surface Supabase availability so the UI can show a fallback banner
    # when the database is inactive/cold-starting.
    supabase_available = final.get("supabase_available", True)
    triage_result["supabase_available"] = supabase_available

    hitl_status = final.get("hitl_status")
    if hitl_status:
        triage_result["hitl_status"] = hitl_status
    else:
        # Workflow was interrupted before communication_node (write HITL)
        triage_result["hitl_status"] = "pending_review"
        triage_result["draft_reply"] = final.get("draft_reply", "")

    return safety_result, triage_result


def get_workflow_state(thread_id: str) -> dict[str, Any] | None:
    """Retrieve the current state of a workflow by thread_id."""
    try:
        app = _get_compiled()
        config = {"configurable": {"thread_id": thread_id}}
        state = app.get_state(config)
        if state and state.values:
            return dict(state.values)
        return None
    except Exception:
        return None


def stream_triage_workflow(
    patient_message: str,
    patient_id: str = "",
    patient_email: str = "",
    thread_id: str = "",
    file_uri: str = "",
    file_mime_type: str = "",
    file_name: str = "",
):
    """Prepare a streaming triage workflow (kept for backward compatibility)."""
    app = _get_compiled()
    msg = (patient_message or "").strip()

    if not thread_id:
        thread_id = str(uuid.uuid4())

    config = {"configurable": {"thread_id": thread_id}}

    initial: TriageWorkflowState = {
        "message": msg,
        "patient_id": patient_id or "",
        "patient_email": patient_email or "",
        "messages": [HumanMessage(content=msg)],
        "is_emergency": False,
        "staff_approved": False,
        "needs_clarification": False,
        "suggested_question": None,
        "file_uri": file_uri or None,
        "file_mime_type": file_mime_type or None,
        "file_name": file_name or None,
    }

    return app, initial, config, thread_id


def resume_chat(thread_id: str, patient_answer: str):
    """Prepare a streaming resume after a checklist interrupt (backward compat)."""
    app = _get_compiled()
    config = {"configurable": {"thread_id": thread_id}}
    return app, Command(resume=patient_answer), config


def resume_workflow(
    thread_id: str,
    edited_draft: str | None = None,
    ls_run_id: str = "",
    user_id: str = "",
    patient_id: str = "",
    message_id: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resume an interrupted workflow after staff review.

    Phase 2: Only write operations (communication_node) are interrupted.
    Staff approves/edits the draft before the email is sent.

    Phase 3 (audit): logs the staff decision (who, when, action, diff) to
    the append-only staff_audit_logs table.
    """
    app = _get_compiled()
    config = {"configurable": {"thread_id": thread_id}}

    original_draft = ""
    try:
        snap = app.get_state(config)
        original_draft = (snap.values.get("draft_reply") or "") if snap and snap.values else ""
    except Exception:
        original_draft = ""

    if edited_draft is not None:
        app.update_state(config, {"draft_reply": edited_draft})

    _log_staff_feedback(ls_run_id, original_draft, edited_draft, thread_id=thread_id)

    # Phase 3: audit log — capture the staff HITL write decision.
    # action = 'edit_send' if staff changed the draft, else 'approve_send'
    action = "edit_send" if (edited_draft is not None and edited_draft != original_draft) else "approve_send"
    try:
        from app.audit import log_audit_event
        urgency = ""
        edit_ratio = 0.0
        if snap and snap.values:
            triage_state = snap.values.get("triage_result") or {}
            urgency = triage_state.get("urgency", "")
        if edited_draft is not None:
            import difflib
            sim = difflib.SequenceMatcher(None, original_draft or "", edited_draft or "").ratio()
            edit_ratio = round(1.0 - sim, 4)
        log_audit_event(
            thread_id=thread_id,
            action=action,
            user_id=user_id,
            patient_id=patient_id,
            message_id=message_id,
            urgency=urgency,
            original_draft=original_draft,
            edited_draft=edited_draft or original_draft,
            edit_ratio=edit_ratio,
        )
    except Exception:
        pass  # audit must never break the send path

    final = app.invoke(None, config)

    safety_result = final.get("safety_result") or {}
    triage_result = final.get("triage_result") or {}
    triage_result["thread_id"] = thread_id
    triage_result["hitl_status"] = final.get("hitl_status", "approved")

    return safety_result, triage_result
