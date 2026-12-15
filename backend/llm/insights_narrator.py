import json
import re
from decimal import Decimal
from datetime import date, datetime
from typing import List, Dict, Any

from llm.gemini_client import GeminiClient, GeminiClientError


class InsightsNarrator:
    """
    Adaptive LLM-based insights narrator.
    - Fully grounded in returned JSON rows.
    - Handles Decimal/datetime from Postgres safely.
    - Shrinks JSON payload to reduce prompt tokens.
    - Uses higher output tokens + retries if MAX_TOKENS.
    - Avoids minimal list outputs.
    """

    # You can tune these without touching other code
    MAX_PROMPT_ROWS = 50          # was effectively 200
    MAX_STRING_LEN = 200          # cap long strings
    DEFAULT_OUT_TOKENS = 2048     # was 1024
    RETRY_OUT_TOKENS = 4096       # second try if MAX_TOKENS (GeminiClient default supports 4096) :contentReference[oaicite:3]{index=3}

    def __init__(self, gemini_client: GeminiClient):
        self.gemini = gemini_client

    def narrate(self, question: str, rows: List[Dict[str, Any]]) -> str:
        if not rows:
            return "No data found for this question."

        prompt = self._build_prompt(question, rows)

        # --- First attempt (bigger output budget than before) ---
        try:
            text, finish_reason = self.gemini._call_gemini(prompt, max_output_tokens=self.DEFAULT_OUT_TOKENS)
            print(">>> INSIGHTS finishReason:", finish_reason)
        except GeminiClientError:
            raise

        cleaned = (text or "").strip()

        # If we hit MAX_TOKENS, retry once with bigger output tokens.
        # Note: we do NOT change prompt here; prompt is already shrunk by design.
        if finish_reason == "MAX_TOKENS":
            try:
                text2, finish_reason2 = self.gemini._call_gemini(prompt, max_output_tokens=self.RETRY_OUT_TOKENS)
                print(">>> INSIGHTS retry finishReason:", finish_reason2)
                cleaned2 = (text2 or "").strip()
                if cleaned2:
                    cleaned = cleaned2
            except GeminiClientError:
                pass

        if not cleaned:
            return "Insufficient data to conclude."

        # If model outputs minimal list like "Name — 5.81", rewrite once.
        if self._looks_like_minimal_list(cleaned):
            try:
                rewrite_prompt = (
                    prompt
                    + "\n\nRewrite the analysis as full, user-friendly sentences answering ALL parts clearly. "
                      "Do not use 'Name — value' formatting."
                )
                text3, finish_reason3 = self.gemini._call_gemini(rewrite_prompt, max_output_tokens=self.DEFAULT_OUT_TOKENS)
                print(">>> INSIGHTS rewrite finishReason:", finish_reason3)

                # If rewrite also gets cut, one retry with larger tokens
                if finish_reason3 == "MAX_TOKENS":
                    try:
                        text4, finish_reason4 = self.gemini._call_gemini(rewrite_prompt, max_output_tokens=self.RETRY_OUT_TOKENS)
                        print(">>> INSIGHTS rewrite retry finishReason:", finish_reason4)
                        text3 = text4
                    except GeminiClientError:
                        pass

                cleaned3 = (text3 or "").strip()
                if cleaned3:
                    cleaned = cleaned3
            except GeminiClientError:
                pass

        # Strip markdown emphasis that sometimes leaks into UI (***Name***, **Name**)
        cleaned = self._strip_simple_markdown(cleaned)

        return cleaned

    def _build_prompt(self, question: str, rows: List[Dict[str, Any]]) -> str:
        # Reduce rows first to shrink prompt token usage
        limited_rows = rows[: self.MAX_PROMPT_ROWS]

        # Convert DB types to JSON-safe
        safe_rows = self._json_safe(limited_rows)

        # Further shrink values for prompt (round floats, cap long strings)
        safe_rows = self._shrink_rows_for_prompt(safe_rows)

        json_data = json.dumps(safe_rows, indent=2, ensure_ascii=False)

        available_keys = list(safe_rows[0].keys()) if safe_rows else []
        intents = self._detect_intents(question)

        return f"""
You are an academic analytics assistant.

STRICT RULES:
1) Use ONLY the values present in the JSON DATA.
2) Do NOT invent names, numbers, averages, comparisons, or causes.
3) Answer ALL parts of the USER QUESTION.
4) If evidence needed to answer a part is missing from JSON, output exactly:
   Insufficient data to conclude.

EVIDENCE & COVERAGE RULE:
5) If the JSON contains multiple rows, your response must account for ALL rows
   unless you explicitly state you are summarizing a subset.
6) Every statement must be backed by concrete values from the JSON (names + numbers/flags where applicable).

FORMATTING RULE:
7) Round numeric values to at most 2 decimals unless the question asks for more precision.

FORMAT RULE:
8) Choose the most natural format for the question:
   - For ranking questions → explain in ordered narrative (lowest to highest or vice versa).
   - For comparison questions → explain how each entity compares.
   - For counting → give numeric summary.
   - For mapping → clearly state relationships.
   - Otherwise → concise analytical paragraph.
9) Do NOT output minimal patterns like "Name — value".
10) Do NOT mention SQL, database, or system internals.

AVAILABLE COLUMNS IN JSON:
{", ".join(available_keys)}

DETECTED QUESTION INTENTS:
{", ".join(intents) if intents else "general_analysis"}

USER QUESTION:
{question}

JSON DATA:
{json_data}

Provide a clear, user-friendly explanation.
""".strip()

    def _detect_intents(self, question: str) -> List[str]:
        q = (question or "").lower()
        intents: List[str] = []

        if any(w in q for w in ["lowest", "least", "bottom", "minimum", "min", "worst"]):
            intents.append("ranking_lowest")

        if any(w in q for w in ["highest", "most", "top", "maximum", "max", "best"]):
            intents.append("ranking_highest")

        if any(w in q for w in ["average", "than average", "compare", "below", "above"]):
            intents.append("comparison")

        if "trend" in q or "over time" in q:
            intents.append("trend_analysis")

        if "how many" in q or "count" in q:
            intents.append("counting")

        if "which" in q or "who" in q or "list" in q:
            intents.append("listing")

        if " and " in q or "?" in q:
            intents.append("multi_part")

        return intents

    def _looks_like_minimal_list(self, text: str) -> bool:
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        dash_pattern = re.compile(r"^[•\-]?\s*\d*\)?\s*[^—\-]+[—\-]\s*\d")
        count_dash_style = sum(1 for l in lines if dash_pattern.search(l))
        return count_dash_style >= max(1, len(lines) // 2)

    def _strip_simple_markdown(self, text: str) -> str:
        # Remove bold/italic markers but keep the content
        text = re.sub(r"\*\*\*([^*]+)\*\*\*", r"\1", text)
        text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
        text = re.sub(r"\*([^*]+)\*", r"\1", text)
        return text

    def _shrink_rows_for_prompt(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Reduce token usage:
          - round floats to 2 decimals
          - cap long strings
        """
        shrunk: List[Dict[str, Any]] = []
        for r in rows:
            out: Dict[str, Any] = {}
            for k, v in r.items():
                if isinstance(v, float):
                    out[k] = round(v, 2)
                elif isinstance(v, str):
                    out[k] = v[: self.MAX_STRING_LEN]
                else:
                    out[k] = v
            shrunk.append(out)
        return shrunk

    # -----------------------------
    # JSON safety for Postgres types
    # -----------------------------
    def _json_safe(self, obj: Any) -> Any:
        if obj is None:
            return None

        if isinstance(obj, dict):
            return {str(k): self._json_safe(v) for k, v in obj.items()}

        if isinstance(obj, list):
            return [self._json_safe(v) for v in obj]

        if isinstance(obj, tuple):
            return [self._json_safe(v) for v in obj]

        if isinstance(obj, Decimal):
            try:
                if obj == obj.to_integral_value():
                    return int(obj)
                return float(obj)
            except Exception:
                return float(obj)

        if isinstance(obj, (datetime, date)):
            return obj.isoformat()

        if isinstance(obj, (str, int, float, bool)):
            return obj

        return str(obj)