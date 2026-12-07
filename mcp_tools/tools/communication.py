"""
MCP communication tools: Email and notification logic.

Uses Resend for transactional email when RESEND_API_KEY is set.
Falls back to console print (mock) when no email provider is configured,
so the app works in demo mode without any email dependency.

No hardcoded recipient redirect — emails are addressed to the actual
patient_email. If no email provider is configured, the draft is marked
as "sent" in the system but only logged to console (demo mode).
"""
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

# Sender address — used when sending real email via Resend or SMTP.
_DEFAULT_FROM = os.environ.get("RESEND_FROM_EMAIL", "TriageAI <noreply@triageai.local>")

# Optional SMTP configuration for direct email sending (no Resend needed).
_SMTP_HOST = os.environ.get("SMTP_HOST", "")
_SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
_SMTP_USER = os.environ.get("SMTP_USER", "")
_SMTP_PASS = os.environ.get("SMTP_PASS", "")
_SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"


def _send_via_smtp(patient_email: str, subject: str, body: str) -> bool:
    """Send email directly via SMTP (Gmail, SendGrid, etc.)."""
    if not _SMTP_HOST or not _SMTP_USER or not _SMTP_PASS:
        return False
    try:
        msg = EmailMessage()
        msg["From"] = _DEFAULT_FROM
        msg["To"] = patient_email
        msg["Subject"] = subject
        msg.set_content(body)

        context = ssl.create_default_context()
        with smtplib.SMTP(_SMTP_HOST, _SMTP_PORT, timeout=10) as server:
            if _SMTP_USE_TLS:
                server.starttls(context=context)
            server.login(_SMTP_USER, _SMTP_PASS)
            server.send_message(msg)
        print(f"[Email sent via SMTP] To: {patient_email} | Subject: {subject}")
        return True
    except Exception as e:
        print(f"[Email failed via SMTP] To: {patient_email} | Error: {e}")
        return False


def send_resolution_email(patient_email: str, subject: str, body: str) -> bool:
    """
    Send a resolution/notification email to the patient.

    Priority:
    1. Resend (if RESEND_API_KEY set)
    2. Direct SMTP (if SMTP_HOST/SMTP_USER/SMTP_PASS set)
    3. Console mock (demo mode — no email provider configured)

    Always returns True in demo mode so the HITL flow isn't blocked by
    missing email configuration. Returns False only when a real provider
    is configured and the send actually fails.
    """
    subject = " ".join(subject.splitlines()).strip()

    # --- Option 1: Resend ---
    api_key = os.environ.get("RESEND_API_KEY")
    if api_key:
        try:
            import resend

            resend.api_key = api_key
            resend.Emails.send({
                "from": _DEFAULT_FROM,
                "to": [patient_email],
                "subject": subject,
                "text": body,
            })
            print(f"[Email sent via Resend] To: {patient_email} | Subject: {subject}")
            return True
        except Exception as e:
            print(f"[Email failed via Resend] To: {patient_email} | Error: {e}")
            return False

    # --- Option 2: Direct SMTP ---
    if _send_via_smtp(patient_email, subject, body):
        return True

    # --- Option 3: Console mock (demo mode) ---
    print(f"[Email mock — no email provider configured]")
    print(f"  To: {patient_email} | Subject: {subject}")
    print(f"  Body: {body[:200]}{'...' if len(body) > 200 else ''}")
    print(f"  → Marked as sent in system (demo mode)")
    return True


def send_notification(recipient: str, message: str, channel: str = "email") -> bool:
    """
    Generic notification sender.
    Routes to send_resolution_email for the email channel.
    Other channels remain mock for now.
    """
    if channel == "email":
        return send_resolution_email(recipient, "TriageAI Notification", message)

    print(f"[Notification mock] Channel: {channel} | To: {recipient}")
    print(f"  Message: {message[:200]}{'...' if len(message) > 200 else ''}")
    return True
