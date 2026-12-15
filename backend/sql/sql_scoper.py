import re
from typing import Optional, Tuple, Dict, Any


class SQLScopingError(Exception):
    pass


class SQLScoper:
    """
    Role-based scoping:
    - student/parent => restrict to linked student_id
    - teacher/management => no scoping

    Returns:
        scoped_sql, params_dict
    """

    STUDENT_TABLES = [
        "students",
        "attendance",
        "sgpa",
        "assignment_submissions",
        "internal_exam_marks",
        "model_exam_marks",
        "student_subject_total_marks",
        "intended_vs_received_internal_marks",
        "student_subjects",
    ]

    def apply_scope(self, sql: str, role: str, user_id: str) -> Tuple[str, Dict[str, Any]]:
        if not sql or not sql.strip():
            raise SQLScopingError("Empty SQL")

        role = (role or "").strip().lower()

        # No scoping for teacher/management
        if role not in ("student", "parent"):
            return sql, {}

        if not user_id:
            raise SQLScopingError("Missing student_id for scoping")

        params: Dict[str, Any] = {"student_id": int(user_id)}

        # 1) First normalize any existing placeholder/hardcoded student filters
        sql_norm = self._normalize_student_filters(sql)

        # 2) If already scoped (now in %(student_id)s form), do NOT inject again
        if self._already_scoped(sql_norm):
            return sql_norm, params

        # 3) Otherwise inject scoping condition with correct precedence
        condition = self._infer_student_condition(sql_norm)
        scoped_sql = self._inject_condition(sql_norm, condition)

        return scoped_sql, params

    # -------------------------
    # Normalize existing filters
    # -------------------------
    def _normalize_student_filters(self, sql: str) -> str:
        """
        Converts any legacy placeholder or hardcoded student filter to psycopg2 format:
          :student_id  -> %(student_id)s
          student_id = 1 / '1' -> student_id = %(student_id)s

        This prevents:
          syntax error at or near ":"
        and prevents double-scoping.
        """
        s = sql

        # Replace named placeholder style used by some ORMs / old code
        s = re.sub(r":student_id\b", "%(student_id)s", s, flags=re.IGNORECASE)

        # Replace hardcoded student_id equality comparisons with param style
        # Handles: student_id = 1, student_id='1', alias.student_id = 1, alias.student_id='1'
        s = re.sub(
            r"(\b[a-zA-Z_][a-zA-Z0-9_]*\s*\.\s*)?student_id\s*=\s*('?\d+'?)",
            lambda m: f"{m.group(1) or ''}student_id = %(student_id)s",
            s,
            flags=re.IGNORECASE
        )

        return s

    def _already_scoped(self, sql: str) -> bool:
        # If the query already contains the param placeholder, assume scoping exists
        return re.search(r"%\(\s*student_id\s*\)s", sql, flags=re.IGNORECASE) is not None

    # -------------------------
    # Condition inference
    # -------------------------
    def _infer_student_condition(self, sql: str) -> str:
        """
        Detect correct alias and inject psycopg2 param style.
        """

        # 1) alias.student_id
        m = re.search(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*\.\s*student_id\b", sql, flags=re.IGNORECASE)
        if m:
            alias = m.group(1)
            return f"{alias}.student_id = %(student_id)s"

        # 2) unqualified student_id
        if re.search(r"\bstudent_id\b", sql, flags=re.IGNORECASE):
            return "student_id = %(student_id)s"

        # 3) detect student-level table alias
        alias = self._find_alias_for_student_table(sql)
        if alias:
            return f"{alias}.student_id = %(student_id)s"

        raise SQLScopingError("Cannot apply scoping: no student_id found in query")

    def _find_alias_for_student_table(self, sql: str) -> Optional[str]:
        s = re.sub(r"\s+", " ", sql)

        for table in self.STUDENT_TABLES:
            pattern = re.compile(
                rf"\b(FROM|JOIN)\s+{re.escape(table)}\b(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?",
                flags=re.IGNORECASE
            )
            m = pattern.search(s)
            if m:
                alias = m.group(2)
                return alias if alias else table

        return None

    # -------------------------
    # WHERE Injection
    # -------------------------
    def _inject_condition(self, sql: str, condition: str) -> str:
        original = sql.strip()

        has_semicolon = original.endswith(";")
        if has_semicolon:
            original = original[:-1].rstrip()

        main_part, tail = self._split_tail(original)

        if re.search(r"\bWHERE\b", main_part, flags=re.IGNORECASE):
            # Wrap existing WHERE clause to preserve OR/AND precedence
            main_part = re.sub(
                r"\bWHERE\b",
                "WHERE (",
                main_part,
                count=1,
                flags=re.IGNORECASE
            )
            main_part = main_part.rstrip() + f") AND {condition}"
        else:
            main_part = main_part.rstrip() + f" WHERE {condition}"

        scoped = (main_part + tail).strip()
        if has_semicolon:
            scoped += ";"

        return scoped

    def _split_tail(self, sql: str):
        pattern = re.compile(r"\b(ORDER\s+BY|LIMIT|OFFSET)\b", re.IGNORECASE)
        m = pattern.search(sql)
        if not m:
            return sql, ""
        idx = m.start()
        return sql[:idx].rstrip(), " " + sql[idx:].lstrip()