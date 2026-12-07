"""
TriageAI Streamlit app: login/register, patient portal, staff view, and write-only HITL approvals.
Messages are tied to patient identity (patient_id, full_name) for personalization and staff identification.
Phase 1 + 2: Single-shot classification — patient sends one message, gets instant result.
HITL only for WRITE operations (send email, route ER, dismiss). Reads auto-complete.
"""
import base64
import os
import sys

# Ensure the project root is on sys.path so all package imports resolve correctly.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nest_asyncio
try:
    nest_asyncio.apply()
except ValueError as e:
    if "uvloop" in str(e) or "patch" in str(e).lower():
        pass  # Streamlit uses uvloop; nest_asyncio can't patch it — app runs without nested async
    else:
        raise

import streamlit as st
from dotenv import load_dotenv

from app.auth import register, login, get_current_user, is_supabase_configured, _demo_users
from graph.state import get_patient_context, set_patient_context, clear_patient_context
from app.messages_store import (
    save_message,
    get_all_messages_for_staff,
    get_messages_for_patient,
    update_message_triage_result,
    get_user_message_count_today,
)
from app.audit import log_audit_event
from mcp_tools.tools.communication import send_resolution_email

load_dotenv()

# Optional: workflow (lazy import so app starts without langgraph/chromadb)
def _run_workflow(msg: str, patient_id: str = "", patient_email: str = ""):
    try:
        from graph.workflow import run_triage_workflow
        return run_triage_workflow(msg, patient_id=patient_id, patient_email=patient_email)
    except ImportError:
        from agents.safety_agent import screen_for_emergency
        from agents.triage_agent import test_triage
        safety_result = screen_for_emergency(msg)
        safety_dict = safety_result.model_dump()
        triage = test_triage(msg)
        triage_result = triage.model_dump() if triage else {}
        if safety_result.is_potential_emergency:
            triage_result["urgency"] = "EMERGENCY"
            triage_result["safety_flagged"] = True
            triage_result["safety_reason"] = safety_result.reason
            triage_result["safety_triggered_by"] = safety_result.triggered_by
        return safety_dict, triage_result


def _policy_available():
    try:
        from agents.policy_agent import get_relevant_policy, generate_draft_reply, generate_next_steps
        return get_relevant_policy, generate_draft_reply, generate_next_steps
    except ImportError:
        return None

# Page config
st.set_page_config(page_title="TriageAI Patient Portal", page_icon="🏥", layout="wide")

# Initialize session state
if "patient" not in st.session_state:
    st.session_state.patient = None
if "user_id" not in st.session_state:
    st.session_state.user_id = None
if "selected_message_id" not in st.session_state:
    st.session_state.selected_message_id = None
# Phase 1: single-shot — no more streaming chat state or pending interrupts
if "uploaded_file_data" not in st.session_state:
    st.session_state.uploaded_file_data = None


def _render_hipaa_disclaimer():
    """HIPAA-aligned privacy disclaimer for the public demo.

    Important: This is a capstone/demo project, not a production healthcare
    system. It is NOT actually HIPAA-certified (no BAA with Google or AWS).
    The disclaimer below communicates the privacy posture honestly while
    giving the UI the look of a real hospital agentic system.
    """
    with st.expander("🔒 Privacy & AI Use Disclaimer (read before sending)", expanded=False):
        st.markdown(
            """
            **TriageAI — Clinical Triage Demonstration (RIT Capstone)**

            - **AI use:** This system uses an AI model (Gemini) to read and triage patient-portal messages.
              A human staff member reviews and approves every message before a reply is sent.
            - **Privacy posture:** Designed with HIPAA-aligned privacy principles for demonstration
              purposes (access controls, audit logging, minimal data retention). This is a capstone
              project — **not a certified HIPAA-compliant system**. Do not enter real Protected Health
              Information (PHI) or data you would not want processed by a language model.
            - **Not for emergencies:** If you are experiencing a life-threatening emergency,
              **call 911 or go to the nearest ER immediately.** This system is not a substitute for
              emergency medical care.
            - **Demo data:** All messages are stored for demonstration purposes only.
            - **Demo accounts (no OTP needed):**
              - **Patient:** `demo@triageai.local` / `demo123` — submit messages, see triage results
              - **Staff:** `staff@triageai.local` / `staff123` — review & approve pending messages
              Try both to see the full patient → staff → approval flow.
              Demo accounts share a 150-message daily pool (UTC midnight reset).
            """
        )


