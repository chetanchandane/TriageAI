"""
PHI/PII redaction utilities for healthcare demo.

Redacts common personal health identifiers before sending patient messages
to external LLM APIs (Gemini). The original message is preserved in the
database for staff reference; only the LLM-bound copy is redacted.

This is a regex-based approach suitable for a capstone demo. Production
would use a proper NER model or AWS Comprehend Medical.

Patterns redacted:
- Phone numbers: (555) 123-4567, 555-123-4567, etc.
- Email addresses
- SSN-like patterns: 123-45-6789
- Dates of birth: MM/DD/YYYY, MM-DD-YYYY
"""
import re


def redact_phi(text: str) -> str:
    """Redact PHI/PII from text before sending to an external LLM.

    Args:
        text: Raw patient message text.

    Returns:
        Redacted text safe to send to an external model API.
    """
    if not text:
        return text

    result = text

    # Phone numbers: 555-123-4567, 555.123.4567, (555) 123-4567
    result = re.sub(
        r'\(?\b\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b',
        '[PHONE]',
        result,
    )

    # Email addresses
    result = re.sub(
        r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b',
        '[EMAIL]',
        result,
    )

    # SSN-like patterns: 123-45-6789, 123456789
    result = re.sub(
        r'\b\d{3}-?\d{2}-?\d{4}\b',
        '[SSN]',
        result,
    )

    # Dates of birth / admission dates: MM/DD/YYYY, MM-DD-YYYY
    result = re.sub(
        r'\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b',
        '[DATE]',
        result,
    )

    return result
