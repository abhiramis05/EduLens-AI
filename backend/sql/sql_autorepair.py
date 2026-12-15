from typing import Tuple
from llm.gemini_client import GeminiClient, GeminiClientError
from sql.sql_validator import SQLValidator, SQLValidationError
from schema.manifest_loader import SchemaManifest


class SQLAutoRepairError(Exception):
    pass


class SQLAutoRepair:
    """
    Performs a SINGLE retry to repair invalid SQL using validator feedback.
    No loops. No multiple retries.
    """

    def __init__(
        self,
        gemini_client: GeminiClient,
        sql_validator: SQLValidator,
        schema_manifest: SchemaManifest
    ) -> None:
        self.gemini = gemini_client
        self.validator = sql_validator
        self.schema = schema_manifest

    def repair_once(
        self,
        user_question: str,
        original_sql: str,
        validation_error: Exception
    ) -> Tuple[str, bool]:
        """
        Returns (sql, repaired)
        - repaired = True if a repair attempt was made and succeeded
        - repaired = False if repair failed or was not possible
        """

        schema_text = self._schema_text()

        repair_prompt = f"""
You previously generated the following SQL, which failed validation.

USER QUESTION:
{user_question}

INVALID SQL:
{original_sql}

VALIDATION ERROR:
{str(validation_error)}

STRICT RULES:
- Output ONLY ONE SQL SELECT statement
- NO explanations
- NO comments
- NO markdown
- Use ONLY the schema provided
- Do NOT invent tables or columns
- Do NOT use INSERT, UPDATE, DELETE

SCHEMA:
{schema_text}

FIX THE SQL:
""".strip()

        try:
            repaired_sql = self.gemini.generate_sql(repair_prompt)
            self.validator.validate(repaired_sql)
            return repaired_sql, True
        except (GeminiClientError, SQLValidationError):
            return original_sql, False

    def _schema_text(self) -> str:
        lines = []
        for table, meta in self.schema.tables.items():
            cols = ", ".join(meta["columns"].keys())
            lines.append(f"{table}({cols})")
        return "\n".join(lines)

