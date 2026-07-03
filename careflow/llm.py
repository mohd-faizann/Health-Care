from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from .config import Config


PRE_VISIT_PROMPT = (
    "Analyse these symptoms and return: urgency level (Low / Medium / High), "
    "chief complaint, and three suggested questions for the doctor. Symptoms: <symptoms>"
)

POST_VISIT_PROMPT = (
    "Convert these clinical notes into a patient-friendly summary with medication schedule "
    "and follow-up steps: <notes>"
)


@dataclass
class LLMResult:
    summary: str
    urgency: str = "Medium"
    provider: str = "fallback"
    failed: bool = False
    error: str = ""


class LLMClient:
    def __init__(self, config: Config):
        self.config = config

    def pre_visit_summary(self, symptoms: str) -> LLMResult:
        prompt = PRE_VISIT_PROMPT.replace("<symptoms>", symptoms.strip())
        result = self._call_llm(prompt)
        if result:
            urgency = self._extract_urgency(result) or self._fallback_urgency(symptoms)
            return LLMResult(summary=result, urgency=urgency, provider="remote")
        fallback = self._fallback_pre_visit(symptoms)
        return LLMResult(
            summary=fallback["summary"],
            urgency=fallback["urgency"],
            provider="fallback",
            failed=True,
            error="Remote LLM unavailable or not configured",
        )

    def post_visit_summary(self, notes: str, prescription: str) -> LLMResult:
        source = f"Clinical notes:\n{notes.strip()}\n\nPrescription:\n{prescription.strip()}"
        prompt = POST_VISIT_PROMPT.replace("<notes>", source)
        result = self._call_llm(prompt)
        if result:
            return LLMResult(summary=result, provider="remote")
        return LLMResult(
            summary=self._fallback_post_visit(notes, prescription),
            provider="fallback",
            failed=True,
            error="Remote LLM unavailable or not configured",
        )

    def _call_llm(self, prompt: str) -> str:
        if not self.config.llm_api_url or not self.config.llm_api_key:
            return ""
        payload = {
            "model": self.config.llm_model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a careful healthcare assistant. Do not diagnose. "
                        "Summarize clearly, flag urgency, and recommend clinical follow-up."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
        }
        request = urllib.request.Request(
            self.config.llm_api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.config.llm_api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            return ""

        choices = body.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        return str(message.get("content") or "").strip()

    def _fallback_pre_visit(self, symptoms: str) -> dict:
        cleaned = re.sub(r"\s+", " ", symptoms).strip()
        urgency = self._fallback_urgency(cleaned)
        chief = cleaned[:150] if cleaned else "Patient did not provide symptoms."
        questions = [
            "When did the symptoms start and are they improving or worsening?",
            "Are there associated symptoms such as fever, pain, breathlessness, or dizziness?",
            "What medicines, allergies, or existing conditions should be considered?",
        ]
        summary = (
            f"Urgency level: {urgency}\n"
            f"Chief complaint: {chief}\n"
            "Suggested questions:\n"
            f"1. {questions[0]}\n"
            f"2. {questions[1]}\n"
            f"3. {questions[2]}\n"
            "Note: This fallback summary is not a diagnosis."
        )
        return {"summary": summary, "urgency": urgency}

    def _fallback_post_visit(self, notes: str, prescription: str) -> str:
        notes_text = re.sub(r"\s+", " ", notes).strip() or "The doctor has recorded visit notes."
        prescription_text = (
            re.sub(r"\s+", " ", prescription).strip()
            or "No prescription details were added."
        )
        return (
            "Visit summary: "
            f"{notes_text}\nMedication schedule: {prescription_text}\n"
            "Follow-up steps: Follow the prescription exactly, watch for worsening symptoms, "
            "and contact the clinic if you feel unwell or need clarification."
        )

    def _fallback_urgency(self, symptoms: str) -> str:
        text = symptoms.lower()
        high_terms = {
            "chest pain",
            "shortness of breath",
            "breathlessness",
            "fainting",
            "stroke",
            "severe bleeding",
            "unconscious",
            "suicidal",
        }
        medium_terms = {
            "fever",
            "vomiting",
            "infection",
            "dizziness",
            "high bp",
            "palpitation",
            "severe pain",
        }
        if any(term in text for term in high_terms):
            return "High"
        if any(term in text for term in medium_terms):
            return "Medium"
        return "Low"

    def _extract_urgency(self, text: str) -> str:
        match = re.search(r"\b(low|medium|high)\b", text, flags=re.IGNORECASE)
        if not match:
            return ""
        return match.group(1).capitalize()

