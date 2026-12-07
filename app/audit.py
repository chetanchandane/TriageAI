"""
Append-only staff audit log for HITL write decisions.

Captures: who (user_id), when (created_at), what action (approve_send /
edit_send / route_er / dismiss), urgency, and the diff between the AI-generated
draft and the staff-edited draft (edit_ratio = 1 - similarity).

Storage:
- Supabase `staff_audit_logs` table (append-only, INSERT only) when configured
- In-memory list fallback for demo mode

Never UPDATE or DELETE — this is a true audit trail.
"""
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

# In-memory fallback for demo mode
_audit_logs: list[dict] = []


def _get_staff_supabase_client():
    """Optional: client with service role so audit logs can be inserted
    regardless of RLS (staff users shouldn't be able to fabricate their own)."""
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        return None
    try:
        from supabase import create_client
        return create_client(url, key)
    except Exception:
        return None


def log_audit_event(
    thread_id: str,
    action: str,
    user_id: str,
    patient_id: str = "",
    message_id: str = "",
    urgency: str = "",
    original_draft: str = "",
    edited_draft: str = "",
    edit_ratio: float = 0.0,
) -> None:
    """
    Append an audit record for a staff HITL write decision.

    Fail-open: if Supabase is unavailable, stores in-memory only.
    Never raises.
    """
    record = {
        "id": str(uuid.uuid4()),
        "thread_id": thread_id,
        "message_id": message_id,
        "user_id": user_id,
        "patient_id": patient_id,
        "action": action,
        "urgency": urgency,
        "original_draft": original_draft,
        "edited_draft": edited_draft,
        "edit_ratio": round(float(edit_ratio), 4),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    # Try Supabase (service role bypasses RLS for audit insertion)
    sb = _get_staff_supabase_client()
    if sb:
        try:
            sb.table("staff_audit_logs").insert(record).execute()
            return
        except Exception:
            pass  # fall through to in-memory

    # Demo fallback
    _audit_logs.append(record)


def get_audit_logs(limit: int = 100) -> list[dict]:
    """Return recent audit logs (newest first). Demo-mode friendly."""
    sb = _get_staff_supabase_client()
    if sb:
        try:
            r = (
                sb.table("staff_audit_logs")
                .select("*")
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            return list(r.data or [])
        except Exception:
            pass
    return list(reversed(_audit_logs[-limit:]))
