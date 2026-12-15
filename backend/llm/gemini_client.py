import os
import re
import time
import random
import requests
from typing import Any, Dict, List, Optional, Tuple


class GeminiClientError(Exception):
    pass


class GeminiClient:
    """
    Gemini client for generating SQL using Gemini via REST (requests).

    Key behavior:
      - Retries transient 503/429/5xx with backoff
      - Extracts SQL from fenced blocks or raw text
      - Only retries "completion" when output is truly truncated (dangling WHERE/JOIN/etc.)
      - Does NOT treat ordinary syntax mistakes (like stray ')') as "incomplete"
        -> those should be handled by SQLValidator/SQLAutoRepair
      - Sanitizes a common model bug: 'LIMIT 1) UNION ALL (' -> 'LIMIT 1 UNION ALL ('
    """

    def __init__(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY environment variable is not set")

        self.api_key: str = api_key

        model = os.getenv("GEMINI_MODEL", "gemini-flash-latest")

        self.endpoint: str = (
            "https://generativelanguage.googleapis.com/v1beta/"
            f"models/{model}:generateContent"
        )

        self.max_output_tokens: int = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "4096"))
        self.max_transient_retries: int = int(os.getenv("GEMINI_TRANSIENT_RETRIES", "3"))
        self.base_backoff_s: float = float(os.getenv("GEMINI_BACKOFF_BASE_SECONDS", "0.8"))
        self.request_timeout_s: int = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "90"))

    def _is_retryable_status(self, status_code: int) -> bool:
        return status_code in (429, 500, 502, 503, 504)

    def _sleep_backoff(self, attempt: int) -> None:
        sleep_s = (self.base_backoff_s * (2 ** attempt)) + random.uniform(0.0, 0.3)
        time.sleep(sleep_s)

    def _call_gemini(self, prompt: str, max_output_tokens: Optional[int] = None) -> Tuple[str, Optional[str]]:
        mot = int(max_output_tokens or self.max_output_tokens)

        payload: Dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": mot,
            }
        }

        headers = {"Content-Type": "application/json"}

        for attempt in range(self.max_transient_retries + 1):
            try:
                response = requests.post(
                    f"{self.endpoint}?key={self.api_key}",
                    headers=headers,
                    json=payload,
                    timeout=self.request_timeout_s
                )

                if response.status_code != 200:
                    if self._is_retryable_status(response.status_code) and attempt < self.max_transient_retries:
                        print(f">>> Gemini transient HTTP {response.status_code}, retrying (attempt {attempt+1})")
                        self._sleep_backoff(attempt)
                        continue
                    raise GeminiClientError(f"Gemini API error {response.status_code}: {response.text}")

                data = response.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise GeminiClientError(f"Gemini returned no candidates. Raw response: {data}")

                cand0 = candidates[0]
                finish_reason = cand0.get("finishReason")

                content = cand0.get("content") or {}
                parts: List[Dict[str, Any]] = content.get("parts") or []
                text = "\n".join([(p.get("text") or "") for p in parts]).strip()

                # Helpful debug (keep short; you already do deeper logs elsewhere)
                if finish_reason:
                    print(f">>> Gemini finishReason: {finish_reason} (maxOutputTokens={mot})")

                return text, finish_reason

            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
                if attempt < self.max_transient_retries:
                    print(f">>> Gemini network error, retrying (attempt {attempt+1}): {e}")
                    self._sleep_backoff(attempt)
                    continue
                raise GeminiClientError(f"Gemini network error after retries: {e}") from e

            except GeminiClientError:
                raise

            except Exception as e:
                if attempt < self.max_transient_retries:
                    print(f">>> Gemini unknown error, retrying (attempt {attempt+1}): {e}")
                    self._sleep_backoff(attempt)
                    continue
                raise GeminiClientError(f"Gemini unknown error after retries: {e}") from e

        raise GeminiClientError("Gemini call failed after retries")

    def _extract_sql(self, text: str) -> str:
        if not text:
            return ""

        m = re.search(r"```(?:sql)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
        if m:
            t = m.group(1).strip()
        else:
            t = re.sub(r"^\s*sql\s*:\s*", "", text.strip(), flags=re.IGNORECASE)
            m2 = re.search(r"(\bwith\b|\bselect\b)[\s\S]*", t, flags=re.IGNORECASE)
            if m2:
                t = m2.group(0).strip()
            else:
                t = t.strip()

        t = re.sub(r"[`]+$", "", t).strip()
        return t

    def _sanitize_common_union_paren_bug(self, sql: str) -> str:
        if not sql:
            return sql
        return re.sub(
            r"(limit\s+\d+)\)\s+(union\s+all\s+\()",
            r"\1 \2",
            sql,
            flags=re.IGNORECASE
        ).strip()

    def _looks_incomplete(self, sql: str) -> bool:
        s = (sql or "").strip()
        if not s:
            return True

        low = " ".join(s.split()).lower()

        if not low.startswith(("select", "with")):
            return True

        dangling_endings = (
            "select", "from", "where", "and", "or", "join", "on",
            "group by", "order by", "having", "limit", ",", "=", "+"
        )
        for de in dangling_endings:
            if low.endswith(de):
                return True

        if re.search(r"\bselect\s*$", low):
            return True

        return False

    def _build_complete_sql_prompt(self, original_prompt: str, partial_sql: str) -> str:
        return (
            "Return ONE complete PostgreSQL SELECT query ONLY.\n"
            "- No markdown\n"
            "- No backticks\n"
            "- No explanation\n"
            "- Must be a single complete statement\n"
            "- Do not invent tables/columns\n\n"
            "You previously returned an INCOMPLETE SQL. COMPLETE it fully.\n\n"
            "Original instruction/context:\n"
            f"{original_prompt}\n\n"
            "Incomplete SQL:\n"
            f"{partial_sql}\n\n"
            "Now output the COMPLETE SQL only:\n"
        )

    def generate_sql(self, prompt: str) -> str:
        print(">>> ENTERED GeminiClient.generate_sql")
        print(">>> Gemini call started")

        raw, finish = self._call_gemini(prompt, max_output_tokens=self.max_output_tokens)

        print(">>> Gemini response received")

        sql = self._extract_sql(raw)
        sql = self._sanitize_common_union_paren_bug(sql)

        needs_retry = (finish == "MAX_TOKENS") or self._looks_incomplete(sql)

        if needs_retry:
            print(">>> Gemini retry due to incomplete/non-sql output")

            repair_prompt = self._build_complete_sql_prompt(prompt, sql or raw)
            raw2, finish2 = self._call_gemini(repair_prompt, max_output_tokens=max(self.max_output_tokens, 6144))

            sql2 = self._extract_sql(raw2)
            sql2 = self._sanitize_common_union_paren_bug(sql2)

            if (finish2 == "MAX_TOKENS") or self._looks_incomplete(sql2):
                print(">>> Gemini second retry due to truncated output again")

                raw3, finish3 = self._call_gemini(repair_prompt, max_output_tokens=8192)

                sql3 = self._extract_sql(raw3)
                sql3 = self._sanitize_common_union_paren_bug(sql3)
                return sql3.strip()

            return sql2.strip()

        return sql.strip()