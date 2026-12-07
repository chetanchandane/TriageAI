"""
Triage Agent: classify patient messages by intent, urgency, and recommended queue.
Uses Gemini for structured JSON output with Pydantic validation.
"""
import os
from dotenv import load_dotenv
from google import genai
from schemas.schemas import TriageResult
from langsmith import traceable

load_dotenv()

_LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-3.8-flash")


@traceable
def test_triage(patient_message: str):
    '''
    Test the triage function with a patient message.

    :param patient_message: The patient's message to be triaged.
    :type patient_message: str
    :return: TriageResult object containing the triage details.
    :rtype: TriageResult
    '''
    client = genai.Client(api_key=os.environ.get("LLM_GEMINI_API_KEY"))
    # Move rules to system_instruction for better steering
    PROMPT = """
    You are a professional Medical Triage Agent for a patient portal.
    Analyze the incoming message and categorize it based on these clinical rules:
    - EMERGENCY: Life-threatening (Chest pain, difficulty breathing, severe bleeding).
    - HIGH: Acute pain or worsening symptoms (needs attention < 24 hrs).
    - NORMAL: Standard clinical questions, follow-ups.
    - LOW: Administrative (refills, scheduling).

    Ensure 'confidence' is a float between 0 and 1.
    """

    # We use 'response.parsed' to get the Pydantic object directly
    response = client.models.generate_content(
        model=_LLM_MODEL,
        contents=patient_message,
        config={
            "system_instruction": PROMPT,
            "response_mime_type": "application/json",
            "response_schema": TriageResult,
        }
    )

    # Gemini handles the validation for you here
    return response.parsed

if __name__ == "__main__":
    # Test cases
    test_cases = [
        "I have been having sharp chest pain for the last 10 minutes and it is spreading to my arm.",
        "Hi, I just need a refill for my Lisinopril prescription."
    ]

    print(f"--- Testing Emergency Case ---")
    output = test_triage(test_cases[0])
    print(output.model_dump_json(indent=2))

    print(f"\n--- Testing Administrative Case ---")
    output_low = test_triage(test_cases[1])
    print(output_low.model_dump_json(indent=2))
