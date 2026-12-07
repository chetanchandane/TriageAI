"""Pydantic models for TriageAI (TriageResult, SafetyResult)."""
from pydantic import BaseModel, Field
from typing import List, Optional


class SafetyResult(BaseModel):
    """Result of safety screening. Targets 0% false negatives (never miss an emergency)."""
    is_potential_emergency: bool = Field(description="True if the message may describe a life-threatening situation")
    reason: str = Field(description="Short explanation of why it was flagged or why it was not")
    triggered_by: str = Field(description="'rules' if keyword-based rules matched, 'llm' if LLM flagged, 'none' if clear")
    # Sprint 22: distinguishes "the LLM was asked and said clear" from "the LLM could
    # never be reached". Both used to return triggered_by='none', which made an outage
    # indistinguishable from a genuine all-clear. empty = no failure.
    error: Optional[str] = Field(
        default=None,
        description="Set when screening could not be performed (LLM outage, malformed "
                    "response). None means the screen actually ran.",
    )


class TriageResult(BaseModel):
    intent: str = Field(description="The primary reason for the message (e.g., Appointment, Refill, Clinical Question)")
    confidence: float = Field(description="Confidence score between 0 and 1")
    urgency: str = Field(description="Urgency level: EMERGENCY, HIGH, NORMAL, or LOW")
    summary: str = Field(description="A 1-sentence summary of the patient's request")
    checklist: List[str] = Field(description="A list of missing information needed from the patient")
    recommended_queue: str = Field(description="The staff department to route this to (e.g., Nursing, Billing, Front Desk)")
    # Phase 1: single-shot classification fields
    needs_clarification: bool = Field(description="True if critical info is missing that would change the classification", default=False)
    suggested_question: Optional[str] = Field(description="If needs_clarification is true, the one question staff should ask the patient", default=None)
