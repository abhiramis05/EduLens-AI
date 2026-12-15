from typing import List, Optional
from schema.manifest_loader import SchemaManifest


class SQLPromptBuilder:
    """
    Builds a strict prompt for converting natural language questions into SQL.

    v3:
    - Accepts trusted example texts (top-K) to guide Gemini.
    - Requires Gemini to generate a NEW SQL statement.
    - Adds guardrails:
      * no markdown fences
      * include names when ids are used
      * default LIMIT 10 for list/ranking queries when user doesn't specify a number
      * interpret "best internal marks" correctly (avg internal_30/internal_marks)
    """

    @staticmethod
    def build(
        user_question: str,
        schema_manifest: SchemaManifest,
        trusted_examples: Optional[List[str]] = None
    ) -> str:
        # Build schema summary
        schema_lines = []
        for table_name, table_meta in schema_manifest.tables.items():
            cols = ", ".join(table_meta["columns"].keys())
            schema_lines.append(f"{table_name}({cols})")
        schema_text = "\n".join(schema_lines)

        # Build trusted examples block (these are pattern hints, not executable SQL necessarily)
        examples_block = ""
        if trusted_examples:
            formatted = []
            for i, ex in enumerate(trusted_examples, start=1):
                ex_clean = (ex or "").strip()
                if not ex_clean:
                    continue
                formatted.append(f"EXAMPLE {i} (pattern hint):\n{ex_clean}")
            if formatted:
                examples_block = (
                    "\n\nTRUSTED EXAMPLES (use as patterns; do NOT copy blindly; still follow schema):\n"
                    + "\n\n".join(formatted)
                )

        prompt = f"""
You are an expert PostgreSQL SQL generator.

STRICT RULES (must follow):
- Output ONLY ONE SQL statement.
- The statement must be a SELECT query (or a WITH ... SELECT query).
- Output ONLY SQL. NO explanations. NO comments.
- NO markdown of any kind (no ``` fences, no "```sql", no headings).
- Use ONLY tables/columns that exist in the SCHEMA below. Do NOT invent tables/columns.
- Do NOT use INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE, CREATE, GRANT, REVOKE.
- Prefer explicit JOINs and clear GROUP BY when aggregating.
- Always end the SQL with a semicolon.

RESULT SIZE / LIMIT POLICY:
- If the query returns a list of entities (students, teachers, subjects) or is a ranking
  (top/best/worst/highest/lowest/most/least), and the user does NOT specify a number,
  ALWAYS include LIMIT 10.
- If the user specifies a number (e.g., top 5), use that number as LIMIT.

HUMAN-READABLE OUTPUT POLICY:
- If the output includes student_id, JOIN students and include students.student_name.
- If the output includes subject_id, JOIN subjects and include subjects.subject_name.
- If the output includes teacher_id, JOIN teachers and include teachers.teacher_name.
- Avoid returning only IDs unless the user explicitly asks for IDs.

INTENT CLARIFICATION POLICY:
- If the user says "best internal marks" or "which subject has the best internal marks",
  interpret it as the highest average internal marks (internal_30 or internal_marks),
  NOT as internal > external, unless the user explicitly asks to compare internal vs external.

COUNTING POLICY:
- When counting students and a master students table is unclear for the question,
  prefer COUNT(DISTINCT student_id) from the most relevant fact table(s) (e.g., sgpa,
  attendance, student_subject_total_marks, intended_vs_received_internal_marks).

{examples_block}

SCHEMA:
{schema_text}

USER QUESTION:
{user_question}

SQL:
""".strip()

        return prompt