def render_login_register():
    """Show login and register forms."""
    st.title("🏥 TriageAI Patient Portal")
    _render_hipaa_disclaimer()
    if not is_supabase_configured():
        st.info("Running in **demo mode** (no Supabase). Data is in-memory only.")
    else:
        if st.button("Restore my session", key="restore_session"):
            user = get_current_user()
            if user:
                set_patient_context(
                    st.session_state,
                    user_id=user["user_id"],
                    patient_id=user["patient_id"],
                    full_name=user["full_name"],
                    email=user["email"],
                )
                st.session_state.user_id = user["user_id"]
                st.rerun()
            else:
                st.caption("No existing session found. Log in or register below.")
    tab1, tab2 = st.tabs(["Log in", "Register"])
    with tab1:
        with st.form("login_form"):
            st.subheader("Log in")
            email = st.text_input("Email", key="login_email")
            password = st.text_input("Password", type="password", key="login_password")
            if st.form_submit_button("Log in"):
                if not email or not password:
                    st.error("Please enter email and password.")
                else:
                    err, user_info = login(email, password)
                    if err:
                        st.error(err)
                    else:
                        set_patient_context(
                            st.session_state,
                            user_id=user_info["user_id"],
                            patient_id=user_info["patient_id"],
                            full_name=user_info["full_name"],
                            email=user_info["email"],
                        )
                        st.session_state.user_id = user_info["user_id"]
                        st.rerun()

    # Quick demo login buttons (no typing needed)
    st.caption("**Quick demo login:**")
    col_demo, col_staff = st.columns(2)
    with col_demo:
        if st.button("👤 Login as Patient", key="quick_login_patient", use_container_width=True):
            err, user_info = login("demo@triageai.local", "demo123")
            if not err:
                set_patient_context(
                    st.session_state,
                    user_id=user_info["user_id"],
                    patient_id=user_info["patient_id"],
                    full_name=user_info["full_name"],
                    email=user_info["email"],
                )
                st.session_state.user_id = user_info["user_id"]
                st.rerun()
            else:
                st.error(err)
    with col_staff:
        if st.button("🏥 Login as Staff", key="quick_login_staff", use_container_width=True):
            err, user_info = login("staff@triageai.local", "staff123")
            if not err:
                set_patient_context(
                    st.session_state,
                    user_id=user_info["user_id"],
                    patient_id=user_info["patient_id"],
                    full_name=user_info["full_name"],
                    email=user_info["email"],
                )
                st.session_state.user_id = user_info["user_id"]
                st.rerun()
            else:
                st.error(err)

    with tab2:
        with st.form("register_form"):
            st.subheader("Create an account")
            full_name = st.text_input("Full name", key="reg_name", placeholder="Jane Doe")
            email = st.text_input("Email", key="reg_email", placeholder="jane@example.com")
            password = st.text_input("Password", type="password", key="reg_password")
            if st.form_submit_button("Register"):
                if not full_name or not email or not password:
                    st.error("Please fill in full name, email, and password.")
                else:
                    err, _ = register(email, password, full_name)
                    if err:
                        st.error(err)
                    else:
                        st.success("Account created. Please log in.")
                        st.info("If using Supabase with email confirmation, check your inbox first.")


def _process_uploaded_file(uploaded_file):
    """Encode an uploaded file as a base64 data URI."""
    raw = uploaded_file.read()
    b64 = base64.b64encode(raw).decode("utf-8")
    mime = uploaded_file.type or "application/octet-stream"
    return {
        "uri": f"data:{mime};base64,{b64}",
        "mime": mime,
        "name": uploaded_file.name,
    }


def render_patient_portal():
    """Phase 1: Single-shot patient portal.

    Patient sends ONE message and gets an instant triage result.
    No streaming interrupts, no multi-turn conversation.
    """
    patient = get_patient_context(st.session_state)
    if not patient:
        return

    # --- Demo project banner ---
    st.info(
        "🏥 **TriageAI — Public Demo (RIT Capstone)**\n\n"
        "This is a live demo of an agentic clinical-triage system. "
        "To keep it free and available for everyone, each account is limited to "
        "**3 triage messages per day** (UTC midnight reset). "
        "After that, you'll see a cooldown timer until the next day.\n\n"
        "Why the limit? This project runs on the developer's personal AWS + Gemini "
        "API budget. Rate keeping ensures one user can't exhaust the daily quota."
    )
    st.caption(
        "🔒 AI triages messages; human staff approve every reply. "
        "Demo project — not HIPAA-certified. Do not enter real PHI. "
        "Emergency? Call 911."
    )

    # --- Sidebar: file upload (gated — off by default in fast mode) ---
    with st.sidebar:
        st.markdown("#### Attach a file (optional)")
        st.caption("File attachments are disabled in fast single-shot mode.")
        uploaded = st.file_uploader(
            "Upload an image or PDF",
            type=["jpg", "jpeg", "png", "pdf"],
            key="patient_file_upload",
            disabled=True,
        )

    # --- Message input (single shot) ---
    st.markdown("### Send a message")
    user_input = st.text_area(
        "Describe your concern or ask a question...",
        height=100,
        key="patient_message_input",
        placeholder="e.g., I need a refill for my Lisinopril prescription",
    )

    col_send, col_clear = st.columns([1, 1])
    with col_send:
        send_clicked = st.button("Send & Triage", type="primary", key="patient_send")
    with col_clear:
        if st.button("Clear", key="patient_clear"):
            st.session_state.patient_message_input = ""
            st.rerun()

    if send_clicked and user_input.strip():
        # Phase 3: Daily rate limit — 3 messages per user per day (UTC).
        # Demo accounts (demo@triageai.local, staff@triageai.local) have no
        # rate limit so walkthrough video viewers don't hit a dead end.
        # Real users who register their own accounts get the 3/day cap.
        demo_user = _demo_users.get(patient.email, {})
        is_demo_unlimited = demo_user.get("unlimited_messages", False)

        if not is_demo_unlimited:
            msg_count_today = get_user_message_count_today(patient.user_id)
            DAILY_LIMIT = 3

            if msg_count_today >= DAILY_LIMIT:
                # Compute cooldown until next UTC midnight.
                from datetime import datetime, timezone, timedelta

                now = datetime.now(timezone.utc)
                tomorrow = (now + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                seconds_left = int((tomorrow - now).total_seconds())
                hours = seconds_left // 3600
                minutes = (seconds_left % 3600) // 60
                secs = seconds_left % 60

                st.error(
                    "🚫 **Daily limit reached — 3 messages per day.** "
                    "This is a public demo project, so we cap usage to keep it "
                    "available for everyone at no cost."
                )
                st.info(
                    f"⏳ Cooldown resets in **{hours:02d}:{minutes:02d}:{secs:02d}** "
                    "(UTC midnight). You can also try the demo account below."
                )
                st.markdown(
                    "**Demo credentials (no OTP needed):**\n"
                    "• Patient: `demo@triageai.local` / `demo123` — submit messages\n"
                    "• Staff: `staff@triageai.local` / `staff123` — review & approve\n"
                    "Demo accounts have no rate limit."
                )
                st.stop()

        # Run single-shot workflow
        try:
            file_data = st.session_state.uploaded_file_data or {}
            safety_result, triage_result = _run_workflow(
                msg=user_input.strip(),
                patient_id=patient.patient_id,
                patient_email=patient.email,
            )

            # Save to message store
            save_message(
                user_id=patient.user_id,
                patient_id=patient.patient_id,
                full_name=patient.full_name,
                email=patient.email,
                content=user_input.strip(),
                triage_result=triage_result,
            )

            # Display results
            urgency = triage_result.get("urgency", "N/A")
            intent = triage_result.get("intent", "—")
            summary = triage_result.get("summary", "—")
            confidence = triage_result.get("confidence", 0)
            queue = triage_result.get("recommended_queue", "—")
            needs_clarification = triage_result.get("needs_clarification", False)
            suggested_question = triage_result.get("suggested_question", "")
            safety_flagged = triage_result.get("safety_flagged", False)
            hitl_status = triage_result.get("hitl_status", "")

            # Supabase availability notice
            supabase_available = triage_result.get("supabase_available", True)
            if not supabase_available:
                st.warning(
                    "⚠️ **Database temporarily unavailable.** "
                    "Patient history and message persistence may be limited "
                    "until the database wakes up. Triage still works using "
                    "the message you provided."
                )

            # Safety warning
            if safety_result.get("is_potential_emergency") or safety_flagged:
                st.error(
                    "🚨 **Potential emergency detected.** "
                    "Staff will prioritize this. If this is life-threatening, "
                    "call 911 or go to the nearest ER."
                )
                if safety_result.get("reason"):
                    st.caption(f"Reason: {safety_result['reason']}")

            # Triage result card
            with st.container(border=True):
                st.markdown("#### 📋 Triage Result")
                col1, col2, col3 = st.columns(3)
                with col1:
                    st.metric("Urgency", urgency)
                with col2:
                    st.metric("Intent", intent)
                with col3:
                    st.metric("Confidence", f"{confidence:.0%}" if confidence else "—")

                st.markdown(f"**Summary:** {summary}")
                st.markdown(f"**Recommended queue:** {queue}")

                if needs_clarification and suggested_question:
                    st.warning(
                        f"⚠️ **Clarification needed:** {suggested_question}"
                    )

                if hitl_status == "pending_review":
                    st.info(
                        "⏸ **Pending staff approval** — this message requires "
                        "staff review before a reply is sent. "
                        "Go to the **Staff Dashboard** tab to approve or edit."
                    )
                elif hitl_status == "auto_completed":
                    st.success("✅ **Auto-completed** — reply sent automatically.")

            # Draft reply (prominent for pending review)
            draft = triage_result.get("draft_reply", "")
            if draft:
                if hitl_status == "pending_review":
                    st.markdown("**📝 Draft reply (awaiting your approval):**")
                    st.text_area(
                        "Draft",
                        value=draft,
                        height=150,
                        disabled=True,
                        key="patient_draft_view",
                    )
                else:
                    with st.expander("📝 Draft reply (sent automatically)"):
                        st.text_area("Draft", value=draft, height=120, disabled=True)

            # --- Next steps banner (founder demo clarity) ---
            if hitl_status == "pending_review":
                st.markdown("### 🔜 What happens next?")
                st.info(
                    "**Your message is awaiting staff review.**\n\n"
                    "1. Click **Staff Dashboard** tab above.\n"
                    "2. You'll see your message in **Pending Write Approval**.\n"
                    "3. Click **Approve & Send** to send the draft reply, "
                    "**Route to ER** to escalate, or **Dismiss**.\n\n"
                    "This simulates how clinic staff review AI triage before "
                    "any patient-facing message is sent."
                )
                col_staff, col_clear = st.columns([2, 1])
                with col_staff:
                    if st.button(
                        "🏥 Go to Staff Dashboard",
                        type="secondary",
                        key="goto_staff_dashboard",
                        use_container_width=True,
                    ):
                        st.session_state._active_tab = "Staff Dashboard"
                        st.rerun()
            elif hitl_status == "auto_completed":
                st.markdown("### ✅ What happened?")
                st.success(
                    "Your message was triaged and a reply was sent automatically "
                    "(LOW urgency — no staff approval needed)."
                )

            st.toast(f"Triage complete — {urgency}", icon="✅")

            # Clear input after processing
            st.session_state.patient_message_input = ""
            st.rerun()

        except Exception as e:
            st.error(f"Workflow failed: {e}")

    # --- Message history (collapsible) ---
    with st.expander("Your message history", expanded=False):
        my_messages = get_messages_for_patient(patient.user_id)
        if not my_messages:
            st.caption("No messages yet.")
        else:
            for m in my_messages:
                tr = m.get("triage_result") or {}
                with st.container():
                    st.markdown(
                        f"**{m.get('created_at', '')[:19]}** -- {m.get('content', '')[:100]}..."
                    )
                    if tr:
                        urgency = tr.get("urgency", "N/A")
                        st.caption(f"Urgency: {urgency} | {tr.get('summary', '')}")
                    staff_reply = tr.get("staff_reply", "")
                    if staff_reply:
                        st.markdown(f"**Staff reply:** {staff_reply}")
                    elif tr.get("status") == "Resolved/Routed":
                        st.caption("Resolved by staff.")
                    st.divider()


def _urgency_emoji(urgency: str) -> str:
    u = (urgency or "").upper()
    if u == "EMERGENCY":
        return "🔴"
    if u == "HIGH":
        return "🟠"
    if u == "LOW":
        return "🟢"
    return "🟡"  # NORMAL or default


def _is_write_pending(tr: dict) -> bool:
    """Phase 2: True when the triage result requires a write HITL approval."""
    hitl = tr.get("hitl_status", "")
    urgency = tr.get("urgency", "NORMAL").upper()
    return hitl == "pending_review" and urgency in ("NORMAL", "HIGH", "EMERGENCY")


def _is_auto_completed(tr: dict) -> bool:
    """Phase 2: True when the triage result auto-completed (read or LOW write)."""
    hitl = tr.get("hitl_status", "")
    return hitl in ("auto_completed", "approved")


def render_staff_view():
    """Phase 2: Staff dashboard split into auto-completed reads vs pending-write approvals."""
    messages = get_all_messages_for_staff(active_only=True)
    if not messages:
        st.caption("No active messages. Resolved/routed messages are hidden from the queue.")
        return

    # Split into auto-completed (reads) vs pending-write (writes needing HITL)
    auto_messages = [m for m in messages if _is_auto_completed(m.get("triage_result") or {})]
    pending_messages = [m for m in messages if _is_write_pending(m.get("triage_result") or {})]

    # Default selection
    if st.session_state.selected_message_id is None:
        all_msgs = auto_messages + pending_messages
        if all_msgs:
            st.session_state.selected_message_id = all_msgs[0].get("id")
    selected_id = st.session_state.selected_message_id
    selected = next((m for m in messages if m.get("id") == selected_id), None)
    if not selected and messages:
        selected = messages[0]
        st.session_state.selected_message_id = selected.get("id")

    st.caption(
        "Active queue (resolved/routed messages are hidden). "
        "Reads auto-complete; only writes (email send, ER route, dismiss) require staff approval. "
        "Set SUPABASE_SERVICE_ROLE_KEY in .env to see all patients."
    )

    # Metrics row
    col_m1, col_m2, col_m3, col_m4 = st.columns(4)
    with col_m1:
        st.metric("Total Active", len(messages))
    with col_m2:
        st.metric("Auto-Completed (Reads)", len(auto_messages))
    with col_m3:
        st.metric("Pending Write Approval", len(pending_messages))
    with col_m4:
        emergencies = sum(1 for m in messages if (m.get("triage_result") or {}).get("urgency", "").upper() == "EMERGENCY")
        st.metric("Emergencies", emergencies)

    st.divider()

    col_left, col_right = st.columns([4, 8])

    with col_left:
        st.markdown("#### ✅ Auto-Completed (Reads — No Action Needed)")
        if not auto_messages:
            st.caption("No auto-completed messages.")
        for m in auto_messages:
            tr = m.get("triage_result") or {}
            urgency = tr.get("urgency", "N/A")
            emoji = _urgency_emoji(urgency)
            full_name = m.get("full_name") or "—"
            content_snippet = (m.get("content") or "")[:80]
            if len(m.get("content") or "") > 80:
                content_snippet += "…"
            ts = (m.get("created_at") or "")[:19]
            hitl = tr.get("hitl_status", "")
            with st.container(border=True):
                if hitl == "auto_completed":
                    status_badge = " ⚡ *Auto*"
                else:
                    status_badge = " ✅ *Sent*"
                st.markdown(f"{emoji} **{urgency}** · **{full_name}**{status_badge}")
                st.caption(content_snippet)
                st.caption(ts)
                if st.button("View", key=f"view_auto_{m.get('id')}", use_container_width=True):
                    st.session_state.selected_message_id = m.get("id")
                    st.rerun()

        st.markdown("#### ⏸ Pending Write Approval (HITL Required)")
        if not pending_messages:
            st.caption("No messages awaiting staff write approval.")
        for m in pending_messages:
            tr = m.get("triage_result") or {}
            urgency = tr.get("urgency", "N/A")
            emoji = _urgency_emoji(urgency)
            full_name = m.get("full_name") or "—"
            content_snippet = (m.get("content") or "")[:80]
            if len(m.get("content") or "") > 80:
                content_snippet += "…"
            ts = (m.get("created_at") or "")[:19]
            with st.container(border=True):
                st.markdown(f"{emoji} **{urgency}** · **{full_name}** · ⏸ *Pending Write*")
                st.caption(content_snippet)
                st.caption(ts)
                if st.button("View", key=f"view_pending_{m.get('id')}", use_container_width=True):
                    st.session_state.selected_message_id = m.get("id")
                    st.rerun()

    with col_right:
        st.markdown("#### 📄 Detail View")
        if not selected:
            st.info("Select a message from the queue.")
            return

        tr = selected.get("triage_result") or {}
        full_name = selected.get("full_name") or "—"
        email = selected.get("email") or "—"
        patient_id = selected.get("patient_id") or "—"
        content = selected.get("content") or ""
        hitl_status = tr.get("hitl_status", "")
        urgency = tr.get("urgency", "N/A")

        st.markdown(f"**{full_name}** · {email} · `{patient_id}`")
        st.markdown("---")
        st.markdown("**Message**")
        st.text_area("Content", value=content, height=120, disabled=True, key="detail_content")
        st.markdown("**AI Analysis**")
        with st.container(border=True):
            st.markdown(f"**Intent / summary:** {tr.get('summary') or tr.get('intent') or '—'}")
            st.markdown(f"**Urgency:** {_urgency_emoji(urgency)} {urgency}")
            st.markdown(f"**Recommended queue:** {tr.get('recommended_queue', '—')}")
            if tr.get("needs_clarification"):
                st.warning(
                    f"⚠️ **Clarification needed:** {tr.get('suggested_question', '')}"
                )
            if tr.get("safety_flagged"):
                st.error(f"🚨 **Safety flagged:** {tr.get('safety_reason') or 'Potential emergency'}")
        st.markdown("**Patient History**")
        history = get_messages_for_patient(selected.get("user_id", ""))
        with st.expander(f"Past messages ({len(history)})", expanded=False):
            if not history:
                st.caption("No other messages.")
            for h in history:
                if h.get("id") == selected.get("id"):
                    continue
                st.caption(f"*{(h.get('created_at') or '')[:19]}* — {(h.get('content') or '')[:100]}…")
                st.divider()

        # --- HITL status indicator ---
        st.markdown("**HITL Status**")
        if hitl_status == "pending_review":
            st.warning("⏸ Pending staff approval — this is a WRITE operation (email send / ER route / dismiss).")
        elif hitl_status == "auto_completed":
            st.success("✅ Auto-completed — read operation, no staff approval needed.")
        elif hitl_status == "approved":
            st.info("✅ Approved — write operation completed by staff.")

        # --- Draft reply: editable + action buttons (only for pending write) ---
        st.markdown("**Draft Reply**")
        thread_id = tr.get("thread_id", "")
        existing_draft = tr.get("draft_reply", "")
        if not existing_draft:
            policy_fns = _policy_available()
            if policy_fns:
                get_relevant_policy, generate_draft_reply, _gen_steps = policy_fns
                policy_chunks = get_relevant_policy(content, tr.get("summary", ""))
                existing_draft = generate_draft_reply(content, tr, policy_chunks)

        edited_draft = st.text_area(
            "Edit the draft before sending",
            value=existing_draft or f"Thank you for contacting us regarding: {tr.get('summary', 'your concern')}. A staff member will review your message shortly.",
            height=150,
            key="staff_draft_edit",
        )

        # Suggested next steps (if policy agent available)
        policy_fns = _policy_available()
        if policy_fns:
            get_relevant_policy, _gdr, generate_next_steps = policy_fns
            policy_chunks = get_relevant_policy(content, tr.get("summary", ""))
            steps = generate_next_steps(content, tr, policy_chunks)
            if steps:
                st.markdown("**Suggested Next Steps**")
                for s in steps:
                    st.markdown(f"- {s}")

        # Action buttons (only enabled for pending write)
        can_act = hitl_status == "pending_review"
        btn_col1, btn_col2, btn_col3 = st.columns(3)
        with btn_col1:
            if st.button(
                "Approve & Send",
                type="primary",
                key="staff_approve_send",
                disabled=not can_act,
                help="Requires HITL approval — only available for pending write operations.",
            ):
                subject = f"[TriageAI] Re: {tr.get('summary', 'Your message')}"
                if thread_id and hitl_status == "pending_review":
                    try:
                        from graph.workflow import resume_workflow
                        _safety, updated_triage = resume_workflow(
                            thread_id=thread_id,
                            edited_draft=edited_draft if edited_draft != existing_draft else None,
                            ls_run_id=tr.get("ls_run_id", ""),
                            user_id=st.session_state.user_id,
                            patient_id=selected.get("patient_id", ""),
                            message_id=selected.get("id", ""),
                        )
                        updated_triage["status"] = "Resolved/Routed"
                        updated_triage["staff_reply"] = edited_draft
                        update_message_triage_result(selected.get("id"), updated_triage)
                        st.success(f"Approved and sent to {email}!")
                        st.session_state.selected_message_id = None
                        st.rerun()
                    except Exception as e:
                        st.error(f"Resume failed: {e}")
                else:
                    # Direct send (no HITL thread) — log audit event directly
                    try:
                        import difflib
                        sim = difflib.SequenceMatcher(None, existing_draft or "", edited_draft or "").ratio()
                        edit_ratio = round(1.0 - sim, 4)
                    except Exception:
                        edit_ratio = 0.0
                    log_audit_event(
                        thread_id=thread_id or "",
                        action="edit_send" if edited_draft != existing_draft else "approve_send",
                        user_id=st.session_state.user_id,
                        patient_id=selected.get("patient_id", ""),
                        message_id=selected.get("id", ""),
                        urgency=tr.get("urgency", ""),
                        original_draft=existing_draft,
                        edited_draft=edited_draft,
                        edit_ratio=edit_ratio,
                    )
                    send_resolution_email(email, subject, edited_draft)
                    new_tr = {**(tr or {}), "status": "Resolved/Routed", "hitl_status": "approved", "staff_reply": edited_draft}
                    update_message_triage_result(selected.get("id"), new_tr)
                    st.success(f"Sent to {email}!")
                    st.session_state.selected_message_id = None
                    st.rerun()
        with btn_col2:
            if st.button(
                "Route to ER",
                key="approve_route_er",
                disabled=not can_act,
            ):
                er_body = "Your case has been reviewed. Please proceed to the ER as directed by staff."
                try:
                    import difflib
                    sim = difflib.SequenceMatcher(None, existing_draft or "", er_body or "").ratio()
                    edit_ratio = round(1.0 - sim, 4)
                except Exception:
                    edit_ratio = 0.0
                log_audit_event(
                    thread_id=thread_id or "",
                    action="route_er",
                    user_id=st.session_state.user_id,
                    patient_id=selected.get("patient_id", ""),
                    message_id=selected.get("id", ""),
                    urgency=tr.get("urgency", ""),
                    original_draft=existing_draft,
                    edited_draft=er_body,
                    edit_ratio=edit_ratio,
                )
                new_tr = {**(tr or {}), "status": "Resolved/Routed", "hitl_status": "approved", "staff_reply": er_body}
                if update_message_triage_result(selected.get("id"), new_tr):
                    send_resolution_email(email, "Urgent: Proceed to ER", er_body)
                    st.success("Routed to ER and patient emailed!")
                    st.session_state.selected_message_id = None
                    st.rerun()
                else:
                    st.error("Failed to update message.")
        with btn_col3:
            if st.button(
                "Dismiss",
                key="staff_dismiss",
                disabled=not can_act,
            ):
                dismissed_body = "This case has been dismissed by staff."
                try:
                    import difflib
                    sim = difflib.SequenceMatcher(None, existing_draft or "", dismissed_body or "").ratio()
                    edit_ratio = round(1.0 - sim, 4)
                except Exception:
                    edit_ratio = 0.0
                log_audit_event(
                    thread_id=thread_id or "",
                    action="dismiss",
                    user_id=st.session_state.user_id,
                    patient_id=selected.get("patient_id", ""),
                    message_id=selected.get("id", ""),
                    urgency=tr.get("urgency", ""),
                    original_draft=existing_draft,
                    edited_draft=dismissed_body,
                    edit_ratio=edit_ratio,
                )
                dismissed_tr = {**tr, "hitl_status": "dismissed", "status": "Resolved/Routed"}
                update_message_triage_result(selected.get("id"), dismissed_tr)
                st.info("Message dismissed.")
                st.session_state.selected_message_id = None
                st.rerun()


def render_pending_approvals():
    """Phase 2: Pending Approvals — only WRITE operations requiring HITL staff approval.

    Reads (classification, draft generation) auto-complete and never appear here.
    Only writes (send email, route ER, dismiss) with hitl_status=pending_review appear.
    """
    messages = get_all_messages_for_staff(active_only=True)
    pending = [
        m for m in messages
        if _is_write_pending(m.get("triage_result") or {})
    ]

    if not pending:
        st.caption(
            "No messages pending write approval. "
            "All reads auto-completed; no writes awaiting staff review."
        )
        return

    st.markdown(f"**{len(pending)} write operation(s) awaiting staff approval**")
    st.caption("These are WRITE operations — staff must approve before email is sent or case is dismissed.")

    for idx, m in enumerate(pending):
        tr = m.get("triage_result") or {}
        full_name = m.get("full_name") or "—"
        email = m.get("email") or "—"
        patient_id = m.get("patient_id") or "—"
        content = m.get("content") or ""
        urgency = tr.get("urgency", "NORMAL")
        thread_id = tr.get("thread_id", "")
        draft = tr.get("draft_reply", "")

        with st.container(border=True):
            st.markdown(
                f"{_urgency_emoji(urgency)} **{urgency}** — **{full_name}** · {email} · `{patient_id}`"
            )
            st.caption(f"Message: {content[:200]}{'…' if len(content) > 200 else ''}")

            # AI analysis summary
            with st.expander("AI Analysis", expanded=False):
                st.markdown(f"**Intent:** {tr.get('intent', '—')}")
                st.markdown(f"**Summary:** {tr.get('summary', '—')}")
                st.markdown(f"**Queue:** {tr.get('recommended_queue', '—')}")
                st.markdown(f"**Confidence:** {tr.get('confidence', '—')}")
                if tr.get("needs_clarification"):
                    st.warning(
                        f"⚠️ Clarification needed: {tr.get('suggested_question', '')}"
                    )
                if tr.get("safety_flagged"):
                    st.error(f"🚨 Safety flagged: {tr.get('safety_reason', '')}")

            # What write is being requested
            st.markdown("**Pending Write:** Send email to patient")
            if tr.get("needs_clarification"):
                st.info(
                    f"💡 Agent suggests asking patient: {tr.get('suggested_question', '')}"
                )

            # Editable draft reply
            edited_draft = st.text_area(
                "Draft reply (edit before approving)",
                value=draft,
                height=150,
                key=f"draft_{m.get('id', idx)}",
            )

            # Action buttons
            col_approve, col_dismiss = st.columns(2)
            with col_approve:
                if st.button("Approve & Send", type="primary", key=f"approve_{m.get('id', idx)}"):
                    if not thread_id:
                        st.error("No thread_id found — cannot resume workflow.")
                    else:
                        try:
                            from graph.workflow import resume_workflow
                            _safety, updated_triage = resume_workflow(
                                thread_id=thread_id,
                                edited_draft=edited_draft if edited_draft != draft else None,
                                ls_run_id=tr.get("ls_run_id", ""),
                                user_id=st.session_state.user_id,
                                patient_id=m.get("patient_id", ""),
                                message_id=m.get("id", ""),
                            )
                            updated_triage["status"] = "Resolved/Routed"
                            updated_triage["staff_reply"] = edited_draft
                            update_message_triage_result(m.get("id"), updated_triage)
                            st.success(f"Approved and sent to {email}!")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Resume failed: {e}")

            with col_dismiss:
                if st.button("Dismiss", key=f"dismiss_{m.get('id', idx)}"):
                    dismissed_body = "This case has been dismissed by staff."
                    try:
                        import difflib
                        sim = difflib.SequenceMatcher(None, draft or "", dismissed_body or "").ratio()
                        edit_ratio = round(1.0 - sim, 4)
                    except Exception:
                        edit_ratio = 0.0
                    log_audit_event(
                        thread_id=thread_id or "",
                        action="dismiss",
                        user_id=st.session_state.user_id,
                        patient_id=m.get("patient_id", ""),
                        message_id=m.get("id", ""),
                        urgency=tr.get("urgency", ""),
                        original_draft=draft,
                        edited_draft=dismissed_body,
                        edit_ratio=edit_ratio,
                    )
                    dismissed_tr = {**tr, "hitl_status": "dismissed", "status": "Resolved/Routed"}
                    update_message_triage_result(m.get("id"), dismissed_tr)
                    st.info("Message dismissed.")
                    st.rerun()


def main():
    patient = get_patient_context(st.session_state)
    if patient is None:
        render_login_register()
        return

    # Logged in: three tabs — Patient portal, Staff view, Pending write approvals
    st.title("🏥 TriageAI")
    st.write(f"**{patient.full_name}** · {patient.patient_id} · *{patient.email}*")
    if st.button("Log out", key="logout_main"):
        clear_patient_context(st.session_state)
        st.session_state.user_id = None
        st.session_state._active_tab = None
        st.rerun()
        return

    # Navigation — uses radio buttons so we can switch tabs programmatically
    # (e.g., "Go to Staff Dashboard" button from patient portal).
    tab_options = ["Patient Portal", "Staff Dashboard", "Pending Write Approvals"]
    default_index = 0
    if st.session_state.get("_active_tab") in tab_options:
        default_index = tab_options.index(st.session_state._active_tab)
        # Clear after using so it doesn't persist across unrelated reruns
        st.session_state._active_tab = None

    selected_tab = st.radio(
        "Navigation",
        tab_options,
        index=default_index,
        label_visibility="collapsed",
        horizontal=True,
        key="main_nav",
    )

    st.divider()

    if selected_tab == "Patient Portal":
        st.caption("Send one message and get an instant triage result. No follow-up conversation.")
        render_patient_portal()
    elif selected_tab == "Staff Dashboard":
        st.caption("Reads auto-complete; only writes (email send, ER route, dismiss) require staff approval.")
        render_staff_view()
    elif selected_tab == "Pending Write Approvals":
        st.caption("Write operations only — staff approval required before email is sent or case dismissed.")
        render_pending_approvals()

    # --- System-wide privacy footer ---
    st.divider()
    st.caption(
        "🏥 TriageAI — Clinical Triage Demonstration (RIT Capstone) | "
        "AI-assisted triage with human-in-the-loop staff review | "
        "Demo system — not HIPAA-certified — do not enter real PHI | "
        "Emergency? Call 911"
    )


if __name__ == "__main__":
    main()
